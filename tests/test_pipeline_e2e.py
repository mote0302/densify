"""端到端多阶段管线与 CLI 测试（合成视频 + Mock Provider）。"""

from __future__ import annotations

import json
import re
import subprocess
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from pydantic import BaseModel
from typer.testing import CliRunner

from densify.cli import app as cli_app
from densify.core.config import Config, ProviderConfig, Task
from densify.media.binaries import find_binary
from densify.media.sources import preview_bytes, scan_directory
from densify.pipeline.runner import RunManager, RunState
from densify.providers.base import (
    AsrSegment,
    OcrBlock,
    OcrMode,
    ProviderCapability,
    VisionContext,
    VisionObservation,
)


def _make_synthetic_video(target: Path, duration_s: int = 4) -> Path:
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg 未安装")
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration_s}:size=320x240:rate=10",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_s}:sample_rate=16000",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(target),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return target


class _MockAsr:
    name = "mock_asr"
    task = "asr"
    capability = ProviderCapability()

    def __init__(self, counter: dict[str, int]) -> None:
        self.counter = counter

    async def transcribe(self, audio_path: Path, *, language: str = "zh", progress: Any = None) -> list[AsrSegment]:
        del audio_path, language, progress
        self.counter["asr"] += 1
        return [
            AsrSegment(start_ms=200, end_ms=1800, text="这台设备测试能耗下降了20%。"),
            AsrSegment(start_ms=2000, end_ms=3600, text="实测峰值温度控制在45度以内。"),
        ]


class _MockOcr:
    name = "mock_ocr"
    task = "ocr"
    capability = ProviderCapability()

    def __init__(self, counter: dict[str, int]) -> None:
        self.counter = counter

    async def recognize(self, image: bytes, *, mode: OcrMode = "screen", hints: Any = None) -> list[OcrBlock]:
        del image, hints
        self.counter[f"ocr_{mode}"] += 1
        if mode == "subtitle":
            return [
                OcrBlock(
                    text="这台设备测试能耗下降了20%",
                    bbox=(0.1, 0.8, 0.8, 0.1),
                    confidence=0.95,
                    kind="subtitle",
                )
            ]
        return [OcrBlock(text="实验室测试卡片", bbox=(0.1, 0.1, 0.3, 0.08), confidence=0.92, kind="screen_text")]


class _MockVlm:
    name = "mock_vlm"
    task = "vlm"
    capability = ProviderCapability()

    def __init__(self, counter: dict[str, int]) -> None:
        self.counter = counter

    async def observe(self, image: bytes, *, context: VisionContext) -> VisionObservation:
        del image
        self.counter["vlm"] += 1
        return VisionObservation(
            description=f"第 {context.pts_ms}ms 展示彩色测试信号与传感器读数。",
            subjects=["测试台"],
            actions=["展示"],
            objects=["传感器"],
            visible_text=["实验室测试卡片"],
            shot_type="medium",
            quality="clear",
            importance=0.85,
        )


