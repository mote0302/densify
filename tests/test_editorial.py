"""用模拟编辑决定检查事件取舍、数字与成稿边界。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from densify.distill.facts import _same_claim
from densify.writer.draft import draft_article
from densify.writer.outline import build_outline
from densify.writer.qa import evaluate_article


class Editor:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def complete_json(self, *, system: str, user: str, schema: type[BaseModel], temperature: float) -> BaseModel:
        self.prompts.append(user)
        if schema.__name__ == "ArticleOutline":
            assert "原片1" in user and "原片2" in user
            return schema.model_validate(
                {
                    "selected_title": "伸手试试看",
                    "angle": "孩子的勇气",
                    "genre": "experience",
                    "sections": [
                        {
                            "heading": "托蜥蜴",
                            "target_chars": 800,
                            "events": [{"summary": "孩子托起蜥蜴", "fact_ids": ["a", "b"]}],
                        },
                        {"heading": "重复镜头", "events": [{"summary": "托蜥蜴", "fact_ids": ["a", "unknown"]}]},
                    ],
                    "omitted": [{"fact_id": "c", "reason": "旁观者的衣服与事件无关"}],
                }
            )
        assert "孩子的勇气" in user and "托起蜥蜴" in user
        text = "孩子托起蜥蜴。" if "请重写这一节" in user else "镜头转向孩子，" * 120
        return schema.model_validate({"blocks": [{"kind": "paragraph", "text": text, "fact_ids": ["a"]}]})


def _fact(key: str, text: str, clip: int) -> dict[str, Any]:
    return {
        "id": key,
        "status": "active",
        "claim": text,
        "importance": 0.95,
        "start_ms": clip * 1000,
        "end_ms": clip * 1000 + 500,
        "evidence": [{"clip_order": clip}],
    }


@pytest.mark.asyncio
async def test_selection_keeps_unselected_facts_out_of_draft() -> None:
    facts = {
        "facts": [
            _fact("a", "孩子托起蜥蜴", 1),
            _fact("b", "另一个角度拍到孩子捧蜥蜴", 2),
            _fact("c", "围观者穿花衣服", 2),
        ]
    }
    editor: Any = Editor()
    outline = await build_outline(facts, {}, {}, target_chars=500, llm=editor)
    assert len(outline["sections"]) == 1
    assert outline["sections"][0]["fact_ids"] == ["a", "b"]
    assert outline["sections"][0]["target_chars"] == 500
    article = await draft_article(outline, facts, {}, llm=editor)
    assert len(editor.prompts) == 3
    assert "花衣服" not in editor.prompts[-1]
    assert article["sections"][0]["paragraphs"] == ["孩子托起蜥蜴。"]
    report = evaluate_article(article=article, facts=facts, timeline={}, images=[])
    assert report["event_coverage"]["rate"] == 1 and report["coverage"]["rate"] == 0.333
    assert report["status"] == "approved"
    assert report["omitted"][0]["reason"] == "旁观者的衣服与事件无关"
    report = evaluate_article(
        article=article,
        facts=facts,
        timeline={},
        images=[],
        clarifications={"answers": [{"fact_id": "c", "who": "", "note": "重要背景"}]},
    )
    assert report["status"] == "needs_review" and any(i["code"] == "UNUSED_ANSWER" for i in report["issues"])


def test_numeric_result_cannot_be_merged_or_cited_without_value() -> None:
    prefix = "实验室里用相同型号的传感器连续监测该设备在稳定负载条件下测得的峰值功耗为"
    assert not _same_claim(prefix + "45W", prefix + "46W")
    assert not _same_claim(prefix + "45W", prefix + "45kW")
    assert _same_claim(prefix + "45W", prefix + "45W")
    fact = dict(_fact("p", prefix + "45W", 1), fact_type="number")
    event = {"summary": "峰值功耗", "fact_ids": ["p"], "required_ids": ["p"]}
    block = {"text": "峰值为45kW。", "fact_ids": ["p"]}
    article = {"sections": [{"events": [event], "blocks": [block]}]}
    qa = evaluate_article(article=article, facts={"facts": [fact]}, timeline={}, images=[])
    assert qa["event_coverage"]["rate"] == 0 and qa["status"] == "needs_review"
    block["text"] = "峰值为 45 W。"
    assert (
        evaluate_article(article=article, facts={"facts": [fact]}, timeline={}, images=[])["event_coverage"]["rate"]
        == 1
    )


def test_missing_answer_when_fact_is_cited() -> None:
    article = {"sections": [{"blocks": [{"text": "孩子托起蜥蜴。", "fact_ids": ["a"]}]}]}
    facts = {"facts": [_fact("a", "孩子托起蜥蜴", 1)]}
    report = evaluate_article(
        article=article,
        facts=facts,
        timeline={},
        images=[],
        clarifications={"answers": [{"fact_id": "a", "who": "小禾", "note": "第一次体验"}]},
    )
    assert report["status"] == "needs_review" and report["issues"][0]["code"] == "UNUSED_ANSWER"


def test_preset_style_and_auto_genre_match() -> None:
    from densify.writer.style import preset_style_profile, resolve_style_for_genre

    auto_base = preset_style_profile("tech_deep")
    auto_base["preset"] = "auto"

    exp = resolve_style_for_genre(auto_base, "experience", "auto")
    assert exp["preset"] == "travel_story" and "游记" in exp["name"]
    assert "按原片" in exp["lexicon"]["forbidden"]

    tech = resolve_style_for_genre(auto_base, "technical", "auto")
    assert tech["preset"] == "tech_deep"

    gen = resolve_style_for_genre(auto_base, "general", "auto")
    assert gen["preset"] == "wechat_essay"

    forced = resolve_style_for_genre(auto_base, "experience", "vlog_lively")
    assert forced["preset"] == "vlog_lively"

    ref = {"source_count": 1, "name": "定制参考风"}
    assert resolve_style_for_genre(ref, "experience", "travel_story") is ref


@pytest.mark.asyncio
async def test_polish_cleans_machine_phrases_and_preserves_metadata() -> None:
    from densify.core.errors import ProviderCallError
    from densify.writer.polish import polish_article

    calls: list[str] = []

    class PolishMock:
        async def complete_json(
            self,
            *,
            system: str,
            user: str,
            schema: type[BaseModel],
            temperature: float,
        ) -> BaseModel:
            del system, temperature
            calls.append(user)
            if "按以下审校意见" not in user:
                return schema.model_validate(
                    {
                        "title": "按原片看唐山",
                        "dek": "这组素材带你走进现场。",
                        "sections": [
                            {
                                "id": "s1",
                                "heading": "初见现场",
                                "blocks": [
                                    {
                                        "kind": "paragraph",
                                        "role": "body",
                                        "text": "穿红白上衣的女孩走上前。",
                                        "fact_ids": ["a"],
                                    }
                                ],
                            }
                        ],
                        "closing": "收尾。",
                    }
                )
            return schema.model_validate(
                {
                    "title": "唐山秋日漫游",
                    "dek": "风吹过红砖墙，孩子在铁轨旁停住了脚步。",
                    "sections": [
                        {
                            "id": "s1",
                            "heading": "初见现场",
                            "blocks": [
                                {
                                    "kind": "paragraph",
                                    "role": "transition",
                                    "text": "走过红砖院落，大家放慢脚步。",
                                    "fact_ids": [],
                                },
                                {
                                    "kind": "paragraph",
                                    "role": "body",
                                    "text": "豆豆试探着托起那只小蜥蜴。",
                                    "fact_ids": ["a"],
                                },
                            ],
                        }
                    ],
                    "closing": "回程的风里，记住了孩子的勇敢。",
                }
            )

    facts = {"facts": [_fact("a", "孩子托起蜥蜴", 1)]}
    draft = {
        "title": "原片记录",
        "dek": "按原片顺序记录",
        "angle": "孩子的勇气",
        "genre": "experience",
        "omitted": [],
        "sections": [
            {
                "id": "s1",
                "heading": "托蜥蜴",
                "fact_ids": ["a"],
                "events": [{"summary": "托蜥蜴", "fact_ids": ["a"], "required_ids": ["a"]}],
                "image_slots": [{"slot_id": "img-1", "after_paragraph": 1, "intent": "现场"}],
                "blocks": [{"kind": "paragraph", "role": "body", "text": "孩子托起蜥蜴。", "fact_ids": ["a"]}],
            }
        ],
    }
    polished = await polish_article(draft, facts, {}, llm=PolishMock(), target_chars=800)
    assert len(calls) == 2
    assert polished["polished"] is True
    assert polished["title"] == "唐山秋日漫游"
    assert polished["sections"][0]["events"] == draft["sections"][0]["events"]
    assert polished["sections"][0]["image_slots"] == draft["sections"][0]["image_slots"]
    assert "记住了孩子的勇敢" in polished["closing"]

    qa = evaluate_article(article=polished, facts=facts, timeline={}, images=[])
    assert qa["status"] == "approved"
    assert not qa["unsupported_sentences"]

    class BrokenMock:
        async def complete_json(self, **kwargs: Any) -> BaseModel:
            raise ProviderCallError("润色不可用")

    degraded = await polish_article(draft, facts, {}, llm=BrokenMock(), target_chars=800)
    assert degraded["polished"] is False and degraded["degraded"] is True
    assert any("润色失败" in w for w in degraded["warnings"])
