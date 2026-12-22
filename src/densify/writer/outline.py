"""提纲生成与覆盖率校验（含时间线兜底模板）。"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from densify.core.errors import ProviderCallError
from densify.pipeline.cache import StageCache
from densify.pipeline.clarify import note_text
from densify.prompts.registry import get_prompt
from densify.providers.base import LlmProvider


class ImageSlot(BaseModel):
    """章节配图占位。"""

    slot_id: str = "img-1"
    after_paragraph: int = 1
    intent: str = ""


class EditorialEvent(BaseModel):
    """一件值得写的事。首个引用是主事实，其余用于补充或佐证。"""

    summary: str = Field(min_length=1, max_length=160)
    fact_ids: list[str] = Field(min_length=1)


class OmittedFact(BaseModel):
    """记录编辑放弃某个事实的理由。"""

    fact_id: str
    reason: str = Field(min_length=1, max_length=120)


class OutlineSection(BaseModel):
    """提纲章节。"""

    id: str = ""
    heading: str
    purpose: str = ""
    fact_ids: list[str] = Field(default_factory=list)
    target_chars: int = Field(default=400, ge=100, le=5000)
    events: list[EditorialEvent] = Field(default_factory=list)
    image_slots: list[ImageSlot] = Field(default_factory=list)


class ArticleOutline(BaseModel):
    """LLM 提纲输出 schema。"""

    title_candidates: list[str] = Field(default_factory=list)
    selected_title: str
    angle: str = ""
    genre: Literal["experience", "technical", "general"] = "general"
    omitted: list[OmittedFact] = Field(default_factory=list)
    dek: str = ""
    sections: list[OutlineSection] = Field(default_factory=list)


def _fallback_outline(
    active_facts: list[dict[str, Any]],
    timeline: dict[str, Any],
    *,
    target_chars: int,
) -> ArticleOutline:
    ordered = sorted(active_facts, key=lambda item: int(item.get("start_ms", 0)))
    if not ordered:
        events = list(timeline.get("events", []))
        title = "视频内容整理"
        dek = str(events[0]["text"])[:100] if events else "基于视频画面与语音生成。"
        return ArticleOutline(
            title_candidates=[title],
            selected_title=title,
            dek=dek,
            sections=[
                OutlineSection(
                    id="s1",
                    heading="核心内容整理",
                    purpose="按时间顺序梳理视频画面与语音",
                    fact_ids=[],
                    target_chars=target_chars,
                    image_slots=[ImageSlot(slot_id="img-1", after_paragraph=1, intent="代表画面")],
                )
            ],
        )

    bucket_count = max(2, min(5, (len(ordered) + 2) // 3))
    size = max(1, (len(ordered) + bucket_count - 1) // bucket_count)
    sections: list[OutlineSection] = []
    per_chars = max(200, target_chars // bucket_count)
    for idx in range(0, len(ordered), size):
        group = ordered[idx : idx + size]
        sec_no = len(sections) + 1
        start_s = int(group[0]["start_ms"]) // 1000
        sections.append(
            OutlineSection(
                id=f"s{sec_no}",
                heading=f"要点 {sec_no}：{str(group[0]['claim'])[:16]}",
                purpose="整理该时间段的关键事实",
                fact_ids=[str(item["id"]) for item in group],
                target_chars=per_chars,
                image_slots=[ImageSlot(slot_id=f"img-{sec_no}", after_paragraph=1, intent=f"{start_s}s 附近画面")],
            )
        )
    top_claim = str(max(ordered, key=lambda item: float(item.get("importance", 0.0)))["claim"])
    return ArticleOutline(
        title_candidates=[top_claim[:48]],
        selected_title=top_claim[:48] or "视频内容解析",
        dek=top_claim[:110],
        sections=sections,
    )


async def build_outline(
    facts: dict[str, Any],
    timeline: dict[str, Any],
    style_profile: dict[str, Any],
    *,
    target_chars: int,
    llm: LlmProvider,
    brief: str = "",
    cache: StageCache | None = None,
    cache_identity: str = "",
) -> dict[str, Any]:
    """选取跨片事件，保留每组证据，不强制写入所有高分事实。"""
    active_facts = [item for item in facts.get("facts", []) if item.get("status") == "active"]
    ranked = sorted(
        active_facts,
        key=lambda f: (
            bool(f.get("author_note")),
            f.get("fact_type") == "quote",
            bool(f.get("entities")),
            float(f.get("importance", 0)),
            -int(f["start_ms"]),
        ),
        reverse=True,
    )
    # 先给不同原片留位置，再补高价值证据，避免长片的相似画面占满候选。
    representatives: dict[int, str] = {}
    for fact in ranked:
        for ev in fact.get("evidence", []):
            if "clip_order" in ev:
                representatives.setdefault(ev["clip_order"], fact["id"])
    priority = set(representatives.values())
    top_facts = sorted(ranked, key=lambda f: (not f.get("author_note"), f["id"] not in priority))[:120]
    fact_map = {str(f["id"]): f for f in top_facts}

    def sources(item: dict[str, Any]) -> str:
        orders = sorted({ev["clip_order"] for ev in item.get("evidence", []) if "clip_order" in ev})
        return "原片" + "/".join(map(str, orders)) if orders else "单片"

    degraded = False
    warnings: list[str] = []
    prompt_spec = get_prompt("outline")

    facts_summary = "\n".join(
        f"- {item['id']} ({sources(item)}, {item.get('fact_type', 'fact')}, imp={item['importance']}, "
        f"{int(item['start_ms']) / 1000:.1f}-{int(item['end_ms']) / 1000:.1f}s): {item['claim']}{note_text(item)}"
        for item in sorted(top_facts, key=lambda f: int(f.get("start_ms", 0)))
    )
    style_brief = json.dumps(
        {
            "name": style_profile.get("name"),
            "structure": style_profile.get("structure"),
            "tone": style_profile.get("tone"),
            "person": (style_profile.get("syntax") or {}).get("person"),
            "forbidden_words": (style_profile.get("lexicon") or {}).get("forbidden") or [],
        },
        ensure_ascii=False,
    )
    clean_brief = brief.strip()
    brief_block = (
        f"作者背景设定与写作要点（全篇通用，请自然融入并严格沿用人物称呼，严禁写出“作者补充”）：\n{clean_brief}\n"
        if clean_brief
        else ""
    )
    user_prompt = (
        f"正文总字数上限：{target_chars}，允许短写\n"
        f"风格画像：{style_brief}\n"
        f"{brief_block}"
        f"可用事实清单（共 {len(top_facts)} 条）：\n{facts_summary or '（无可用事实）'}"
    )

    outline_obj: ArticleOutline | None = None
    if not active_facts:
        outline_obj = _fallback_outline(top_facts, timeline, target_chars=target_chars)
        degraded = True
        warnings.append("无有效原子事实，提纲退化为时间轴兜底模板")
    else:
        cache_key = ""
        if cache is not None:
            cache_key = cache.make_key("outline", cache_identity, prompt_spec.digest, str(target_chars), user_prompt)
            cached = cache.get("outline", cache_key)
            if isinstance(cached, dict):
                outline_obj = ArticleOutline.model_validate(cached)
        if outline_obj is None:
            try:
                outline_obj = await llm.complete_json(
                    system=prompt_spec.text,
                    user=user_prompt,
                    schema=ArticleOutline,
                    temperature=0.3,
                )
                if not any(
                    fid in fact_map
                    for sec in outline_obj.sections[:8]
                    for fid in ([f for ev in sec.events for f in ev.fact_ids] if sec.events else sec.fact_ids)
                ):
                    raise ProviderCallError("提纲未包含任何章节")
                if cache is not None and cache_key:
                    cache.put("outline", cache_key, outline_obj.model_dump())
            except ProviderCallError as exc:
                outline_obj = _fallback_outline(top_facts, timeline, target_chars=target_chars)
                degraded = True
                warnings.append(f"LLM 提纲生成失败，退化为规则模板：{exc.message}")

    title = outline_obj.selected_title.strip() or (
        outline_obj.title_candidates[0].strip() if outline_obj.title_candidates else "未命名文章"
    )
    if len(title) > 64:
        title = title[:64]
        warnings.append("标题超过 64 字已截断")
    dek = outline_obj.dek.strip()
    if len(dek) > 120:
        dek = dek[:120]
        warnings.append("导语超过 120 字已截断")
    if any(word in title or word in dek for word in ("按原片", "这组素材", "一组出游原片", "原片顺序", "作者补充")):
        warnings.append("提纲标题或开篇含过程词汇，将由润色阶段清理")

    sections_out: list[dict[str, Any]] = []
    assigned_ids: set[str] = set()
    for idx, sec in enumerate(outline_obj.sections[:8], start=1):
        events = []
        filtered_ids: list[str] = []
        groups = sec.events or [
            EditorialEvent(summary=fact_map[fid]["claim"][:160], fact_ids=[fid])
            for fid in sec.fact_ids
            if fid in fact_map
        ]
        for group in groups:
            ids = list(dict.fromkeys(fid for fid in group.fact_ids if fid in fact_map and fid not in assigned_ids))
            if not ids:
                continue
            assigned_ids.update(ids)
            filtered_ids.extend(ids)
            required = [
                fid
                for fid in ids
                if fid == ids[0] or fact_map[fid].get("author_note") or fact_map[fid].get("fact_type") == "number"
            ]
            events.append({"summary": group.summary, "fact_ids": ids, "required_ids": required})
        if not filtered_ids and active_facts:
            continue
        slots = [slot.model_dump() for slot in sec.image_slots] or [
            {"slot_id": f"img-{idx}", "after_paragraph": 1, "intent": sec.heading}
        ]
        sections_out.append(
            {
                "id": sec.id or f"s{idx}",
                "heading": sec.heading.strip() or f"第 {idx} 节",
                "purpose": sec.purpose.strip(),
                "fact_ids": filtered_ids,
                "target_chars": int(sec.target_chars),
                "events": events,
                "image_slots": slots,
            }
        )

    requested = sum(sec["target_chars"] for sec in sections_out)
    if requested > target_chars:
        for section in sections_out:
            section["target_chars"] = max(1, section["target_chars"] * target_chars // requested)
    reasons = {o.fact_id: o.reason for o in outline_obj.omitted}
    omitted = []
    for item in active_facts:
        fid = str(item["id"])
        if fid in assigned_ids:
            continue
        reason = reasons.get(fid, "提纲未选用，模型未给出具体原因") if fid in fact_map else "超出跨片候选数量上限"
        omitted.append({"fact_id": fid, "reason": reason})
    if active_facts and not sections_out:
        raise ProviderCallError("提纲没有可用的事件证据")

    return {
        "version": "outline-2",
        "genre": outline_obj.genre,
        "angle": outline_obj.angle,
        "omitted": omitted,
        "title_candidates": outline_obj.title_candidates[:3] or [title],
        "selected_title": title,
        "dek": dek,
        "target_chars": target_chars,
        "sections": sections_out,
        "degraded": degraded,
        "warnings": warnings,
    }