class _MockLlm:
    name = "mock_llm"
    task = "llm"
    capability = ProviderCapability(supports_json_mode=True)

    def __init__(self, counter: dict[str, int]) -> None:
        self.counter = counter

    async def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: type[BaseModel],
        temperature: float = 0.2,
    ) -> BaseModel:
        del temperature
        self.counter["llm"] += 1
        name = schema.__name__
        if name == "DistillResponse":
            refs = re.findall(r"\[(e\d{4})\s*\|", user)
            first_ref = refs[0] if refs else "e0001"
            second_ref = refs[-1] if refs else first_ref
            return schema.model_validate(
                {
                    "facts": [
                        {
                            "claim": "设备实测能耗下降了20%",
                            "fact_type": "number",
                            "start_ms": 0,
                            "end_ms": 2000,
                            "evidence": [{"kind": "subtitle", "ref": first_ref}],
                            "importance": 0.9,
                            "entities": ["测试台"],
                        },
                        {
                            "claim": "峰值温度控制在45度以内",
                            "fact_type": "number",
                            "start_ms": 1800,
                            "end_ms": 3800,
                            "evidence": [{"kind": "speech", "ref": second_ref}],
                            "importance": 0.85,
                            "entities": ["传感器"],
                        },
                    ],
                    "entities": [{"name": "传感器", "type": "device"}],
                }
            )
        if name == "StyleLlmResponse":
            return schema.model_validate(
                {
                    "name": "冷静实测风",
                    "intro_pattern": "数据切入",
                    "ending": "结论收束",
                    "heading_style": "短句",
                    "rhetorical_devices": ["对比"],
                    "preferred_words": ["实测"],
                    "forbidden_words": ["众所周知"],
                    "excerpts": ["实测对比显示稳定表现。"],
                }
            )
        if name == "ArticleOutline":
            return schema.model_validate(
                {
                    "title_candidates": ["实测能耗降 20% & 温控 < 45 度"],
                    "selected_title": "实测能耗降 20% & 温控 < 45 度",
                    "dek": "实验室测试显示能耗下降20% & 峰值温度 < 45度。",
                    "sections": [
                        {
                            "id": "s1",
                            "heading": "能耗 & 温控实测 < 45度",
                            "purpose": "拆解核心指标",
                            "fact_ids": ["f0001", "f0002"],
                            "target_chars": 600,
                            "image_slots": [{"slot_id": "img-1", "after_paragraph": 1, "intent": "测试画面"}],
                        }
                    ],
                }
            )
        if name == "Questions":
            return schema.model_validate({"questions": [{"candidate": 0, "question": "这次是在什么场景下测试的？"}]})
        if name == "ImagePlan":
            return schema.model_validate({"images": [
                {"candidate": 0, "caption": "测试台展示传感器读数", "reason": "读数清晰"}
            ]})
        if name == "SectionDraft":
            return schema.model_validate(
                {
                    "blocks": [
                        {"kind": "paragraph", "text": "实测数据显示，设备能耗下降了20%。", "fact_ids": ["f0001"]},
                        {"kind": "quote", "text": "传感器峰值温度稳定控制在45度以内。", "fact_ids": ["f0002"]},
                    ]
                }
            )
        if name == "PolishedArticle":
            return schema.model_validate(
                {
                    "title": "实测能耗降 20% & 温控 < 45 度",
                    "dek": "实验室测试显示能耗下降20% & 峰值温度 < 45度。",
                    "sections": [
                        {
                            "id": "s1",
                            "heading": "能耗 & 温控实测 < 45度",
                            "blocks": [
                                {
                                    "kind": "paragraph",
                                    "role": "body",
                                    "text": "实测数据显示，设备能耗下降了20%。",
                                    "fact_ids": ["f0001"],
                                },
                                {
                                    "kind": "quote",
                                    "role": "body",
                                    "text": "传感器峰值温度稳定控制在45度以内。",
                                    "fact_ids": ["f0002"],
                                },
                            ],
                        }
                    ],
                    "closing": "一次完整实测下来，能耗与温控表现稳定。",
                }
            )
        raise AssertionError(f"未预期 schema: {name}; system={system[:40]}")


