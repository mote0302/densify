"""端到端视频→公众号图文多阶段管线编排与断点恢复。"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar, cast
from uuid import uuid4

from densify.assets.editor import edit_images
from densify.assets.select import image_candidates, place_images
from densify.core.config import Config, ProviderConfig, Task
from densify.core.errors import DensifyError, ProviderCallError
from densify.core.io import atomic_write_json, atomic_write_text
from densify.distill.facts import extract_facts
from densify.export.wechat import export_article
from densify.fusion.timeline import build_timeline, char_bigram_jaccard
from densify.media.audio import extract_audio, extract_subtitles, split_audio_chunks
from densify.media.frames import extract_frames, filter_and_dedup_frames
from densify.media.probe import VideoInfo, probe_video
from densify.media.sources import fingerprint
from densify.pipeline import clarify
from densify.pipeline.cache import StageCache
from densify.pipeline.sequence import merge_clips
from densify.prompts.registry import get_prompt
from densify.providers.base import (
    AsrProvider,
    LlmProvider,
    OcrProvider,
    Provider,
    VisionContext,
    VlmProvider,
)
from densify.providers.factory import build
from densify.writer.draft import draft_article
from densify.writer.outline import build_outline
from densify.writer.polish import polish_article
from densify.writer.style import build_style_profile, resolve_style_for_genre
from densify.writer.style_fetch import is_url, resolve_style_source

T = TypeVar("T")
ProviderChains = dict[Task, Sequence[tuple[str, ProviderConfig, Provider]]]

SAMPLING: dict[str, tuple[float, int]] = {
    "fast": (0.2, 120),
    "standard": (0.5, 300),
    "thorough": (1.0, 900),
}

STAGES: tuple[str, ...] = (
    "probe",
    "extract",
    "transcribe",
    "ocr",
    "vision",
    "fuse",
    "distill",
    "style",
    "outline",
    "draft",
    "polish",
    "assets",
    "export",
    "qa",
)

STAGE_ALIASES: dict[str, str] = {
    "frames": "extract",
    "write": "draft",
}


def _draft_key(sections: list[dict[str, Any]]) -> str:
    content = [
        {k: v for k, v in sec.items() if k not in {"image_placements", "image_frame_indices"}}
        for sec in sections
    ]
    return StageCache.make_key(json.dumps(content, ensure_ascii=False, sort_keys=True))


def normalize_stage(name: str | None) -> str | None:
    """规范化 stage 名（兼容 ``frames`` / ``write`` 等别名）。"""
    if name is None:
        return None
    mapped = STAGE_ALIASES.get(name.strip().lower(), name.strip().lower())
    if mapped not in STAGES:
        raise DensifyError(
            f"未知阶段：{name}",
            code="INVALID_STAGE",
            hint=f"可选阶段：{', '.join(STAGES)}",
        )
    return mapped


def next_resume_stage(run: RunState) -> str | None:
    """返回断点之后首个未完成阶段；若无已完成阶段或已全部完成则返回 None。"""
    if not run.completed_stages:
        return "probe" if run.sources else None
    completed = set(run.completed_stages)
    for stage in STAGES:
        if stage not in completed:
            return stage
    return None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write_jsonl(path: Path, items: list[dict[str, Any]]) -> None:
    text = "\n".join(json.dumps(item, ensure_ascii=False) for item in items)
    if text:
        text += "\n"
    atomic_write_text(path, text)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


@dataclass
class RunState:
    """单次运行的完整状态与产物快照。"""

    id: str
    project_id: str
    project_root: Path
    source_path: Path
    style_path: Path | None
    target_chars: int
    sampling: str
    style_url: str | None = None
    style_preset: str = "auto"
    sources: list[dict[str, Any]] = field(default_factory=list)
    clarifications: dict[str, Any] = field(default_factory=dict)
    clip_dir: Path | None = field(default=None, repr=False)
    brief: str = ""
    status: str = "queued"
    stage: str = "queued"
    progress: float = 0.0
    message: str = ""
    info: dict[str, Any] = field(default_factory=dict)
    frames: list[dict[str, Any]] = field(default_factory=list)
    subtitles: list[dict[str, Any]] = field(default_factory=list)
    transcript: list[dict[str, Any]] = field(default_factory=list)
    ocr: list[dict[str, Any]] = field(default_factory=list)
    ocr_subtitle: list[dict[str, Any]] = field(default_factory=list)
    vision: list[dict[str, Any]] = field(default_factory=list)
    timeline: dict[str, Any] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=dict)
    style_profile: dict[str, Any] = field(default_factory=dict)
    outline: dict[str, Any] = field(default_factory=dict)
    article: dict[str, Any] = field(default_factory=dict)
    images: list[dict[str, Any]] = field(default_factory=list)
    review: dict[str, Any] = field(default_factory=dict)
    completed_stages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    on_update: Callable[[RunState], None] | None = field(default=None, repr=False, compare=False)

    @property
    def run_dir(self) -> Path:
        return self.clip_dir or self.project_root / ".densify" / "runs" / self.id

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "project_root": str(self.project_root),
            "source_path": str(self.source_path),
            "sources": self.sources,
            "clarifications": self.clarifications,
            "style_path": str(self.style_path) if self.style_path else None,
            "style_url": self.style_url,
            "style_preset": self.style_preset,
            "brief": self.brief,
            "target_chars": self.target_chars,
            "sampling": self.sampling,
            "status": self.status,
            "stage": self.stage,
            "progress": round(self.progress, 3),
            "message": self.message,
            "info": self.info,
            "frames": self.frames,
            "subtitles": self.subtitles,
            "transcript": self.transcript,
            "ocr": self.ocr,
            "ocr_subtitle": self.ocr_subtitle,
            "vision": self.vision,
            "timeline": self.timeline,
            "facts": self.facts,
            "style_profile": self.style_profile,
            "outline": self.outline,
            "article": self.article,
            "images": self.images,
            "review": self.review,
            "completed_stages": self.completed_stages,
            "warnings": self.warnings,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, project_root: Path | None = None) -> RunState:
        """从磁盘上的 ``run.json`` 恢复，向后兼容旧版缺省字段。"""
        root = Path(data["project_root"]) if data.get("project_root") else project_root
        if root is None:
            raise DensifyError("run.json 缺少 project_root，无法恢复")
        style_path = data.get("style_path")
        return cls(
            id=str(data["id"]),
            project_id=str(data["project_id"]),
            project_root=root,
            source_path=Path(data["source_path"]),
            sources=list(data.get("sources") or []),
            clarifications=dict(data.get("clarifications") or {}),
            style_path=Path(style_path) if style_path else None,
            style_url=data.get("style_url"),
            style_preset=str(data.get("style_preset") or "auto"),
            brief=str(data.get("brief") or "").strip(),
            target_chars=int(data.get("target_chars", 2000)),
            sampling=str(data.get("sampling", "standard")),
            status=str(data.get("status", "queued")),
            stage=str(data.get("stage", "queued")),
            progress=float(data.get("progress", 0.0)),
            message=str(data.get("message", "")),
            info=dict(data.get("info", {})),
            frames=list(data.get("frames", [])),
            subtitles=list(data.get("subtitles", [])),
            transcript=list(data.get("transcript", [])),
            ocr=list(data.get("ocr", [])),
            ocr_subtitle=list(data.get("ocr_subtitle", [])),
            vision=list(data.get("vision", [])),
            timeline=dict(data.get("timeline", {})),
            facts=dict(data.get("facts", {})),
            style_profile=dict(data.get("style_profile", {})),
            outline=dict(data.get("outline", {})),
            article=dict(data.get("article", {})),
            images=list(data.get("images", [])),
            review=dict(data.get("review", {})),
            completed_stages=list(data.get("completed_stages", [])),
            warnings=list(data.get("warnings", [])),
            error=data.get("error"),
            created_at=str(data.get("created_at", _now())),
            updated_at=str(data.get("updated_at", _now())),
        )


class RunManager:
    """运行生命周期管理、持久化索引与多阶段管线执行。"""

    def __init__(self) -> None:
        self.runs: dict[str, RunState] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.index_path = Path.home() / ".densify" / "run_index.json"

    def create(
        self,
        *,
        project_id: str,
        project_root: Path,
        source_path: Path,
        style_path: Path | None,
        target_chars: int,
        sampling: str,
        style_url: str | None = None,
        style_preset: str = "auto",
        brief: str | None = None,
        run_id: str | None = None,
        sources: list[dict[str, Any]] | None = None,
    ) -> RunState:
        """创建并持久化一个新的运行实例。"""
        resolved_path = style_path
        resolved_url = style_url
        if resolved_url is None and resolved_path is not None and is_url(resolved_path):
            resolved_url = str(resolved_path).strip()
            resolved_path = None
        run = RunState(
            id=run_id or uuid4().hex[:12],
            project_id=project_id,
            project_root=project_root,
            source_path=source_path,
            sources=sources or [],
            style_path=resolved_path,
            style_url=resolved_url,
            style_preset=(style_preset or "auto").strip() or "auto",
            brief=(brief or "").strip(),
            target_chars=target_chars,
            sampling=sampling if sampling in SAMPLING else "standard",
        )
        run.run_dir.mkdir(parents=True, exist_ok=True)
        self.runs[run.id] = run
        self._save(run)
        self._index(run)
        return run

    def get(self, run_id: str) -> RunState | None:
        """获取指定 run（优先内存，其次磁盘恢复）。"""
        run = self.runs.get(run_id)
        if run is not None:
            return run
        return self._restore(run_id)

    def load_from_dir(self, run_dir: Path) -> RunState | None:
        """直接从指定的 run 目录读取 ``run.json``。"""
        if not (run_dir / "run.json").is_file():
            return None
        project_root = run_dir.parents[2] if len(run_dir.parents) >= 3 else None
        return self._restore(run_dir.name, project_root=project_root)

    def list(self, project_id: str | None = None) -> list[RunState]:
        """按创建时间倒序列出所有可恢复的运行记录。"""
        for run_id, indexed_root in self._read_index().items():
            if run_id not in self.runs:
                self._restore(run_id, project_root=Path(indexed_root))
        for root in self._known_roots():
            runs_dir = root / ".densify" / "runs"
            try:
                if not runs_dir.is_dir():
                    continue
                for path in runs_dir.iterdir():
                    if path.is_dir() and (path / "run.json").exists() and path.name not in self.runs:
                        self._restore(path.name, project_root=root)
            except OSError:
                continue
        items = [run for run in self.runs.values() if project_id is None or run.project_id == project_id]
        return sorted(items, key=lambda item: item.created_at, reverse=True)

    @staticmethod
    def _known_roots() -> Sequence[Path]:
        """从 ``~/.densify/projects.json`` 读取所有项目根目录。"""
        from densify.store.projects import ProjectStore

        roots: list[Path] = []
        try:
            projects = ProjectStore().list()
        except OSError:
            return roots
        for item in projects:
            value = item.get("root_path")
            if isinstance(value, str) and value:
                roots.append(Path(value))
        return roots

    def _index(self, run: RunState) -> None:
        try:
            index = self._read_index()
            index[run.id] = str(run.project_root)
            atomic_write_json(self.index_path, index)
        except OSError:
            return

    def _read_index(self) -> dict[str, str]:
        try:
            return cast(dict[str, str], json.loads(self.index_path.read_text(encoding="utf-8")))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}

    def _restore(self, run_id: str, *, project_root: Path | None = None) -> RunState | None:
        root = project_root
        if root is None:
            indexed = self._read_index().get(run_id)
            root = Path(indexed) if indexed else None
        if root is None:
            return None
        path = root / ".densify" / "runs" / run_id / "run.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None
        try:
            run = RunState.from_dict(data, project_root=root)
        except (KeyError, TypeError, ValueError):
            return None
        if run.status == "running":
            run.status = "failed"
            run.error = "服务重启，run 中断；已产生的产物保留在 run 目录"
            self._save(run)
        self.runs[run.id] = run
        return run

    def start(self, run: RunState, config: Config) -> None:
        """在当前事件循环启动后台任务执行管线。"""
        task: asyncio.Task[None] = asyncio.create_task(self.execute(run, config))
        self.tasks[run.id] = task
        task.add_done_callback(lambda _task: self.tasks.pop(run.id, None))

    def _save(self, run: RunState) -> None:
        run.updated_at = _now()
        atomic_write_json(run.run_dir / "run.json", run.to_dict())

    def _update(self, run: RunState, stage: str, progress: float, message: str) -> None:
        run.stage = stage
        run.progress = max(0.0, min(1.0, progress))
        run.message = message
        self._save(run)
        if run.on_update is not None:
            run.on_update(run)

    @staticmethod
    def _check_cancel(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DensifyError("用户已取消运行", code="RUN_CANCELLED")

    @staticmethod
    def _provider_chain(config: Config, task: Task) -> Sequence[tuple[str, ProviderConfig, Provider]]:
        return _provider_chain(config, task)

    @staticmethod
    async def _call_with_fallback(
        chain: Sequence[tuple[str, ProviderConfig, Provider]],
        invoke: Callable[[str, ProviderConfig, Provider], Awaitable[T]],
        warnings: Sequence[str],
        label: str,
    ) -> T:
        return await _call_with_fallback(chain, invoke, cast(list[str], warnings), label)

    @staticmethod
    def _hydrate_for_resume(run: RunState, *, start_idx: int = 0) -> None:
        """从 ``run.run_dir`` 中已有 stage 产物补全缺失状态，便于 ``--from`` 续跑。"""
        rd = run.run_dir
        if not run.info and (rd / "probe.json").is_file():
            run.info = json.loads((rd / "probe.json").read_text(encoding="utf-8"))
        if not run.frames and (rd / "frames_index.jsonl").is_file():
            run.frames = _read_jsonl(rd / "frames_index.jsonl")
        if not run.subtitles and (rd / "subtitles.json").is_file():
            run.subtitles = json.loads((rd / "subtitles.json").read_text(encoding="utf-8"))
        if not run.transcript and (rd / "transcript.jsonl").is_file():
            run.transcript = _read_jsonl(rd / "transcript.jsonl")
        if not run.ocr and (rd / "ocr.jsonl").is_file():
            run.ocr = _read_jsonl(rd / "ocr.jsonl")
        if not run.ocr_subtitle and (rd / "ocr_subtitle.jsonl").is_file():
            run.ocr_subtitle = _read_jsonl(rd / "ocr_subtitle.jsonl")
        if not run.vision and (rd / "vision.jsonl").is_file():
            run.vision = _read_jsonl(rd / "vision.jsonl")
        if not run.timeline and (rd / "timeline.json").is_file():
            run.timeline = json.loads((rd / "timeline.json").read_text(encoding="utf-8"))
        if not run.facts and (rd / "facts.json").is_file():
            run.facts = json.loads((rd / "facts.json").read_text(encoding="utf-8"))
        if not run.style_profile and (rd / "style_profile.json").is_file():
            run.style_profile = json.loads((rd / "style_profile.json").read_text(encoding="utf-8"))
        if not run.outline and (rd / "outline.json").is_file():
            run.outline = json.loads((rd / "outline.json").read_text(encoding="utf-8"))
        if not run.article:
            if start_idx > STAGES.index("polish") and (rd / "polished.json").is_file():
                run.article = json.loads((rd / "polished.json").read_text(encoding="utf-8"))
            elif (rd / "draft.json").is_file():
                run.article = json.loads((rd / "draft.json").read_text(encoding="utf-8"))

            if run.article and (rd / "assets.json").is_file():
                assets = json.loads((rd / "assets.json").read_text(encoding="utf-8"))
                if assets.get("draft_key") == _draft_key(run.article["sections"]):
                    place_images(run.article["sections"], assets["images"])
                    run.article["asset_warnings"] = assets["warnings"]

    async def _prepare_directory(
        self,
        run: RunState,
        config: Config,
        cancel: threading.Event | None,
        until: str,
    ) -> None:
        """按清单逐片调用单片识别，子任务隔离落盘，不加入历史索引。"""
        atomic_write_json(run.run_dir / "sources.json", run.sources)
        count = len(run.sources)
        clip_key = StageCache.make_key(run.sampling, config.model_dump_json(), get_prompt("vision").digest)
        run.completed_stages = []
        clips: list[RunState] = []
        chains: ProviderChains = {}
        seen: set[str] = set()
        for i, entry in enumerate(run.sources):
            self._check_cancel(cancel)
            path = Path(entry["path"])
            digest = str(entry["source_id"])
            if not path.is_file() or path.is_symlink() or path.resolve().parent != run.source_path.resolve():
                raise DensifyError(f"原片不在所选目录中：{path.name}，请重新扫描")
            if digest in seen or len(digest) != 64 or not all(c in "0123456789abcdef" for c in digest):
                raise DensifyError("原片清单存在重复项或无效指纹，请重新扫描")
            seen.add(digest)
            stat = path.stat()
            changed = stat.st_size != entry["size_bytes"] or stat.st_mtime_ns // 1_000_000 != entry["modified_ms"]
            if (
                changed
                and await asyncio.to_thread(fingerprint, path, lambda: bool(cancel and cancel.is_set())) != digest
            ):
                raise DensifyError(f"原片已发生变化：{path.name}，请重新扫描")
            child_dir = run.run_dir / "clips" / digest
            child_dir.mkdir(exist_ok=True, parents=True)
            saved = child_dir / "run.json"
            if until == "fuse" and saved.is_file():
                previous = RunState.from_dict(json.loads(saved.read_text(encoding="utf-8")))
                if (
                    previous.info.get("clip_key") == clip_key
                    and previous.id == digest
                    and previous.status == "succeeded"
                    and "fuse" in previous.completed_stages
                    and all(Path(f["path"]).is_file() for f in previous.frames)
                ):
                    clips.append(previous)
                    self._update(run, "fuse", .5 * (i + 1) / count, f"已复用原片 {i+1}/{count} · {path.name}")
                    continue
            child = RunState(
                id=digest,
                project_id=run.project_id,
                project_root=run.project_root,
                clip_dir=child_dir,
                source_path=path,
                style_path=None,
                target_chars=run.target_chars,
                sampling=run.sampling,
            )

            def progress(current: RunState, pos: int = i, name: str = path.name) -> None:
                fraction = min(1.0, current.progress * 2)
                self._update(
                    run,
                    current.stage if current.stage != "done" else until,
                    0.5 * (pos + fraction) / count,
                    f"原片 {pos + 1}/{count} · {name} · {current.message}",
                )

            child.on_update = progress
            await self.execute(child, config, cancel_event=cancel, until_stage=until, _chains=chains)
            self._check_cancel(cancel)
            if child.status != "succeeded":
                raise DensifyError(f"原片 {i + 1}/{count} · {path.name} 处理失败：{child.error}")
            after = path.stat()
            if after.st_size != stat.st_size or after.st_mtime_ns != stat.st_mtime_ns:
                raise DensifyError(f"原片在识别期间发生变化：{path.name}，请重新扫描")
            child.info["clip_key"] = clip_key
            self._save(child)
            clips.append(child)
        merge_clips(run, clips)
        atomic_write_json(run.run_dir / "sources.json", run.sources)
        atomic_write_json(run.run_dir / "probe.json", run.info)
        for attr, filename in (
            ("frames", "frames_index"),
            ("transcript", "transcript"),
            ("ocr", "ocr"),
            ("ocr_subtitle", "ocr_subtitle"),
            ("vision", "vision"),
        ):
            _write_jsonl(run.run_dir / f"{filename}.jsonl", getattr(run, attr))
        atomic_write_json(run.run_dir / "subtitles.json", run.subtitles)
        atomic_write_json(run.run_dir / "timeline.json", run.timeline)
        run.completed_stages = list(STAGES[: STAGES.index(until) + 1])
        self._save(run)

    async def execute(
        self,
        run: RunState,
        config: Config,
        *,
        cancel_event: threading.Event | None = None,
        until_stage: str | None = None,
        from_stage: str | None = None,
        _chains: ProviderChains | None = None,
        ask_pictures: clarify.AskPictures | None = None,
    ) -> None:
        """按阶段执行完整多模态分析与写作导出管线。"""
        def chain_for(task: Task) -> Sequence[tuple[str, ProviderConfig, Provider]]:
            # 同一次目录任务只初始化一次进程内 OCR 等模型。
            if _chains is None:
                return self._provider_chain(config, task)
            if task not in _chains:
                _chains[task] = self._provider_chain(config, task)
            return _chains[task]

        try:
            target_until = normalize_stage(until_stage)
            start_from = normalize_stage(from_stage)
            start_idx = STAGES.index(start_from) if start_from else 0
            until_idx = STAGES.index(target_until) if target_until else len(STAGES) - 1
            if start_idx > until_idx:
                raise DensifyError(f"--from {start_from} 不能晚于 --until {target_until}", code="INVALID_STAGE")

            def _should_run(stage_name: str) -> bool:
                idx = STAGES.index(stage_name)
                return start_idx <= idx <= until_idx

            def _stop_after(stage_name: str) -> bool:
                return STAGES.index(stage_name) >= until_idx

            run.status = "running"
            run.error = None
            cache = StageCache(run.project_root / ".densify" / "cache")
            if start_idx > 0:
                self._hydrate_for_resume(run, start_idx=start_idx)

            if run.sources and start_idx <= STAGES.index("fuse"):
                last = min(until_idx, STAGES.index("fuse"))
                await self._prepare_directory(run, config, cancel_event, STAGES[last])
                if last == until_idx:
                    run.status = "succeeded"
                    self._update(run, "done", 1.0, f"已完成（{STAGES[last]}）")
                    return
                start_idx = STAGES.index("distill")

            info: VideoInfo | None = None

            # Stage 0: probe
            if _should_run("probe"):
                self._check_cancel(cancel_event)
                self._update(run, "probe", 0.03, "探测视频")
                info = await asyncio.to_thread(probe_video, run.source_path)
                run.info = {
                    "duration_ms": info.duration_ms,
                    "width": info.width,
                    "height": info.height,
                    "fps": info.fps,
                    "has_audio": info.has_audio,
                    "size_bytes": info.size_bytes,
                    "rotation": info.rotation,
                    "subtitle_streams": list(info.subtitle_streams),
                }
                atomic_write_json(run.run_dir / "probe.json", run.info)
                run.completed_stages.append("probe")
                self._save(run)
            if _stop_after("probe"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（probe）")
                return

            # Stage 2: extract
            candidate_wav = run.run_dir / "audio.wav"
            wav_path: Path | None = candidate_wav if candidate_wav.is_file() else None
            if _should_run("extract"):
                self._check_cancel(cancel_event)
                self._update(run, "extract", 0.08, "抽取帧、音频与内挂字幕")
                fps, max_frames = SAMPLING[run.sampling]
                raw_frames = await asyncio.to_thread(
                    extract_frames, run.source_path, run.run_dir / "frames", fps=fps, max_frames=max_frames
                )
                if not raw_frames:
                    raise DensifyError("没有抽到任何帧", hint="检查视频流或 ffmpeg")
                kept_frames, dropped_frames = filter_and_dedup_frames(raw_frames)
                run.info["raw_frames"] = len(raw_frames)
                run.info["dedup_dropped"] = len(dropped_frames)
                run.frames = [
                    {
                        "index": frame.index,
                        "pts_ms": frame.pts_ms,
                        "path": str(frame.path),
                        "width": frame.width,
                        "height": frame.height,
                        "sha256": frame.sha256,
                        "phash": frame.phash,
                        "sharpness": frame.sharpness,
                        "luma": frame.luma,
                    }
                    for frame in kept_frames
                ]
                _write_jsonl(run.run_dir / "frames_index.jsonl", run.frames)

                has_audio = run.info.get("has_audio", True)
                if has_audio:
                    wav_path = await asyncio.to_thread(extract_audio, run.source_path, run.run_dir / "audio.wav")
                else:
                    wav_path = None

                sub_streams = list(run.info.get("subtitle_streams") or [])
                if sub_streams:
                    run.subtitles = await asyncio.to_thread(
                        extract_subtitles,
                        run.source_path,
                        run.run_dir / "subtitles.srt",
                        stream_index=int(sub_streams[0]),
                    )
                    atomic_write_json(run.run_dir / "subtitles.json", run.subtitles)

                run.completed_stages.append("extract")
                self._save(run)
            if _stop_after("extract"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（extract）")
                return

            # Stage 3a: transcribe (ASR + 长音频切块 + 缓存)
            if _should_run("transcribe"):
                self._check_cancel(cancel_event)
                self._update(run, "transcribe", 0.16, "语音转写")
                asr_chain = chain_for("asr")
                if wav_path is not None and asr_chain:
                    max_chunk_s = int(asr_chain[0][2].capability.max_input_seconds or 600)
                    chunks = await asyncio.to_thread(
                        split_audio_chunks,
                        wav_path,
                        run.run_dir / "audio_chunks",
                        max_chunk_s=max_chunk_s,
                    )
                    all_segments: list[dict[str, Any]] = []
                    try:
                        for chunk_path, offset_ms in chunks:
                            self._check_cancel(cancel_event)
                            chunk_bytes = chunk_path.read_bytes()

                            async def _transcribe_chunk(
                                pname: str,
                                pcfg: ProviderConfig,
                                inst: Provider,
                                *,
                                cpath: Path = chunk_path,
                                cbytes: bytes = chunk_bytes,
                            ) -> list[dict[str, Any]]:
                                key = cache.make_key(
                                    "asr",
                                    cbytes,
                                    pname,
                                    pcfg.type,
                                    pcfg.model or "",
                                    config.app.language,
                                )
                                cached = cache.get("asr", key)
                                if isinstance(cached, list):
                                    return cast(list[dict[str, Any]], cached)
                                asr_inst = cast(AsrProvider, inst)
                                segs = await asr_inst.transcribe(cpath, language=config.app.language)
                                serialized = [
                                    {"start_ms": item.start_ms, "end_ms": item.end_ms, "text": item.text}
                                    for item in segs
                                ]
                                cache.put("asr", key, serialized)
                                return serialized

                            chunk_segs = await self._call_with_fallback(
                                asr_chain, _transcribe_chunk, run.warnings, "ASR"
                            )
                            for seg in chunk_segs:
                                s_ms = int(seg["start_ms"]) + offset_ms
                                e_ms = int(seg["end_ms"]) + offset_ms
                                text = str(seg["text"]).strip()
                                if not text:
                                    continue
                                if (
                                    all_segments
                                    and s_ms <= all_segments[-1]["end_ms"] + 400
                                    and char_bigram_jaccard(all_segments[-1]["text"], text) > 0.75
                                ):
                                    all_segments[-1]["end_ms"] = max(all_segments[-1]["end_ms"], e_ms)
                                    continue
                                all_segments.append({"start_ms": s_ms, "end_ms": e_ms, "text": text})
                        run.transcript = all_segments
                    except ProviderCallError as exc:
                        run.warnings.append(f"ASR 失败（降级无语音继续）：{exc.message}")
                        run.transcript = []
                elif wav_path is None:
                    run.warnings.append("源视频无音轨，跳过 ASR")
                else:
                    run.warnings.append("未配置 ASR provider，跳过语音转写")
                _write_jsonl(run.run_dir / "transcript.jsonl", run.transcript)
                run.completed_stages.append("transcribe")
                self._save(run)
            if _stop_after("transcribe"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（transcribe）")
                return

            # Stage 3b: ocr (screen + subtitle band + 缓存 + 并发配置)
            if _should_run("ocr"):
                self._check_cancel(cancel_event)
                self._update(run, "ocr", 0.26, "画面文字与硬字幕识别")
                ocr_chain = chain_for("ocr")
                if ocr_chain:
                    concurrency = max(1, int(ocr_chain[0][1].max_concurrency))
                    semaphore = asyncio.Semaphore(concurrency)

                    async def _ocr_one(frame: dict[str, Any], mode: str) -> dict[str, Any]:
                        async with semaphore:
                            self._check_cancel(cancel_event)
                            img_bytes = Path(str(frame["path"])).read_bytes()
                            img_hash = str(frame.get("sha256") or "")

                            async def _invoke(pname: str, pcfg: ProviderConfig, inst: Provider) -> list[dict[str, Any]]:
                                key = cache.make_key("ocr", img_hash or img_bytes, pname, pcfg.type, mode)
                                cached = cache.get("ocr", key)
                                if isinstance(cached, list):
                                    return cast(list[dict[str, Any]], cached)
                                ocr_inst = cast(OcrProvider, inst)
                                blocks = await ocr_inst.recognize(img_bytes, mode=cast(Any, mode))
                                serialized = [
                                    {
                                        "text": block.text,
                                        "bbox": list(block.bbox),
                                        "confidence": block.confidence,
                                        "kind": block.kind,
                                    }
                                    for block in blocks
                                ]
                                cache.put("ocr", key, serialized)
                                return serialized

                            blocks_data = await self._call_with_fallback(
                                ocr_chain, _invoke, run.warnings, f"OCR({mode})"
                            )
                            return {
                                "index": frame["index"],
                                "pts_ms": frame["pts_ms"],
                                "blocks": blocks_data,
                            }

                    screen_tasks = [_ocr_one(frame, "screen") for frame in run.frames]
                    sub_tasks = [_ocr_one(frame, "subtitle") for frame in run.frames]
                    screen_res, sub_res = await asyncio.gather(
                        asyncio.gather(*screen_tasks, return_exceptions=True),
                        asyncio.gather(*sub_tasks, return_exceptions=True),
                    )
                    run.ocr = []
                    for item in screen_res:
                        if isinstance(item, BaseException):
                            if isinstance(item, DensifyError) and item.code == "RUN_CANCELLED":
                                raise item
                            run.warnings.append(f"OCR(screen) 失败：{str(item)[:120]}")
                        else:
                            run.ocr.append(item)
                    run.ocr_subtitle = []
                    for item in sub_res:
                        if isinstance(item, BaseException):
                            if isinstance(item, DensifyError) and item.code == "RUN_CANCELLED":
                                raise item
                            run.warnings.append(f"OCR(subtitle) 失败：{str(item)[:120]}")
                        else:
                            run.ocr_subtitle.append(item)
                _write_jsonl(run.run_dir / "ocr.jsonl", run.ocr)
                _write_jsonl(run.run_dir / "ocr_subtitle.jsonl", run.ocr_subtitle)
                run.completed_stages.append("ocr")
                self._save(run)
            if _stop_after("ocr"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（ocr）")
                return

            # Stage 3c: vision (VLM + 上下文 + 缓存 + 并发控制 + 降级)
            if _should_run("vision"):
                self._check_cancel(cancel_event)
                self._update(run, "vision", 0.38, "逐帧画面理解")
                vlm_chain = chain_for("vlm")
                if not vlm_chain:
                    raise DensifyError("未配置 VLM provider")
                concurrency = max(1, int(vlm_chain[0][1].max_concurrency))
                semaphore = asyncio.Semaphore(concurrency)
                vision_prompt_hash = get_prompt("vision").digest

                run.vision = []
                prev_desc: str | None = None
                for batch_start in range(0, len(run.frames), concurrency):
                    batch = run.frames[batch_start : batch_start + concurrency]
                    anchor_prev = prev_desc

                    async def _observe_frame(
                        frame: dict[str, Any],
                        *,
                        prev_context: str | None = anchor_prev,
                    ) -> dict[str, Any]:
                        async with semaphore:
                            self._check_cancel(cancel_event)
                            img_bytes = Path(str(frame["path"])).read_bytes()
                            img_hash = str(frame.get("sha256") or "")

                            async def _invoke(pname: str, pcfg: ProviderConfig, inst: Provider) -> dict[str, Any]:
                                key = cache.make_key(
                                    "vision",
                                    img_hash or img_bytes,
                                    pname,
                                    pcfg.type,
                                    pcfg.model or "",
                                    vision_prompt_hash,
                                    prev_context or "",
                                )
                                cached = cache.get("vision", key)
                                if isinstance(cached, dict):
                                    return cached
                                vlm_inst = cast(VlmProvider, inst)
                                obs = await vlm_inst.observe(
                                    img_bytes,
                                    context=VisionContext(
                                        pts_ms=int(frame["pts_ms"]),
                                        scene_index=int(frame["index"]) // 10,
                                        prev_description=prev_context,
                                        prompt_version="v1",
                                    ),
                                )
                                data = obs.model_dump()
                                cache.put("vision", key, data)
                                return data

                            obs_data = await self._call_with_fallback(
                                vlm_chain, _invoke, run.warnings, "VLM"
                            )
                            return {"index": frame["index"], "pts_ms": frame["pts_ms"], **obs_data}

                    batch_results = await asyncio.gather(
                        *(_observe_frame(frame) for frame in batch),
                        return_exceptions=True,
                    )
                    for item in batch_results:
                        if isinstance(item, BaseException):
                            if isinstance(item, DensifyError) and item.code == "RUN_CANCELLED":
                                raise item
                            run.warnings.append(f"VLM 失败：{str(item)[:120]}")
                        else:
                            run.vision.append(item)
                            if item.get("description"):
                                prev_desc = str(item["description"])

                if not run.vision and not run.transcript and not run.subtitles and not run.ocr:
                    raise DensifyError("全部画面与语音识别失败", hint="检查 VLM/ASR 配置与网络额度")
                if not run.vision:
                    run.warnings.append("全部画面识别失败，已降级为音频/字幕/OCR 驱动")

                _write_jsonl(run.run_dir / "vision.jsonl", run.vision)
                run.completed_stages.append("vision")
                self._save(run)
            if _stop_after("vision"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（vision）")
                return

            # Stage 4: fuse
            if _should_run("fuse"):
                self._check_cancel(cancel_event)
                self._update(run, "fuse", 0.50, "融合统一时间轴")
                run.timeline = build_timeline(
                    duration_ms=int(run.info.get("duration_ms") or 0),
                    frames=run.frames,
                    transcript=run.transcript,
                    subtitles=run.subtitles,
                    ocr_screen=run.ocr,
                    ocr_subtitle=run.ocr_subtitle,
                    vision=run.vision,
                )
                run.warnings.extend(run.timeline.get("warnings") or [])
                atomic_write_json(run.run_dir / "timeline.json", run.timeline)
                run.completed_stages.append("fuse")
                self._save(run)
            if _stop_after("fuse"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（fuse）")
                return

            llm_chain = chain_for("llm")
            if not llm_chain:
                raise DensifyError("未配置 LLM provider")

            async def _llm_identity() -> tuple[LlmProvider, str]:
                name, pcfg, inst = llm_chain[0]
                return cast(LlmProvider, inst), f"{name}:{pcfg.type}:{pcfg.model or ''}"

            source_hint = clarify.infer_source_hint(run.source_path)
            writing_brief = run.brief
            if source_hint and source_hint not in writing_brief:
                writing_brief = (writing_brief + f"\n素材目录/时间地点参考：{source_hint}").strip()
            if run.sources:
                writing_brief += (
                    "\n由多条连续生活/主题片段整理成一篇完整公众号文章，写作时自然连贯衔接，严禁写“按原片顺序”“这组素材”等过程词；"
                    "禁止编造未出现的具体时长或虚假因果。"
                )
                if any(x.get("uncertain") and not x.get("confirmed") for x in run.sources):
                    writing_brief += "部分片段时间未确认，按主题自然串联即可。"

            # Stage 5: distill
            if _should_run("distill"):
                self._check_cancel(cancel_event)
                self._update(run, "distill", 0.60, "抽取可溯源事实")

                def _on_distill_chunk(idx: int, total: int) -> None:
                    self._update(
                        run,
                        "distill",
                        0.60 + 0.05 * ((idx - 1) / max(1, total)),
                        f"抽取可溯源事实（第 {idx}/{total} 块）",
                    )

                async def _run_distill(pname: str, pcfg: ProviderConfig, inst: Provider) -> dict[str, Any]:
                    return await extract_facts(
                        run.timeline,
                        cast(LlmProvider, inst),
                        brief=writing_brief,
                        cache=cache,
                        cache_identity=f"{pname}:{pcfg.type}:{pcfg.model or ''}",
                        on_chunk_progress=_on_distill_chunk,
                    )

                run.facts = await self._call_with_fallback(llm_chain, _run_distill, run.warnings, "Distill")
                if run.clarifications:
                    run.clarifications = {}
                    atomic_write_json(run.run_dir / "clarifications.json", {})
                run.warnings.extend(run.facts.get("warnings") or [])
                atomic_write_json(run.run_dir / "facts.json", run.facts)
                run.completed_stages.append("distill")
                self._save(run)
            if _stop_after("distill"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（distill）")
                return

            # Stage 6: style
            if _should_run("style"):
                self._check_cancel(cancel_event)
                if run.style_url and (run.style_path is None or not run.style_path.is_file()):
                    self._update(run, "style", 0.66, "抓取参考文章链接")
                    saved_path, _ = await resolve_style_source(
                        run.style_url,
                        save_to=run.run_dir / "style_source.md",
                        cache=cache,
                    )
                    run.style_path = saved_path
                self._update(run, "style", 0.68, "分析参考风格")
                llm_inst, llm_id = await _llm_identity()
                run.style_profile = await build_style_profile(
                    run.style_path, llm_inst, preset=run.style_preset, cache=cache, cache_identity=llm_id
                )
                atomic_write_json(run.run_dir / "style_profile.json", run.style_profile)
                run.completed_stages.append("style")
                self._save(run)
            if _stop_after("style"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（style）")
                return

            if _should_run("outline") and ask_pictures and not run.clarifications:
                self._check_cancel(cancel_event)
                self._update(run, "outline", 0.70, "筛选需要补充的关键画面")
                pool = clarify.candidates(run.facts, run.frames, run.vision, run.sources)
                if pool:
                    async def _questions(pname: str, pcfg: ProviderConfig, inst: Provider) -> list[dict[str, Any]]:
                        return await clarify.plan_questions(
                            pool, run.brief, cast(LlmProvider, inst), cache, f"{pname}:{pcfg.type}:{pcfg.model or ''}"
                        )

                    notice = ""
                    try:
                        cards = await self._call_with_fallback(llm_chain, _questions, run.warnings, "看图提问")
                    except ProviderCallError:
                        notice = "模型提问失败，已改用固定问题，可跳过。"
                        run.warnings.append(notice)
                        cards = clarify.fixed_questions(pool)
                    if cards:
                        self._check_cancel(cancel_event)
                        self._update(run, "outline", 0.72, "等待看图补充，可全部跳过")
                        response = await ask_pictures(cards, notice)
                        self._check_cancel(cancel_event)
                        run.clarifications = clarify.collect_answers(cards, response)
                        atomic_write_json(run.run_dir / "clarifications.json", run.clarifications)
                        self._save(run)

            writing_facts = clarify.for_writing(run.facts, run.clarifications)
            clarify_brief = clarify.global_brief_text(run.clarifications, source_hint=source_hint)
            if clarify_brief:
                writing_brief = (writing_brief + "\n" + clarify_brief).strip()

            # Stage 7: outline
            if _should_run("outline"):
                self._check_cancel(cancel_event)
                self._update(run, "outline", 0.75, "设计文章提纲")

                async def _run_outline(pname: str, pcfg: ProviderConfig, inst: Provider) -> dict[str, Any]:
                    return await build_outline(
                        writing_facts,
                        run.timeline,
                        run.style_profile,
                        target_chars=run.target_chars,
                        llm=cast(LlmProvider, inst),
                        brief=writing_brief,
                        cache=cache,
                        cache_identity=f"{pname}:{pcfg.type}:{pcfg.model or ''}",
                    )

                run.outline = await self._call_with_fallback(llm_chain, _run_outline, run.warnings, "Outline")
                run.warnings.extend(run.outline.get("warnings") or [])
                run.style_profile = resolve_style_for_genre(
                    run.style_profile,
                    str(run.outline.get("genre") or "general"),
                    run.style_preset,
                )
                atomic_write_json(run.run_dir / "style_profile.json", run.style_profile)
                atomic_write_json(run.run_dir / "outline.json", run.outline)
                if "outline" not in run.completed_stages:
                    run.completed_stages.append("outline")
                self._save(run)
            if _stop_after("outline"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（outline）")
                return

            effective_style = resolve_style_for_genre(
                run.style_profile,
                str(run.outline.get("genre") or "general"),
                run.style_preset,
            )

            # Stage 8: draft
            if _should_run("draft"):
                self._check_cancel(cancel_event)
                self._update(run, "draft", 0.82, "逐章写作")

                async def _run_draft(pname: str, pcfg: ProviderConfig, inst: Provider) -> dict[str, Any]:
                    return await draft_article(
                        run.outline,
                        writing_facts,
                        effective_style,
                        llm=cast(LlmProvider, inst),
                        brief=writing_brief,
                        cache=cache,
                        cache_identity=f"{pname}:{pcfg.type}:{pcfg.model or ''}",
                    )

                run.article = await self._call_with_fallback(llm_chain, _run_draft, run.warnings, "Draft")
                run.warnings.extend(run.article.get("warnings") or [])
                atomic_write_json(run.run_dir / "draft.json", run.article)
                if "draft" not in run.completed_stages:
                    run.completed_stages.append("draft")
                self._save(run)
            if _stop_after("draft"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（draft）")
                return

            # Stage 9a: polish
            if _should_run("polish"):
                self._check_cancel(cancel_event)
                self._update(run, "polish", 0.87, "全文统稿与自然润色")

                async def _run_polish(pname: str, pcfg: ProviderConfig, inst: Provider) -> dict[str, Any]:
                    return await polish_article(
                        run.article,
                        writing_facts,
                        effective_style,
                        llm=cast(LlmProvider, inst),
                        brief=writing_brief,
                        clarifications=run.clarifications,
                        target_chars=run.target_chars,
                        cache=cache,
                        cache_identity=f"{pname}:{pcfg.type}:{pcfg.model or ''}",
                    )

                run.article = await self._call_with_fallback(llm_chain, _run_polish, run.warnings, "Polish")
                for w in run.article.get("warnings") or []:
                    if w not in run.warnings:
                        run.warnings.append(w)
                atomic_write_json(run.run_dir / "polished.json", run.article)
                if "polish" not in run.completed_stages:
                    run.completed_stages.append("polish")
                self._save(run)
            if _stop_after("polish"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（polish）")
                return

            # Stage 9b: assets
            if _should_run("assets"):
                self._check_cancel(cancel_event)
                self._update(run, "assets", 0.91, "按段落精选事件配图并撰写图注")
                sections = [dict(sec) for sec in run.article.get("sections", [])]
                candidates = image_candidates(
                    sections, frames=run.frames, vision=run.vision, ocr=run.ocr, facts=writing_facts
                )

                frame_notes = {a["frame_index"]: a for a in run.clarifications.get("answers", [])}
                for candidate in candidates:
                    note = frame_notes.get(candidate["frame_index"])
                    if note and note["fact_id"] in candidate["fact_ids"]:
                        candidate["author_note"] = {k: note[k] for k in ("who", "question", "note")}

                known_chars = clarify.extract_character_names(run.clarifications)

                async def _edit(
                    pname: str, pcfg: ProviderConfig, inst: Provider,
                ) -> tuple[list[dict[str, Any]], list[str]]:
                    return await edit_images(
                        sections, candidates, cast(LlmProvider, inst), cache=cache,
                        identity=f"{pname}:{pcfg.type}:{pcfg.model or ''}",
                        check_cancel=lambda: self._check_cancel(cancel_event),
                        known_characters=known_chars or None,
                    )

                try:
                    selected, asset_warnings = await self._call_with_fallback(llm_chain, _edit, run.warnings, "Assets")
                except ProviderCallError as exc:
                    selected, asset_warnings = [], [f"配图编排失败，已保留无图正文：{exc.message}"]
                self._check_cancel(cancel_event)
                place_images(sections, selected)
                assets = {"images": selected, "warnings": asset_warnings, "draft_key": _draft_key(sections)}
                atomic_write_json(run.run_dir / "assets.json", assets)
                run.article["sections"] = sections
                run.article["asset_warnings"] = asset_warnings
                run.completed_stages.append("assets")
                self._save(run)
            if _stop_after("assets"):
                run.status = "succeeded"
                self._update(run, "done", 1.0, "已完成（assets）")
                return

            # Stage 10 & 11: export + qa
            if _should_run("export") or _should_run("qa"):
                self._check_cancel(cancel_event)
                self._update(run, "export", 0.95, "导出微信图文并执行 QA 审阅")
                run_payload = run.to_dict()
                manifest = export_article(run_payload, run.project_root / "output")
                run.images = manifest.get("images", [])
                run.review = dict(run_payload.get("review") or {})
                run.article["markdown"] = (run.project_root / "output" / "article.md").read_text(encoding="utf-8")
                run.article["html"] = (run.project_root / "output" / "article.html").read_text(encoding="utf-8")
                atomic_write_json(run.run_dir / "review.json", run.review)
                run.completed_stages.extend(["export", "qa"])

            run.status = "succeeded"
            self._update(run, "done", 1.0, "完成")
        except DensifyError as exc:
            if exc.code == "RUN_CANCELLED":
                run.status = "cancelled"
                run.error = exc.message
                self._update(run, "cancelled", run.progress, "已取消")
                return
            run.status = "failed"
            run.error = str(exc)[:1000]
            self._update(run, "failed", run.progress, "失败")
        except Exception as exc:
            run.status = "failed"
            run.error = str(exc)[:1000]
            self._update(run, "failed", run.progress, "失败")


def _provider_chain(config: Config, task: Task) -> list[tuple[str, ProviderConfig, Provider]]:
    selected = config.selected(task)
    if selected is None:
        return []
    chain: list[tuple[str, ProviderConfig, Provider]] = []
    refs: list[str] = [f"{task}.{selected[0]}", *getattr(config.fallback, task)]
    for ref in refs:
        _, _, name = ref.partition(".")
        pcfg = config.provider(task, name)
        chain.append((name, pcfg, build(task, name, pcfg)))
    return chain


async def _call_with_fallback(
    chain: Sequence[tuple[str, ProviderConfig, Provider]],
    invoke: Callable[[str, ProviderConfig, Provider], Awaitable[T]],
    warnings: list[str],
    label: str,
) -> T:
    last_error: Exception | None = None
    for idx, (name, pcfg, instance) in enumerate(chain):
        try:
            return await invoke(name, pcfg, instance)
        except ProviderCallError as exc:
            last_error = exc
            if idx + 1 < len(chain):
                warnings.append(f"{label}（{name}）失败，降级到备用：{exc.message}")
                continue
            raise
    assert last_error is not None  # pragma: no cover
    raise last_error


manager = RunManager()
