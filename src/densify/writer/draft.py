"""逐章写作（draft）：按提纲分章生成并校验证据与风格约束。"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from densify.core.errors import ProviderCallError
from densify.pipeline.cache import StageCache
from densify.pipeline.clarify import note_text
from densify.prompts.registry import get_prompt
from densify.providers.base import LlmProvider


class DraftBlock(BaseModel):
    """正文内容块。"""

    kind: Literal["paragraph", "quote", "list"] = "paragraph"
    role: Literal["body", "transition"] = "body"
    text: str = ""
    items: list[str] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)


class SectionDraft(BaseModel):
    """单章写作输出 schema。"""

    blocks: list[DraftBlock] = Field(default_factory=list)


def _fallback_section(section: dict[str, Any], fact_map: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for fid in section.get("fact_ids", []):
        fact = fact_map.get(str(fid))
        if fact is None:
            continue
        blocks.append(
            {
                "kind": "paragraph",
                "text": str(fact["claim"]),
                "items": [],
                "fact_ids": [str(fid)],
            }
        )
    if not blocks:
        blocks.append(
            {
                "kind": "paragraph",
                "text": str(section.get("purpose") or section.get("heading") or "内容待补充。"),
                "items": [],
                "fact_ids": [],
            }
        )
    return blocks


def _block_to_plain_text(block: dict[str, Any]) -> str:
    if block["kind"] == "list":
        return "；".join(str(item).strip() for item in block.get("items", []) if str(item).strip())
    return str(block.get("text", "")).strip()


def _length(text: str) -> int:
    return len(re.sub(r"\s+", "", text))


_MACHINE_STYLE_RE = re.compile(
    r"按原片|这组素材|原片顺序|音频里|画面(?:中|里|左侧|右侧)|这一帧|"
    r"镜头(?:转向|切到|一转|里)|仰拍|俯拍|倾斜构图|上下颠倒|倒置|入镜|"
    r"作者补充|作者注明|"
    r"一名(?:穿|戴|扎|老年|灰发|黑衣)|"
    r"穿.{1,12}(?:上衣|外套|马甲|背心|T恤|短袖|长袖|衬衫|裤子)"
)


def _revision_reasons(
    draft: SectionDraft,
    allowed: list[str],
    required: set[str],
    limit: int,
    previous: set[str],
) -> list[str]:
    paragraphs = [_block_to_plain_text(b.model_dump()) for b in draft.blocks]
    reasons = []
    if sum(_length(p) for p in paragraphs) > limit:
        reasons.append(f"压缩到 {limit} 字以内，优先删掉冗余场景、背景与重复比喻")
    if any(
        (b.role != "transition" and not b.fact_ids) or not set(b.fact_ids).issubset(allowed)
        for b in draft.blocks
    ):
        reasons.append("正文块必须且只能引用本节证据，仅纯过渡段可设 role='transition' 且 fact_ids=[]")
    if sum(1 for b in draft.blocks if b.role == "transition") > 1:
        reasons.append("每节最多保留 1 段过渡，其余请依托本节事实展开")
    missing = required.difference(fid for b in draft.blocks for fid in b.fact_ids)
    if missing:
        reasons.append("补上遗漏的关键事实与引用 " + "、".join(sorted(missing)))
    if len(set(paragraphs)) < len(paragraphs) or previous.intersection(paragraphs):
        reasons.append("删去和导语、前文或本节重复的段落")
    if any(_MACHINE_STYLE_RE.search(p) for p in paragraphs):
        reasons.append("彻底去除“原片/素材/音频里/画面中/镜头/倒置/作者补充”等机器旁白以及按衣着点名的写法，改写成自然文章")
    return reasons


async def draft_article(
    outline: dict[str, Any],
    facts: dict[str, Any],
    style_profile: dict[str, Any],
    *,
    llm: LlmProvider,
    brief: str = "",
    cache: StageCache | None = None,
    cache_identity: str = "",
) -> dict[str, Any]:
    """按提纲逐章生成正文块，单章失败退化为该章事实清单并标 needs_review。"""
    fact_map = {str(item["id"]): item for item in facts.get("facts", []) if item.get("status") == "active"}
    valid_ids = set(fact_map)
    prompt_spec = get_prompt("draft")

    excerpts = style_profile.get("excerpts") or []
    forbidden = (style_profile.get("lexicon") or {}).get("forbidden") or []
    style_header = json.dumps(
        {
            "name": style_profile.get("name"),
            "tone": style_profile.get("tone"),
            "syntax": style_profile.get("syntax"),
            "structure": style_profile.get("structure"),
            "forbidden_words": forbidden,
        },
        ensure_ascii=False,
    )
    few_shot = "\n---\n".join(excerpts[:3]) if excerpts else ""
    clean_brief = brief.strip()

    sections_in = list(outline.get("sections", []))
    sections_out: list[dict[str, Any]] = []
    warnings: list[str] = []
    degraded = bool(outline.get("degraded"))
    prev_tail = ""
    previous = {str(outline.get("dek") or "")}
    remaining = int(outline.get("target_chars") or 10000)
    angle = str(outline.get("angle") or "")
    prior_events: list[str] = []

    for idx, sec in enumerate(sections_in):
        sec_fact_ids = [str(fid) for fid in sec.get("fact_ids", []) if str(fid) in valid_ids]
        events = list(sec.get("events") or [])
        required = {fid for event in events for fid in event["required_ids"]}
        limit = min(remaining, int(sec.get("target_chars", 400)))
        reserve = sum(int(s.get("target_chars", 0)) for s in sections_in[idx + 1 :])
        available = max(limit, remaining - reserve)
        sec_facts_text = "\n".join(
            f"- [{fid} | {int(fact_map[fid]['start_ms']) / 1000:.1f}-"
            f"{int(fact_map[fid]['end_ms']) / 1000:.1f}s] {fact_map[fid]['claim']}{note_text(fact_map[fid])}"
            for fid in sec_fact_ids
        )
        next_heading = str(sections_in[idx + 1]["heading"]) if idx + 1 < len(sections_in) else "（结尾）"

        user_parts = [
            f"风格约束：{style_header}",
        ]
        if few_shot:
            user_parts.append(f"参考风格片段（仅模仿句式与节奏，禁止直接复制语句）：\n{few_shot}")
        if clean_brief:
            user_parts.append(
                f"全篇背景、人物称呼与写作要点（请全篇自然沿用，严禁写出“作者补充”）：\n{clean_brief}"
            )
        user_parts.extend(
            [
                f"文章标题：{outline.get('selected_title', '')}",
                f"内容类型与全文主旨：{outline.get('genre', 'general')} · {angle}",
                f"导语已写：{outline.get('dek', '')}",
                f"前文已写过的事件（勿复述）：{'、'.join(prior_events) or '无'}",
                "本节事件及证据分组：" + json.dumps(events, ensure_ascii=False),
                f"上一节结尾摘要：{prev_tail or '（文章开头）'}",
                f"下一节标题：{next_heading}",
                f"本节标题：{sec.get('heading', '')}",
                f"本节目标：{sec.get('purpose', '')}",
                f"本节正文最多 {limit} 字（含标点），不必凑字数",
                f"本节可用事实（只能使用这些事实）：\n{sec_facts_text or '（无特定事实）'}",
            ]
        )
        user_prompt = "\n\n".join(user_parts)

        blocks_out: list[dict[str, Any]] = []
        if not sec_fact_ids:
            blocks_out = _fallback_section(sec, fact_map)
        else:
            cache_key = ""
            parsed: SectionDraft | None = None
            if cache is not None:
                cache_key = cache.make_key("draft", cache_identity, prompt_spec.digest, user_prompt)
                cached = cache.get("draft", cache_key)
                if isinstance(cached, dict):
                    parsed = SectionDraft.model_validate(cached)

            if parsed is None:
                try:
                    parsed = await llm.complete_json(
                        system=prompt_spec.text,
                        user=user_prompt,
                        schema=SectionDraft,
                        temperature=0.4,
                    )
                    if not parsed.blocks:
                        raise ProviderCallError("章节生成为空")
                    reasons = _revision_reasons(parsed, sec_fact_ids, required, limit, previous)
                    if reasons:
                        revision = user_prompt + "\n请重写这一节：" + "。".join(reasons)
                        revision += "\n待修改稿：" + parsed.model_dump_json()
                        revised = await llm.complete_json(
                            system=prompt_spec.text, user=revision, schema=SectionDraft, temperature=0.15
                        )
                        if not revised.blocks:
                            raise ProviderCallError("章节改写结果为空")
                        parsed = revised
                    if cache is not None and cache_key:
                        cache.put("draft", cache_key, parsed.model_dump())
                except ProviderCallError as exc:
                    degraded = True
                    warnings.append(f"章节「{sec.get('heading')}」生成失败，已退化为事实清单：{exc.message}")
                    blocks_out = _fallback_section(sec, fact_map)

            if parsed is not None and not blocks_out:
                residual = _revision_reasons(parsed, sec_fact_ids, required, limit, previous)
                if residual:
                    warnings.append(f"章节「{sec.get('heading')}」仍需核对：" + "。".join(residual))
                transition_kept = 0
                for blk in parsed.blocks:
                    clean_ids = list(dict.fromkeys(fid for fid in blk.fact_ids if fid in sec_fact_ids))
                    is_transition = blk.role == "transition" and not clean_ids
                    if not clean_ids and not is_transition:
                        continue
                    if is_transition:
                        if transition_kept >= 1:
                            continue
                        transition_kept += 1
                    text = blk.text.strip()
                    items = [it.strip() for it in blk.items if it.strip()]
                    if blk.kind == "list" and not items and text:
                        items = [line.strip("-• ").strip() for line in text.splitlines() if line.strip()]
                        text = ""
                    if not text and not items:
                        continue
                    blocks_out.append(
                        {
                            "kind": blk.kind,
                            "role": "transition" if is_transition else "body",
                            "text": text,
                            "items": items,
                            "fact_ids": clean_ids,
                        }
                    )
                if not blocks_out:
                    degraded = True
                    blocks_out = _fallback_section(sec, fact_map)

        # 过长时只舍弃完整段落并提示，不能机械截断句子或数字。
        kept = []
        for block in blocks_out:
            paragraph = _block_to_plain_text(block)
            if not paragraph or paragraph in previous:
                continue
            if _length(paragraph) > available:
                degraded = True
                warnings.append(f"「{sec.get('heading')}」有完整段落超出全文上限，未导出该段，请复核")
                continue
            previous.add(paragraph)
            available -= _length(paragraph)
            remaining -= _length(paragraph)
            kept.append(block)
        if not kept and events:
            degraded = True
            warnings.append(f"「{sec.get('heading')}」没有可用正文，已保留可容纳的关键事实供核对")
            for block in _fallback_section(sec, fact_map):
                paragraph = _block_to_plain_text(block)
                if not required.intersection(block["fact_ids"]) or not paragraph or _length(paragraph) > available:
                    continue
                kept.append(block)
                available -= _length(paragraph)
                remaining -= _length(paragraph)
        blocks_out = kept
        paragraphs = [_block_to_plain_text(b) for b in blocks_out]
        prior_events.extend(event["summary"] for event in events)

        prev_tail = paragraphs[-1][-100:] if paragraphs else prev_tail
        used_ids = list(dict.fromkeys([fid for b in blocks_out for fid in b.get("fact_ids", [])] + sec_fact_ids))
        sections_out.append(
            {
                "id": sec.get("id", f"s{idx + 1}"),
                "heading": sec.get("heading", ""),
                "paragraphs": paragraphs,
                "blocks": blocks_out,
                "events": events,
                "fact_ids": used_ids,
                "image_slots": sec.get("image_slots", []),
                "image_frame_indices": [],
            }
        )

    return {
        "angle": angle,
        "genre": outline.get("genre", "general"),
        "omitted": outline.get("omitted", []),
        "title": outline.get("selected_title", "未命名文章"),
        "dek": outline.get("dek", ""),
        "sections": sections_out,
        "degraded": degraded,
        "warnings": warnings,
    }