@pytest.mark.asyncio
async def test_pipeline_e2e_and_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = _make_synthetic_video(tmp_path / "input.mp4", duration_s=4)
    style_md = tmp_path / "style.md"
    style_md.write_text("# 标题\n\n实测对比显示稳定表现。短句先行，不讲空话。\n", encoding="utf-8")

    workspace = tmp_path / "ws"
    workspace.mkdir()
    counter = {"asr": 0, "ocr_screen": 0, "ocr_subtitle": 0, "vlm": 0, "llm": 0}

    def _fake_build(task: Task, name: str, config: ProviderConfig) -> Any:
        del name, config
        return {
            "asr": _MockAsr(counter),
            "ocr": _MockOcr(counter),
            "vlm": _MockVlm(counter),
            "llm": _MockLlm(counter),
        }[task]

    monkeypatch.setattr("densify.pipeline.runner.build", _fake_build)

    cfg = Config.model_validate(
        {
            "providers": {
                "asr": {"m": {"type": "xiaomi_audio"}},
                "ocr": {"m": {"type": "rapidocr"}},
                "vlm": {"m": {"type": "openai_chat", "base_url": "https://mock"}},
                "llm": {"m": {"type": "openai_chat", "base_url": "https://mock"}},
            },
            "selection": {"asr": "asr.m", "ocr": "ocr.m", "vlm": "vlm.m", "llm": "llm.m"},
        }
    )

    mgr = RunManager()
    mgr.index_path = tmp_path / "run_index.json"
    run1 = mgr.create(
        project_id="p1",
        project_root=workspace,
        source_path=video,
        style_path=style_md,
        target_chars=1500,
        sampling="standard",
    )
    await mgr.execute(run1, cfg)

    assert run1.status == "succeeded"
    assert counter["asr"] == 1
    assert counter["vlm"] >= 1
    assert counter["llm"] >= 5
    assert (run1.run_dir / "polished.json").is_file()

    out = workspace / "output"
    assert (out / "article.md").is_file()
    assert "一次完整实测下来，能耗与温控表现稳定" in (out / "article.md").read_text(encoding="utf-8")
    html_text = (out / "article.html").read_text(encoding="utf-8")
    assert "style=" in html_text
    assert "<script" not in html_text
    assert "&lt;" in html_text and "&amp;" in html_text  # HTML 转义验证
    assert (out / "images" / "001.jpg").is_file()
    assert (out / "cover.jpg").is_file()
    with Image.open(out / "cover.jpg") as cover:
        assert cover.size == (900, 383)

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assets = json.loads((run1.run_dir / "assets.json").read_text(encoding="utf-8"))
    assert assets["images"][0]["score"] == manifest["images"][0]["score"] == run1.review["images"][0]["score"]
    assert manifest["images"][0]["caption"] == "测试台展示传感器读数"
    assert manifest["cover"]["path"] == "cover.jpg"
    assert any(blk.get("fact_ids") for blk in manifest["blocks"])

    review = json.loads((out / "review.json").read_text(encoding="utf-8"))
    assert review["status"] in {"approved", "needs_review"}
    assert review["coverage"]["rate"] == 1.0
    assert review["density"]["facts"] == 2

    # 第二次在同 workspace 跑同视频：应当全面命中 StageCache，不再调模型！
    before = dict(counter)
    run2 = mgr.create(
        project_id="p1",
        project_root=workspace,
        source_path=video,
        style_path=style_md,
        target_chars=1500,
        sampling="standard",
    )
    await mgr.execute(run2, cfg)
    assert run2.status == "succeeded"
    assert counter == before

    # 同一目录内两条真实合成文件，反向选择，父任务只写一篇稿。
    _make_synthetic_video(tmp_path / "later.mp4", duration_s=5)
    chosen = list(reversed(scan_directory(tmp_path)))
    assert len(chosen) == 2
    combined = mgr.create(
        project_id="collection",
        project_root=workspace,
        source_path=tmp_path,
        sources=[asdict(item) for item in chosen],
        style_path=style_md,
        target_chars=1500,
        sampling="standard",
    )
    assert preview_bytes(chosen[0]).startswith(b"\xff\xd8")
    cancel = threading.Event()

    def interrupt_after_first(state: RunState) -> None:
        if "原片 2/2" in state.message:
            cancel.set()

    combined.on_update = interrupt_after_first
    await mgr.execute(combined, cfg, cancel_event=cancel)
    assert combined.status == "cancelled"
    messages: list[str] = []
    combined.on_update = lambda state: messages.append(state.message)
    async def _answer(cards: list[dict[str, Any]], notice: str) -> dict[str, Any]:
        assert not notice and len(cards) == 1 and cards[0]["source_id"] in {x.source_id for x in chosen}
        return {"answers": {0: {"note": "室内测试"}}}

    await mgr.execute(combined, cfg, from_stage="probe", ask_pictures=_answer)
    assert combined.clarifications["answers"][0]["note"] == "室内测试"
    assert "室内测试" not in (combined.run_dir / "facts.json").read_text()
    assert (combined.run_dir / "clarifications.json").exists()
    assert any("已复用原片 1/2" in msg for msg in messages)
    assert combined.status == "succeeded", combined.error
    assert combined.info["duration_ms"] == 9000
    assert len({f["index"] for f in combined.frames}) == len(combined.frames)
    for src in combined.sources:
        source_frames = [f for f in combined.frames if f["source_id"] == src["source_id"]]
        assert source_frames[0]["source_frame_index"] == 0
        assert source_frames[0]["pts_ms"] == src["offset_ms"] + source_frames[0]["source_pts_ms"]
    events = combined.timeline["events"]
    assert len({e["id"] for e in events}) == len(events)
    assert [events[0]["source_id"], events[-1]["source_id"]] == [item.source_id for item in chosen]
    assert combined.facts["facts"][0]["evidence"][0]["source_id"] == chosen[0].source_id
    assert combined.images and combined.images[0]["source_id"] in {item.source_id for item in chosen}
    assert (combined.run_dir / "sources.json").exists()
    restored = mgr.load_from_dir(combined.run_dir)
    assert restored and restored.sources == combined.sources
    assert restored.clarifications == combined.clarifications
    before = dict(counter)
    await mgr.execute(restored, cfg, from_stage="export")
    assert restored.status == "succeeded" and counter == before

    Path(chosen[0].path).write_bytes(b"replacement")
    await mgr.execute(restored, cfg, from_stage="probe")
    assert restored.status == "failed" and "发生变化" in str(restored.error)
    assert counter == before

    from densify.core.errors import ProviderCallError

    async def unavailable(*args: Any, **kwargs: Any) -> Any:
        raise ProviderCallError("离线失败测试")

    monkeypatch.setattr(_MockLlm, "complete_json", unavailable)
    run2.article["sections"][0]["heading"] = "新标题，触发选图重算"
    async def skip_fixed(cards: list[dict[str, Any]], notice: str) -> dict[str, Any]:
        assert 1 <= len(cards) <= 3 and "固定问题" in notice
        return {}

    run2.brief = "新的提问上下文"
    await mgr.execute(run2, cfg, from_stage="outline", until_stage="outline", ask_pictures=skip_fixed)
    assert run2.clarifications == {"answers": [], "context": ""}
    assert any("固定问题" in w for w in run2.warnings)
    await mgr.execute(run2, cfg, from_stage="assets")
    assert run2.status == "succeeded"
    assert run2.review["status"] == "needs_review"
    assert not run2.images
    assert any("配图编排失败" in w for w in run2.review["warnings"])


