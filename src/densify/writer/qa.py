"""成稿质量审阅（QA）：事实覆盖率、无依据陈述、数字一致性、防抄袭与密度指标。"""

from __future__ import annotations

import re
from typing import Any

from densify.assets.select import article_blocks, caption_problem, caption_supported, event_match
from densify.media.frames import hamming_distance
from densify.pipeline.clarify import extract_character_names

_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?(?![A-Za-z0-9_])")
_MEASURE_RE = re.compile(r"[+-]?\d+(?:\.\d+)?(?:[%％℃°]|[a-zA-Z]+|毫秒|秒|分钟|小时|米|度|瓦)?")
_LIST_PREFIX_RE = re.compile(r"^\d+[\.、]\s*")
_META_WORDS = (
    "视频中",
    "本视频",
    "如上图所示",
    "画面中可以看到",
    "按原片",
    "这组素材",
    "一组出游原片",
    "作者补充",
    "作者注明",
    "音频里",
    "画面中",
    "画面里",
    "这一帧",
    "清单顺序",
)


def _normalize_for_overlap(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _recognizable(note: str, text: str) -> bool:
    """只有缺少可辨识短语时才提示人工核对，不判定语义错误。"""
    note = _normalize_for_overlap(note)
    text = _normalize_for_overlap(text)
    width = min(3, len(note))
    return not note or any(note[i : i + width] in text for i in range(len(note) - width + 1))


def _plagiarism_ratio(article_text: str, style_text: str, window: int = 20) -> float:
    a = _normalize_for_overlap(article_text)
    s = _normalize_for_overlap(style_text)
    if len(a) < window or len(s) < window:
        return 0.0
    ref_grams = {s[i : i + window] for i in range(len(s) - window + 1)}
    matched_positions: set[int] = set()
    for i in range(len(a) - window + 1):
        if a[i : i + window] in ref_grams:
            for pos in range(i, i + window):
                matched_positions.add(pos)
    return len(matched_positions) / len(a)


def evaluate_article(
    *,
    article: dict[str, Any],
    facts: dict[str, Any],
    timeline: dict[str, Any],
    images: list[dict[str, Any]],
    frames: list[dict[str, Any]] | None = None,
    transcript: list[dict[str, Any]] | None = None,
    vision: list[dict[str, Any]] | None = None,
    ocr: list[dict[str, Any]] | None = None,
    style_text: str = "",
    brief: str = "",
    warnings: list[str] | None = None,
    clarifications: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行确定性 QA 校验，产出 ``review.json`` 结构。"""
    active_facts = [item for item in facts.get("facts", []) if item.get("status") == "active"]
    high_facts = [item for item in active_facts if float(item.get("importance", 0.0)) >= 0.6]
    if not high_facts:
        high_facts = active_facts

    sections = list(article.get("sections", []))
    cited_ids: set[str] = set()
    all_blocks: list[dict[str, Any]] = []
    body_texts: list[str] = []

    for sec in sections:
        blocks = list(sec.get("blocks") or [])
        if not blocks and sec.get("paragraphs"):
            blocks = [
                {"kind": "paragraph", "text": p, "items": [], "fact_ids": list(sec.get("fact_ids", []))}
                for p in sec.get("paragraphs", [])
            ]
        for blk in blocks:
            all_blocks.append(blk)
            cited_ids.update(str(fid) for fid in blk.get("fact_ids", []))
            if blk.get("kind") == "list":
                text = "；".join(str(it) for it in blk.get("items", []))
            else:
                text = str(blk.get("text", ""))
            if text.strip():
                body_texts.append(text.strip())

    # 1. 高重要度事实覆盖率
    covered_high = sum(1 for item in high_facts if str(item["id"]) in cited_ids)
    coverage_rate = round(covered_high / len(high_facts), 3) if high_facts else 1.0

    # 2. 无依据段落比例（纯过渡/结尾段不计入无依据，但过渡段占比超过 25% 会告警）
    unsupported: list[dict[str, Any]] = []
    transition_count = 0
    for idx, blk in enumerate(all_blocks, start=1):
        text = str(blk.get("text", "")) or "；".join(str(it) for it in blk.get("items", []))
        if not text.strip():
            continue
        if blk.get("role") in {"transition", "closing"} and not blk.get("fact_ids"):
            transition_count += 1
            continue
        if not blk.get("fact_ids"):
            unsupported.append({"block_id": f"b{idx}", "text": text[:60], "reason": "no_fact"})
    unsupported_ratio = round(len(unsupported) / max(1, len(all_blocks)), 3) if all_blocks else 0.0

    # 3. 数字一致性（只在有事实/时间轴/补充说明证据时核验）
    closing = str(article.get("closing") or "").strip()
    if closing:
        body_texts.append(closing)
    corpus_parts = [str(item.get("claim", "")) for item in active_facts] + [
        str(ev.get("text", "")) for ev in timeline.get("events", [])
    ]
    if brief.strip():
        corpus_parts.append(brief.strip())
    answers = (clarifications or {}).get("answers", [])
    corpus_parts.append(str((clarifications or {}).get("context", "")))
    corpus_parts.extend(str(a.get("note", "")) for a in answers)
    evidence_corpus = " ".join(corpus_parts)
    allowed_numbers = set(_NUMBER_RE.findall(evidence_corpus))
    number_mismatches: list[str] = []
    if allowed_numbers or active_facts:
        for text in body_texts:
            cleaned = _LIST_PREFIX_RE.sub("", text)
            for num in _NUMBER_RE.findall(cleaned):
                if num not in allowed_numbers and num not in number_mismatches:
                    number_mismatches.append(num)

    # 4. 元话语与标题/导语长度
    title = str(article.get("title", ""))
    dek = str(article.get("dek", ""))
    full_text = "\n".join([title, dek, *body_texts])
    meta_hits = [word for word in _META_WORDS if word in full_text]
    plagiarism = round(_plagiarism_ratio(full_text, style_text), 4) if style_text else 0.0

    # 5. 配图重复检查
    dup_images = 0
    seen_phashes: list[str] = []
    for img in images:
        phash = str(img.get("phash") or "")
        if phash and any(hamming_distance(phash, prev) <= 8 for prev in seen_phashes):
            dup_images += 1
        elif phash:
            seen_phashes.append(phash)

    # 6. 密度指标
    chars = sum(len(_normalize_for_overlap(t)) for t in body_texts)
    facts_per_1k = round(len(cited_ids) / max(1, chars) * 1000.0, 2) if chars else 0.0
    source_chars = sum(
        len(_normalize_for_overlap(str(ev.get("text", ""))))
        for ev in timeline.get("events", [])
        if ev.get("kind") in {"speech", "subtitle"}
    )
    compression_ratio = round(source_chars / max(1, chars), 2) if source_chars and chars else 0.0
    chars_per_image = round(chars / max(1, len(images)), 1) if images else float(chars)

    issues: list[dict[str, str]] = []
    severe = False
    fact_map = {f["id"]: f for f in active_facts}
    frame_map = {f["index"]: f for f in frames or []}
    vision_map = {v["index"]: v for v in vision or []}
    if frames and not images:
        issues.append({"code": "NO_MATCHED_IMAGE", "severity": "warning", "message": "未选出可信配图，需人工确认"})
    confirmed_chars = set(extract_character_names(clarifications))
    confirmed_chars.update(str(a["who"]).strip() for a in answers if str(a.get("who") or "").strip())
    raw_global = (clarifications or {}).get("global") if isinstance((clarifications or {}).get("global"), dict) else {}
    global_topic = str((raw_global or {}).get("trip_or_topic") or "").strip()

    names: dict[str, set[str]] = {}
    for answer in answers:
        if answer["who"] and answer["who"] not in confirmed_chars:
            names.setdefault(answer["who"], set()).add(answer["fact_id"])
        fid = answer["fact_id"]
        passage = " ".join(
            [full_text]
            + [str(img.get("caption", "")) for img in images]
        )
        answer_tokens = extract_character_names({"answers": [answer]})
        if (
            fid not in cited_ids
            or (
                answer["who"]
                and answer["who"] not in passage
                and not any(tok in passage for tok in answer_tokens)
            )
            or not _recognizable(answer.get("note", ""), passage)
        ):
            issues.append(
                {
                    "code": "UNUSED_ANSWER",
                    "severity": "warning",
                    "message": f"请核对 {fid} 的补充，正文未引用或未找到对应称呼、细节，可能已改写",
                }
            )
    if not _recognizable(str((clarifications or {}).get("context", "")), full_text):
        issues.append(
            {
                "code": "UNUSED_CONTEXT",
                "severity": "warning",
                "message": "未找到全篇补充的对应短语，请确认是否已改写或遗漏",
            }
        )
    if global_topic and len(global_topic) >= 2:
        # 仅在既未引用地点词也未提及主题词时温和提醒
        keywords = [
            part.strip()
            for part in re.split(r"[·\s,，、]+", global_topic)
            if len(part.strip()) >= 2 and not part.strip()[0].isdigit()
        ]
        if keywords and not any(kw in full_text for kw in keywords):
            issues.append(
                {
                    "code": "UNUSED_GLOBAL_SETTING",
                    "severity": "warning",
                    "message": f"全篇主题词（{'/'.join(keywords[:3])}）未在正文中体现，可按需补强背景",
                }
            )
    for blk in all_blocks:
        content = str(blk.get("text", "")) + " ".join(blk.get("items", []))
        if any(
            who in content and who not in confirmed_chars and not ids.intersection(blk.get("fact_ids", []))
            for who, ids in names.items()
        ):
            issues.append(
                {
                    "code": "NAME_SCOPE",
                    "severity": "warning",
                    "message": "正文有称呼出现在未确认的场景，请核对人物和动作",
                }
            )
            break
    flagged_frames: set[int] = set()
    for image in images:
        idx = int(image.get("frame_index", -1))
        frame = frame_map.get(idx)
        vis = vision_map.get(idx, {})
        si = image.get("section_index", -1)
        bi = image.get("block_index", -1)
        anchored = article_blocks(sections[si]) if 0 <= si < len(sections) else []
        caption = str(image.get("caption") or "")
        problems = []
        if image.get("score") is None or image.get("low_confidence"):
            problems.append("评分缺失或偏低")
        if any(
            who in caption
            and not any(
                a["who"] == who and a["frame_index"] == idx and a["fact_id"] in image.get("fact_ids", [])
                for a in answers
            )
            for who in names
        ):
            problems.append("图中称呼未经本画面确认")
        if caption_problem(caption) or not caption_supported(caption, vis):
            problems.append("图注不完整或缺少画面依据")
        if (
            not frame
            or not 0 <= bi < len(anchored)
            or not any(
                fid in fact_map and event_match(anchored[bi], fact_map[fid], frame, vis)
                for fid in image.get("fact_ids", [])
            )
        ):
            problems.append("缺少同段事件证据")
        if problems:
            flagged_frames.add(idx)
            issues.append(
                {
                    "code": "IMAGE_REVIEW",
                    "severity": "warning",
                    "message": f"配图 {image.get('path', idx)} " + "、".join(problems),
                }
            )

    event_rows = []
    for sec in sections:
        blocks = article_blocks(sec)
        local_ids = {fid for block in blocks for fid in block.get("fact_ids", []) if fid in fact_map}
        for event in sec.get("events", []):
            required = set(event["required_ids"])
            missing = required - local_ids
            for fid in required & local_ids:
                fact = fact_map[fid]
                if fact.get("fact_type") != "number":
                    continue
                evidence_numbers = set(_MEASURE_RE.findall(_normalize_for_overlap(fact["claim"])))
                rendered = " ".join(
                    str(b.get("text", "")) + " ".join(b.get("items", []))
                    for b in blocks
                    if fid in b.get("fact_ids", [])
                )
                if not evidence_numbers.issubset(_MEASURE_RE.findall(_normalize_for_overlap(rendered))):
                    missing.add(fid)
            event_rows.append(
                {
                    "summary": event["summary"],
                    "fact_ids": event["fact_ids"],
                    "missing_ids": sorted(missing),
                    "covered": not missing,
                }
            )
    covered_events = sum(item["covered"] for item in event_rows)
    event_rate = covered_events / len(event_rows) if event_rows else None
    if event_rate is not None:
        if covered_events < len(event_rows):
            issues.append(
                {
                    "code": "EVENT_GAP",
                    "severity": "warning",
                    "message": f"{len(event_rows) - covered_events} 个入选事件缺主事实、已确认细节或关键数字",
                }
            )
    elif high_facts and coverage_rate < 0.90:
        # 旧稿没有事件清单，沿用原高重要度事实门槛。
        severe = coverage_rate < 0.70
        issues.append(
            {
                "code": "LOW_FACT_COVERAGE",
                "severity": "error" if severe else "warning",
                "message": f"高重要度事实覆盖率 {coverage_rate:.0%} < 90%",
            }
        )
    omitted = [
        {**item, "claim": fact_map[item["fact_id"]]["claim"]}
        for item in article.get("omitted", [])
        if item["fact_id"] in fact_map
    ]

    if unsupported_ratio > 0.03:
        issues.append(
            {
                "code": "UNSUPPORTED_BLOCKS",
                "severity": "warning",
                "message": f"无 fact_id 段落占比 {unsupported_ratio:.1%} > 3%",
            }
        )
    if transition_count >= 2 and all_blocks and transition_count / len(all_blocks) > 0.25:
        issues.append(
            {
                "code": "TOO_MANY_TRANSITIONS",
                "severity": "warning",
                "message": f"纯过渡段落占比 {transition_count}/{len(all_blocks)} 偏高，请核对事实密度",
            }
        )

    if len(number_mismatches) >= 3:
        severe = True
        issues.append(
            {
                "code": "NUMBER_MISMATCH",
                "severity": "error",
                "message": f"发现多处未见于事实的数字：{', '.join(number_mismatches[:5])}",
            }
        )
    elif number_mismatches:
        issues.append(
            {
                "code": "NUMBER_MISMATCH",
                "severity": "warning",
                "message": f"数字未在原文直接出现：{', '.join(number_mismatches[:5])}",
            }
        )

    if meta_hits:
        issues.append({"code": "META_DISCOURSE", "severity": "warning", "message": f"含元话语：{', '.join(meta_hits)}"})
    if plagiarism > 0.01:
        issues.append(
            {
                "code": "STYLE_OVERLAP",
                "severity": "warning",
                "message": f"与参考文章 20 字重合率 {plagiarism:.1%} > 1%",
            }
        )
    if len(title) > 64:
        issues.append({"code": "TITLE_TOO_LONG", "severity": "warning", "message": f"标题 {len(title)} 字 > 64 字"})
    if len(dek) > 120:
        issues.append({"code": "DEK_TOO_LONG", "severity": "warning", "message": f"导语 {len(dek)} 字 > 120 字"})
    if dup_images > 0:
        issues.append(
            {
                "code": "DUPLICATE_IMAGES",
                "severity": "warning",
                "message": f"检测到 {dup_images} 张近重复配图",
            }
        )
    if article.get("degraded"):
        issues.append(
            {
                "code": "DEGRADED_GENERATION",
                "severity": "warning",
                "message": "部分章节使用了兜底降级生成",
            }
        )

    if severe:
        status = "failed"
    elif issues or warnings:
        status = "needs_review"
    else:
        status = "approved"

    covered_all = len(cited_ids.intersection(fact_map))
    return {
        "version": "review-1",
        "raw_coverage": {
            "total": len(active_facts),
            "covered": covered_all,
            "rate": covered_all / len(active_facts) if active_facts else 0.0,
        },
        "status": status,
        "coverage": {
            "high_importance_facts": len(high_facts),
            "covered": covered_high,
            "rate": coverage_rate,
        },
        "event_coverage": {
            "total": len(event_rows),
            "covered": covered_events,
            "rate": event_rate,
            "items": event_rows,
        },
        "omitted": omitted,
        "unsupported_sentences": unsupported,
        "number_mismatches": number_mismatches,
        "meta_hits": meta_hits,
        "style_overlap_ratio": plagiarism,
        "images": [
            {
                "path": img.get("path"),
                "frame_index": img.get("frame_index"),
                "score": img.get("score"),
                "reason": img.get("reason"),
                "caption": img.get("caption"),
                "fact_ids": img.get("fact_ids", []),
                "section_index": img.get("section_index"),
                "block_index": img.get("block_index"),
                "low_confidence": img.get("low_confidence", False),
                "needs_review": img.get("frame_index") in flagged_frames,
            }
            for img in images
        ],
        "density": {
            "chars": chars,
            "facts": len(cited_ids),
            "facts_per_1000_chars": facts_per_1k,
            "compression_ratio": compression_ratio,
            "chars_per_image": chars_per_image,
        },
        "issues": issues,
        "frames": len(frames or []),
        "transcript_segments": len(transcript or []),
        "vision_observations": len(vision or []),
        "ocr_blocks": sum(len(item.get("blocks", [])) for item in (ocr or [])),
        "warnings": list(warnings or []),
    }
