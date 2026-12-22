"""可跳过的看图提问、证据绑定与缓存。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from densify.pipeline.cache import StageCache
from densify.pipeline.clarify import (
    Questions,
    candidates,
    collect_answers,
    extract_character_names,
    fixed_questions,
    for_writing,
    global_brief_text,
    infer_source_hint,
    note_text,
    plan_questions,
)
from densify.writer.qa import evaluate_article


def _example(tmp_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    path = tmp_path / "example.jpg"
    Image.new("RGB", (30, 30)).save(path)
    frames = [{"index": i, "path": str(path), "pts_ms": i * 5000} for i in range(5)]
    vision = [{"index": i, "description": "小朋友展示展品", "quality": "clear"} for i in range(5)]
    facts = {
        "facts": [
            {
                "id": str(i),
                "claim": "小朋友展示展品",
                "status": "active",
                "start_ms": i * 5000,
                "end_ms": i * 5000 + 2000,
                "evidence": [{"frame_index": i}],
            }
            for i in range(5)
        ]
    }
    return facts, candidates(facts, frames, vision, [])


@pytest.mark.asyncio
async def test_question_cache_and_scoping(tmp_path: Path) -> None:
    facts, pool = _example(tmp_path)
    calls = []

    class Mock:
        async def complete_json(self, **kwargs: Any) -> Questions:
            calls.append(json.loads(kwargs["user"]))
            return Questions.model_validate({"questions": [{"candidate": 1, "question": "当时在做什么？"}]})

    cache = StageCache(tmp_path / "cache")
    llm = Mock()
    cards = await plan_questions(pool, "", llm, cache, "mock")
    assert await plan_questions(pool, "", llm, cache, "mock") == cards
    assert len(calls) == 1 and str(tmp_path) not in json.dumps(calls)
    assert len(fixed_questions(pool)) == 3
    response = collect_answers(cards, {"answers": {0: {"who": "小禾", "note": "在参观"}}})
    enriched = for_writing(facts, response)
    note = note_text(enriched["facts"][1])
    assert "小禾" in note and "仅对此事实补充" not in note and "作者补充" not in note
    assert not note_text(enriched["facts"][0]) and not note_text(facts["facts"][1])
    qa = evaluate_article(
        article={"sections": [{"blocks": [{"text": "小禾在展柜前看得很认真。", "fact_ids": ["2"]}]}]},
        facts=facts,
        timeline={},
        images=[],
        clarifications=response,
    )
    assert not any(item["code"] == "NAME_SCOPE" for item in qa["issues"])
    qa_missing = evaluate_article(
        article={"sections": [{"blocks": [{"text": "大家在参观。", "fact_ids": ["2"]}]}]},
        facts=facts,
        timeline={},
        images=[],
        clarifications=response,
    )
    assert any(item["code"] == "UNUSED_ANSWER" for item in qa_missing["issues"])

    assert infer_source_hint(Path("/tmp/2026-10-02_唐山")) == "2026年10月2日 · 唐山"
    assert infer_source_hint(Path("/tmp/vacation_clip.mp4")) == "vacation clip"


def test_partial_submit_and_skip(tmp_path: Path, qapp: Any) -> None:
    from densify.desktop.clarify_dialog import ClarifyDialog

    _, pool = _example(tmp_path)
    cards = fixed_questions(pool)
    dialog = ClarifyDialog(cards, default_topic="2026年10月2日 · 唐山")
    assert dialog.topic_edit.text() == "2026年10月2日 · 唐山"
    dialog.characters_edit.setText("我（爸爸）、豆豆、苗苗")
    dialog.pov_combo.setCurrentText("第一人称（我）")
    dialog.fields[0][0].setText("小禾")
    dialog.fields[1][1].setText("展品")
    dialog.context.setText("假期参观")
    dialog.skip(0)
    dialog.accept()
    result = collect_answers(cards, dialog.response())
    assert len(result["answers"]) == 1 and result["context"] == "假期参观"
    assert result["answers"][0]["fact_id"] == cards[1]["fact_id"]
    assert result["global"] == {
        "trip_or_topic": "2026年10月2日 · 唐山",
        "characters": "我（爸爸）、豆豆、苗苗",
        "pov": "第一人称（我）",
    }
    assert extract_character_names(result) == ["我", "爸爸", "豆豆", "苗苗"]
    brief = global_brief_text(result)
    assert "豆豆" in brief and "第一人称（我）" in brief and "严禁在正文写出“作者补充”" in brief
    dialog.skip_all.click()
    assert not dialog.response() and not dialog.cancelled
    dialog.deleteLater()


def test_worker_to_window(tmp_path: Path, qapp: Any) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    from densify.core.config import Config
    from densify.desktop.clarify_dialog import ClarifyDialog
    from densify.desktop.window import MainWindow
    from densify.desktop.worker import PipelineWorker

    _, pool = _example(tmp_path)
    responses = []

    class Worker(PipelineWorker):
        async def _run(self) -> None:
            responses.append(await self._ask(fixed_questions(pool), ""))

    window = MainWindow()
    assert window.ask_checkbox.isChecked()
    worker = Worker(
        Config(),
        source=tmp_path,
        workspace=tmp_path,
        style=None,
        target_chars=800,
        sampling="standard",
        ask_before_writing=True,
    )
    window.worker = worker
    worker.pictures_requested.connect(window._show_questions)
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    timer = QTimer()

    def submit() -> None:
        dialog = qapp.activeModalWidget()
        if isinstance(dialog, ClarifyDialog):
            dialog.fields[0][1].setText("示例场景")
            dialog.accept()

    timer.timeout.connect(submit)
    timer.start(20)
    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(worker.request_cancel)
    guard.start(4000)
    worker.start()
    loop.exec()
    timer.stop()
    guard.stop()
    worker.wait()
    assert responses[0]["answers"][0]["note"] == "示例场景"
    window.close()
    window.deleteLater()
    worker.deleteLater()
