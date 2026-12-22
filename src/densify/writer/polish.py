"""全文统稿润色（polish）：统一人物称呼、打磨开篇结尾与段间过渡、清理白描机器腔。"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from densify.core.errors import ProviderCallError
from densify.pipeline.cache import StageCache
from densify.pipeline.clarify import extract_character_names
from densify.prompts.registry import get_prompt
from densify.providers.base import LlmProvider
from densify.writer.draft import _block_to_plain_text, _length

_MACHINE_PHRASE_RE = re.compile(
    r"按原片|这组素材|一组出游原片|原片顺序|清单顺序|音频里|画面(?:中|里|左侧|右侧)|这一帧|"
    r"镜头(?:转向|切到|一转|里)|仰拍|俯拍|倾斜构图|上下颠倒|倒置|入镜|"
    r"作者补充|作者注明|"
    r"一名(?:穿|戴|扎|老年|灰发|黑衣)|"
    r"(?:红白|蓝白|粉紫|深色|浅蓝|浅色|黑白|红色|粉色|白色|黑色|黄色|紫色)(?:拼色)?(?:上衣|外套|马甲|背心|T恤|短袖|长袖|衬衫|裤子)|"
    r"穿.{1,12}(?:上衣|外套|马甲|背心|T恤|短袖|长袖|衬衫|裤子)"
)


class PolishedBlock(BaseModel):
    """润色后的正文块。"""

    kind: Literal["paragraph", "quote", "list"] = "paragraph"
    role: Literal["body", "transition"] = "body"
    text: str = ""
    items: list[str] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)


class PolishedSection(BaseModel):
    """润色后的章节。"""

    id: str = ""
    heading: str
    blocks: list[PolishedBlock] = Field(default_factory=list)


class PolishedArticle(BaseModel):
    """全文润色输出 schema。"""

    title: str
    dek: str = ""
    sections: list[PolishedSection] = Field(default_factory=list)
    closing: str = ""


def _collect_machine_hits(polished: PolishedArticle) -> list[str]:
    texts = [polished.title, polished.dek, polished.closing]
    for sec in polished.sections:
        texts.append(sec.heading)
        for blk in sec.blocks:
            texts.append(_block_to_plain_text(blk.model_dump()))
    hits: list[str] = []
    for text in texts:
        for match in _MACHINE_PHRASE_RE.findall(text):
            if match not in hits:
                hits.append(match)
    return hits


def _polish_revision_reasons(
    polished: PolishedArticle,
    orig_sections: list[dict[str, Any]],
    *,
    target_chars: int,
) -> list[str]:
    reasons: list[str] = []
    if len(polished.sections) != len(orig_sections):
        reasons.append(f"必须保留原提纲的全部 {len(orig_sections)} 个章节 id 并一一对应")

    orig_by_id = {str(sec.get("id") or f"s{i + 1}"): sec for i, sec in enumerate(orig_sections)}
    for i, sec in enumerate(polished.sections):
        key = sec.id.strip() or f"s{i + 1}"
        orig = orig_by_id.get(key) or (orig_sections[i] if i < len(orig_sections) else None)
        if orig is None:
            continue
        allowed = {str(fid) for fid in orig.get("fact_ids", [])}
        required = {str(fid) for ev in (orig.get("events") or []) for fid in ev.get("required_ids", [])}
        cited = {str(fid) for blk in sec.blocks for fid in blk.fact_ids}
        if not cited.issubset(allowed):
            bad = sorted(cited - allowed)
            reasons.append(f"章节 {key} 引用了不属于本节的 fact_ids：{','.join(bad[:5])}")
        missing = sorted(required - cited)
        if missing:
            reasons.append(f"章节 {key} 缺少关键事实引用：{','.join(missing[:5])}")
        if any(blk.role != "transition" and not blk.fact_ids for blk in sec.blocks):
            reasons.append(f"章节 {key} 有正文块未标 fact_ids，纯过渡段需标 role='transition'")

    hits = _collect_machine_hits(polished)
    if hits:
        reasons.append("彻底删除以下机器白描/过程词汇与衣着点名：" + "、".join(hits[:8]))

    total_chars = _length(polished.dek) + _length(polished.closing)
    for sec in polished.sections:
        for blk in sec.blocks:
            total_chars += _length(_block_to_plain_text(blk.model_dump()))
    if total_chars > target_chars:
        reasons.append(f"总字数（{total_chars}）超过上限 {target_chars} 字，请精简冗句并保留核心事实")
    return reasons


def _sanitize_polished_sections(
    polished: PolishedArticle,
    orig_sections: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """将润色章节按 id/位置对齐回原章节元数据，保留 events/image_slots。"""
    if not polished.sections:
        return orig_sections, False

    orig_by_id = {str(sec.get("id") or f"s{i + 1}"): sec for i, sec in enumerate(orig_sections)}
    matched: list[tuple[PolishedSection, dict[str, Any]]] = []
    used_orig_ids: set[str] = set()

    for idx, p_sec in enumerate(polished.sections):
        sec_id = p_sec.id.strip() or f"s{idx + 1}"
        orig = orig_by_id.get(sec_id)
        if orig is None and idx < len(orig_sections):
            fallback_id = str(orig_sections[idx].get("id") or f"s{idx + 1}")
            if fallback_id not in used_orig_ids:
                orig = orig_sections[idx]
                sec_id = fallback_id
        if orig is None:
            continue
        used_orig_ids.add(sec_id)
        matched.append((p_sec, orig))

    if len(matched) != len(orig_sections):
        return orig_sections, False

    sections_out: list[dict[str, Any]] = []
    for idx, (p_sec, orig) in enumerate(matched):
        allowed = [str(fid) for fid in orig.get("fact_ids", [])]
        allowed_set = set(allowed)
        blocks_out: list[dict[str, Any]] = []
        transition_kept = 0
        for blk in p_sec.blocks:
            clean_ids = list(dict.fromkeys(str(fid) for fid in blk.fact_ids if str(fid) in allowed_set))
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
            return orig_sections, False

        paragraphs = [_block_to_plain_text(b) for b in blocks_out]
        used_ids = list(dict.fromkeys([fid for b in blocks_out for fid in b.get("fact_ids", [])] + allowed))
        sections_out.append(
            {
                "id": orig.get("id", f"s{idx + 1}"),
                "heading": p_sec.heading.strip() or str(orig.get("heading") or ""),
                "paragraphs": paragraphs,
                "blocks": blocks_out,
                "events": orig.get("events", []),
                "fact_ids": used_ids,
                "image_slots": orig.get("image_slots", []),
                "image_frame_indices": list(orig.get("image_frame_indices", [])),
            }
        )
    return sections_out, True


async def polish_article(
    article: dict[str, Any],
    facts: dict[str, Any],
    style_profile: dict[str, Any],
    *,
    llm: LlmProvider,
    brief: str = "",
    clarifications: dict[str, Any] | None = None,
    target_chars: int = 2000,
    cache: StageCache | None = None,
    cache_identity: str = "",
) -> dict[str, Any]:
    """通读初稿并整篇润色，出错或结构不可用时降级保留初稿。"""
    orig_sections = list(article.get("sections") or [])
    if not orig_sections:
        return dict(article)

    prompt_spec = get_prompt("polish")
    fact_map = {str(item["id"]): item for item in facts.get("facts", []) if item.get("status") == "active"}
    referenced_ids: list[str] = []
    for sec in orig_sections:
        for fid in sec.get("fact_ids", []):
            if str(fid) in fact_map and str(fid) not in referenced_ids:
                referenced_ids.append(str(fid))

    fact_lookup = [
        {
            "id": fid,
            "claim": fact_map[fid]["claim"],
            "fact_type": fact_map[fid].get("fact_type", "fact"),
        }
        for fid in referenced_ids
    ]
    draft_payload = {
        "title": article.get("title", ""),
        "dek": article.get("dek", ""),
        "angle": article.get("angle", ""),
        "genre": article.get("genre", "general"),
        "sections": [
            {
                "id": sec.get("id", f"s{i + 1}"),
                "heading": sec.get("heading", ""),
                "blocks": [
                    {
                        "kind": blk.get("kind", "paragraph"),
                        "role": blk.get("role", "body"),
                        "text": blk.get("text", ""),
                        "items": blk.get("items", []),
                        "fact_ids": blk.get("fact_ids", []),
                    }
                    for blk in (sec.get("blocks") or [])
                ],
                "required_ids": sorted(
                    {str(fid) for ev in (sec.get("events") or []) for fid in ev.get("required_ids", [])}
                ),
            }
            for i, sec in enumerate(orig_sections)
        ],
    }

    excerpts = style_profile.get("excerpts") or []
    style_header = json.dumps(
        {
            "name": style_profile.get("name"),
            "structure": style_profile.get("structure"),
            "syntax": style_profile.get("syntax"),
            "tone": style_profile.get("tone"),
            "forbidden_words": (style_profile.get("lexicon") or {}).get("forbidden") or [],
        },
        ensure_ascii=False,
    )
    known_chars = extract_character_names(clarifications)
    parts = [
        f"目标文风画像：{style_header}",
        f"全篇总字数上限（开篇+正文+结尾）：{target_chars} 字",
    ]
    if excerpts:
        parts.append("参考风格片段（仅借鉴语气与节奏）：\n" + "\n---\n".join(excerpts[:3]))
    if brief.strip():
        parts.append(f"作者设定与写作要求（请全篇统一沿用）：\n{brief.strip()}")
    if known_chars:
        parts.append(f"已确认的人物称呼：{'、'.join(known_chars)}")
    parts.append("相关事实编号速查（保留数字与核心依据）：\n" + json.dumps(fact_lookup, ensure_ascii=False))
    parts.append("待润色初稿（保持 section id 与对应事实关系）：\n" + json.dumps(draft_payload, ensure_ascii=False))
    user_prompt = "\n\n".join(parts)

    cache_key = ""
    parsed: PolishedArticle | None = None
    if cache is not None:
        cache_key = cache.make_key("polish", cache_identity, prompt_spec.digest, str(target_chars), user_prompt)
        cached = cache.get("polish", cache_key)
        if isinstance(cached, dict):
            parsed = PolishedArticle.model_validate(cached)

    warnings = list(article.get("warnings") or [])
    degraded = bool(article.get("degraded"))

    if parsed is None:
        try:
            parsed = await llm.complete_json(
                system=prompt_spec.text,
                user=user_prompt,
                schema=PolishedArticle,
                temperature=0.45,
            )
            reasons = _polish_revision_reasons(parsed, orig_sections, target_chars=target_chars)
            if reasons:
                revision_prompt = (
                    user_prompt
                    + "\n\n请按以下审校意见做一次精修并重新输出完整 JSON："
                    + "；".join(reasons)
                    + "\n当前待修润色稿："
                    + parsed.model_dump_json()
                )
                revised = await llm.complete_json(
                    system=prompt_spec.text,
                    user=revision_prompt,
                    schema=PolishedArticle,
                    temperature=0.15,
                )
                if revised.sections:
                    parsed = revised
            if cache is not None and cache_key:
                cache.put("polish", cache_key, parsed.model_dump())
        except ProviderCallError as exc:
            warnings.append(f"全文润色失败，已保留分章初稿：{exc.message}")
            return {**article, "degraded": True, "warnings": warnings, "polished": False}

    sections_out, ok = _sanitize_polished_sections(parsed, orig_sections)
    if not ok:
        warnings.append("全文润色结果缺少章节或关键内容，已保留分章初稿")
        return {**article, "degraded": True, "warnings": warnings, "polished": False}

    title = parsed.title.strip() or str(article.get("title") or "未命名文章")
    if len(title) > 64:
        title = title[:64]
        warnings.append("润色标题超过 64 字已截断")
    dek = parsed.dek.strip()
    if len(dek) > 120:
        dek = dek[:120]
        warnings.append("润色开篇超过 120 字已截断")
    closing = parsed.closing.strip()
    if len(closing) > 180:
        closing = closing[:180]

    residual_hits = _collect_machine_hits(parsed)
    if residual_hits:
        warnings.append("润色稿仍含待核对的过程词汇：" + "、".join(residual_hits[:5]))

    return {
        "angle": article.get("angle", ""),
        "genre": article.get("genre", "general"),
        "omitted": article.get("omitted", []),
        "title": title,
        "dek": dek,
        "sections": sections_out,
        "closing": closing,
        "degraded": degraded,
        "warnings": warnings,
        "polished": True,
    }