def test_cli_run_until_frames_and_inspect(tmp_path: Path) -> None:
    video = _make_synthetic_video(tmp_path / "cli_sample.mp4", duration_s=4)
    ws = tmp_path / "cli_ws"
    cfg_file = tmp_path / "global.toml"
    cfg_file.write_text("", encoding="utf-8")

    result = CliRunner().invoke(
        cli_app,
        [
            "run",
            str(video),
            "--out",
            str(ws),
            "--until",
            "frames",
            "--config",
            str(cfg_file),
        ],
    )
    assert result.exit_code == 0, result.stdout
    runs_dirs = list((ws / ".densify" / "runs").iterdir())
    assert len(runs_dirs) == 1

    inspect_res = CliRunner().invoke(
        cli_app,
        ["inspect", "frames", "--run-dir", str(runs_dirs[0])],
    )
    assert inspect_res.exit_code == 0
    assert "pts_ms" in inspect_res.stdout


@pytest.mark.asyncio
async def test_brief_flows_into_prompts_qa_and_run_persistence(tmp_path: Path) -> None:
    from densify.distill.facts import extract_facts
    from densify.writer.draft import draft_article
    from densify.writer.outline import build_outline
    from densify.writer.qa import evaluate_article

    captured_prompts: dict[str, str] = {}

    class _RecordingLlm(_MockLlm):
        async def complete_json(
            self,
            *,
            system: str,
            user: str,
            schema: type[BaseModel],
            temperature: float = 0.2,
        ) -> BaseModel:
            captured_prompts[schema.__name__] = user
            return await super().complete_json(
                system=system,
                user=user,
                schema=schema,
                temperature=temperature,
            )

    llm = _RecordingLlm({"llm": 0})
    brief_text = "【视频背景】2026年8月拍摄于上海万物博物馆，馆内新增2028号微缩展柜。\n【期望章节】按展厅动线分为两章。"
    timeline = {
        "duration_ms": 4000,
        "scenes": [{"id": "sc0001", "start_ms": 0, "end_ms": 4000}],
        "events": [
            {
                "id": "e0001",
                "ref": "a-0001",
                "kind": "speech",
                "start_ms": 0,
                "end_ms": 2000,
                "scene_id": "sc0001",
                "text": "设备能耗下降了20%，传感器温度45度。",
            }
        ],
    }

    facts = await extract_facts(timeline, llm, brief=brief_text)
    style_profile = {"name": "科普风", "structure": {}, "tone": {}, "lexicon": {}, "excerpts": []}
    outline = await build_outline(facts, timeline, style_profile, target_chars=1200, llm=llm, brief=brief_text)
    article = await draft_article(outline, facts, style_profile, llm=llm, brief=brief_text)

    assert "上海万物博物馆" in captured_prompts["DistillResponse"]
    assert "2028号微缩展柜" in captured_prompts["ArticleOutline"]
    assert "按展厅动线分为两章" in captured_prompts["SectionDraft"]

    article["sections"][0]["blocks"].append(
        {"kind": "paragraph", "text": "背景资料提到展厅新增 2028 号微缩展柜。", "fact_ids": ["f0001"]}
    )
    review = evaluate_article(
        article=article,
        facts=facts,
        timeline=timeline,
        images=[],
        brief=brief_text,
    )
    assert "2028" not in review["number_mismatches"]

    mgr = RunManager()
    mgr.index_path = tmp_path / "run_index.json"
    run = mgr.create(
        project_id="p_brief",
        project_root=tmp_path,
        source_path=tmp_path / "demo.mp4",
        style_path=None,
        brief=brief_text,
        target_chars=1200,
        sampling="standard",
    )
    restored = mgr.load_from_dir(run.run_dir)
    assert restored is not None
    assert restored.brief == brief_text
    legacy_dict = restored.to_dict()
    legacy_dict.pop("brief", None)
    assert RunState.from_dict(legacy_dict, project_root=tmp_path).brief == ""
