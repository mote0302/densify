"""桌面端后台线程：在 QThread 里跑 asyncio 管线，支持取消。"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QThread, Signal

from densify.core.config import Config
from densify.media.sources import Source
from densify.pipeline.runner import RunManager, RunState
from densify.writer.style_fetch import is_url


class PipelineWorker(QThread):
    """把一次转换放到后台线程，避免阻塞 UI。"""

    progress = Signal(str, float, str)
    finished_ok = Signal(str, str, str)
    failed = Signal(str)
    pictures_requested = Signal(object, str)

    def __init__(
        self,
        config: Config,
        *,
        source: Path,
        workspace: Path,
        style: Path | str | None,
        target_chars: int,
        sampling: str,
        style_preset: str = "auto",
        brief: str = "",
        resume_run: RunState | None = None,
        from_stage: str | None = None,
        sources: list[Source] | None = None,
        ask_before_writing: bool = False,
    ) -> None:
        super().__init__()
        self.config = config
        self.source = source
        self.sources = [{**asdict(s), "uncertain": s.uncertain} for s in sources or [] if s.included]
        self.workspace = workspace
        self.style = style
        self.style_preset = (style_preset or "auto").strip() or "auto"
        self.target_chars = target_chars
        self.sampling = sampling
        self.brief = brief.strip()
        self.resume_run = resume_run
        self.from_stage = from_stage
        self._cancel_event = threading.Event()
        self.ask_before_writing = ask_before_writing
        self._answered = threading.Event()
        self._response: dict[str, Any] = {}

    def answer_pictures(self, response: dict[str, Any]) -> None:
        """从主线程返回已确认的回答，空内容表示跳过。"""
        self._response = response
        self._answered.set()

    async def _ask(self, cards: list[dict[str, Any]], notice: str) -> dict[str, Any]:
        self._answered.clear()
        self.pictures_requested.emit(cards, notice)
        while not self._answered.is_set() and not self._cancel_event.is_set():
            await asyncio.sleep(0.1)
        return self._response


    def request_cancel(self) -> None:
        """请求取消当前正在执行的管线。"""
        self._cancel_event.set()

    def run(self) -> None:
        try:
            asyncio.run(self._run())
        except Exception as exc:  # 兜底：线程内异常必须回到 UI
            self.failed.emit(str(exc))

    async def _run(self) -> None:
        manager = RunManager()
        if self.resume_run is not None:
            run = manager.load_from_dir(self.resume_run.run_dir) or self.resume_run
            workspace = run.project_root
            if self.brief != run.brief and (self.brief or run.brief):
                run.brief = self.brief
                manager._save(run)
            if self.style_preset != run.style_preset:
                run.style_preset = self.style_preset
                manager._save(run)
            run.on_update = self._on_update
            await manager.execute(
                run,
                self.config,
                cancel_event=self._cancel_event,
                from_stage=self.from_stage,
                ask_pictures=self._ask if self.ask_before_writing else None,
            )
        else:
            workspace = self.workspace
            style_url = str(self.style).strip() if is_url(self.style) else None
            style_path = (
                None
                if style_url or self.style is None
                else (self.style if isinstance(self.style, Path) else Path(self.style).expanduser())
            )
            run = manager.create(
                project_id=uuid4().hex[:12],
                project_root=workspace,
                source_path=self.source,
                sources=self.sources,
                style_path=style_path,
                style_url=style_url,
                style_preset=self.style_preset,
                brief=self.brief,
                target_chars=self.target_chars,
                sampling=self.sampling,
            )
            run.on_update = self._on_update
            await manager.execute(
                run, self.config, cancel_event=self._cancel_event,
                ask_pictures=self._ask if self.ask_before_writing else None,
            )

        if run.status == "succeeded":
            article = str(run.article.get("title", "未命名"))
            html_path = str(workspace / "output" / "article.html")
            self.finished_ok.emit(article, str(workspace / "output"), html_path)
        else:
            self.failed.emit(run.error or "转换失败")

    def _on_update(self, run: RunState) -> None:
        self.progress.emit(run.stage, run.progress, run.message)


def new_workspace(output_root: Path, source: Path) -> Path:
    """为一次转换建立独立 workspace，避免覆盖历史产物。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    workspace = output_root.expanduser() / f"{source.stem}-{stamp}"
    try:
        workspace.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        workspace = workspace.with_name(f"{workspace.name}-{uuid4().hex[:6]}")
        workspace.mkdir()
    return workspace
