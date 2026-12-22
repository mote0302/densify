"""统一时间轴融合：字幕/ASR 去重、OCR 合并、场景切分与空洞检测。"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_PURE_SYMBOL_RE = re.compile(r"^[\W_]+$", re.UNICODE)


def normalize_text(text: str) -> str:
    """全半角归一化并移除空白与标点，用于文本相似度比对。"""
    norm = unicodedata.normalize("NFKC", text).lower().strip()
    return _PUNCT_RE.sub("", norm)


def char_bigram_jaccard(first: str, second: str) -> float:
    """计算两段文本字符 bigram Jaccard 相似度（``[0, 1]``）。"""
    a = normalize_text(first)
    b = normalize_text(second)
    if not a or not b:
        return 0.0
    if len(a) < 2 or len(b) < 2:
        return 1.0 if a == b else 0.0
    bigrams_a = {a[i : i + 2] for i in range(len(a) - 1)}
    bigrams_b = {b[i : i + 2] for i in range(len(b) - 1)}
    union = bigrams_a | bigrams_b
    return len(bigrams_a & bigrams_b) / len(union) if union else 0.0


def _overlap_ratio(a_start: int, a_end: int, b_start: int, b_end: int) -> float:
    inter = max(0, min(a_end, b_end) - max(a_start, b_start))
    if inter <= 0:
        return 0.0
    denom = max(1, min(max(1, a_end - a_start), max(1, b_end - b_start)))
    return inter / denom


def _filter_ocr_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for block in blocks:
        text = str(block.get("text", "")).strip()
        if len(text) < 2 or _PURE_SYMBOL_RE.match(text):
            continue
        conf = block.get("confidence")
        if conf is not None and float(conf) < 0.6:
            continue
        kept.append(block)
    return kept


def merge_subtitle_ocr(
    ocr_subtitle: list[dict[str, Any]],
    *,
    duration_ms: int,
) -> list[dict[str, Any]]:
    """把逐帧字幕带 OCR 连续相同文本合并为区间事件。"""
    ordered = sorted(ocr_subtitle, key=lambda item: int(item.get("pts_ms", 0)))
    merged: list[dict[str, Any]] = []
    for idx, item in enumerate(ordered):
        pts = int(item.get("pts_ms", 0))
        next_pts = int(ordered[idx + 1].get("pts_ms", pts + 2000)) if idx + 1 < len(ordered) else pts + 2000
        end_pts = min(duration_ms, max(pts + 500, next_pts))
        blocks = _filter_ocr_blocks(list(item.get("blocks", [])))
        if not blocks:
            continue
        text = " ".join(str(block["text"]).strip() for block in blocks)
        if merged and char_bigram_jaccard(merged[-1]["text"], text) >= 0.85 and pts <= merged[-1]["end_ms"] + 3000:
            merged[-1]["end_ms"] = max(merged[-1]["end_ms"], end_pts)
            if len(text) > len(merged[-1]["text"]):
                merged[-1]["text"] = text
        else:
            merged.append(
                {
                    "start_ms": pts,
                    "end_ms": end_pts,
                    "text": text,
                    "ref": f"osub-{item.get('index', idx)}",
                    "frame_index": int(item.get("index", idx)),
                }
            )
    return merged


def merge_screen_ocr(
    ocr_screen: list[dict[str, Any]],
    *,
    duration_ms: int,
) -> list[dict[str, Any]]:
    """合并重复画面文字并记录首次出现区间。"""
    ordered = sorted(ocr_screen, key=lambda item: int(item.get("pts_ms", 0)))
    events: list[dict[str, Any]] = []
    seen: list[tuple[str, int]] = []
    for idx, item in enumerate(ordered):
        pts = int(item.get("pts_ms", 0))
        next_pts = int(ordered[idx + 1].get("pts_ms", pts + 2000)) if idx + 1 < len(ordered) else pts + 2000
        end_pts = min(duration_ms, max(pts + 500, next_pts))
        blocks = _filter_ocr_blocks(list(item.get("blocks", [])))
        unique_texts: list[str] = []
        for block in blocks[:6]:
            text = str(block["text"]).strip()
            norm = normalize_text(text)
            if not norm:
                continue
            # 15 秒窗口内相同文字视为同一屏文字重复，跳过或延展。
            recent = next(
                (
                    ev_idx
                    for old_norm, ev_idx in seen
                    if old_norm == norm and pts - events[ev_idx]["end_ms"] <= 15000
                ),
                -1,
            )
            if recent >= 0:
                events[recent]["end_ms"] = max(events[recent]["end_ms"], end_pts)
                continue
            unique_texts.append(text)
        if not unique_texts:
            continue
        joined = " / ".join(unique_texts)
        events.append(
            {
                "start_ms": pts,
                "end_ms": end_pts,
                "text": joined,
                "ref": f"o-{item.get('index', idx):04d}",
                "frame_index": int(item.get("index", idx)),
            }
        )
        ev_index = len(events) - 1
        for text in unique_texts:
            seen.append((normalize_text(text), ev_index))
    return events


def _combine_subtitles(
    subtitles: list[dict[str, Any]],
    ocr_subs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    combined: list[dict[str, Any]] = []
    for idx, sub in enumerate(subtitles):
        text = str(sub.get("text", "")).strip()
        if not text:
            continue
        combined.append(
            {
                "start_ms": int(sub.get("start_ms", 0)),
                "end_ms": int(sub.get("end_ms", 0)),
                "text": text,
                "sources": ["subtitle"],
                "ref": f"sub-{idx:04d}",
            }
        )
    for item in ocr_subs:
        s_ms, e_ms, text = int(item["start_ms"]), int(item["end_ms"]), str(item["text"])
        matched = False
        for existing in combined:
            if _overlap_ratio(s_ms, e_ms, existing["start_ms"], existing["end_ms"]) > 0.60 and (
                char_bigram_jaccard(existing["text"], text) > 0.75
            ):
                existing["start_ms"] = min(existing["start_ms"], s_ms)
                existing["end_ms"] = max(existing["end_ms"], e_ms)
                if "ocr_subtitle" not in existing["sources"]:
                    existing["sources"].append("ocr_subtitle")
                matched = True
                break
        if not matched:
            combined.append(
                {
                    "start_ms": s_ms,
                    "end_ms": e_ms,
                    "text": text,
                    "sources": ["ocr_subtitle"],
                    "ref": item["ref"],
                    "frame_index": item.get("frame_index"),
                }
            )
    return combined


def _segment_scenes(
    *,
    duration_ms: int,
    frames: list[dict[str, Any]],
    events: list[dict[str, Any]],
    min_scene_ms: int = 8_000,
    max_scene_ms: int = 90_000,
) -> list[dict[str, Any]]:
    if duration_ms <= min_scene_ms:
        key_frames = _pick_scene_keyframes(frames, 0, duration_ms)
        return [{"id": "sc0001", "start_ms": 0, "end_ms": duration_ms, "key_frame_ids": key_frames}]

    # 收集潜在切点：语音间隙中点与大帧间隔处。
    speech_events = sorted(
        (ev for ev in events if ev["kind"] in {"speech", "subtitle"}),
        key=lambda ev: ev["start_ms"],
    )
    boundaries: list[int] = [0]
    for idx in range(1, len(speech_events)):
        prev_end = int(speech_events[idx - 1]["end_ms"])
        curr_start = int(speech_events[idx]["start_ms"])
        if curr_start - prev_end >= 1200:
            boundaries.append((prev_end + curr_start) // 2)
    boundaries.append(duration_ms)

    # 合并过短场景、拆分过长场景（8s–90s）。
    scenes_bounds: list[tuple[int, int]] = []
    cur_start = 0
    for point in sorted(set(boundaries))[1:]:
        span = point - cur_start
        if point < duration_ms and span < min_scene_ms:
            continue
        while point - cur_start > max_scene_ms:
            split_at = cur_start + 45_000
            scenes_bounds.append((cur_start, split_at))
            cur_start = split_at
        if scenes_bounds and point - cur_start < min_scene_ms and (point - scenes_bounds[-1][0]) <= max_scene_ms:
            prev_s, _ = scenes_bounds[-1]
            scenes_bounds[-1] = (prev_s, point)
        else:
            scenes_bounds.append((cur_start, point))
        cur_start = point

    if not scenes_bounds:
        scenes_bounds = [(0, duration_ms)]

    scenes: list[dict[str, Any]] = []
    for idx, (start_ms, end_ms) in enumerate(scenes_bounds, start=1):
        scenes.append(
            {
                "id": f"sc{idx:04d}",
                "start_ms": start_ms,
                "end_ms": end_ms,
                "key_frame_ids": _pick_scene_keyframes(frames, start_ms, end_ms),
            }
        )
    return scenes


def _pick_scene_keyframes(frames: list[dict[str, Any]], start_ms: int, end_ms: int) -> list[int]:
    in_range = [
        frame for frame in frames if start_ms <= int(frame.get("pts_ms", 0)) <= end_ms
    ]
    if not in_range and frames:
        mid = (start_ms + end_ms) // 2
        nearest = min(frames, key=lambda frame: abs(int(frame.get("pts_ms", 0)) - mid))
        return [int(nearest["index"])]
    ranked = sorted(
        in_range,
        key=lambda frame: (float(frame.get("sharpness", 0.0)), -int(frame.get("index", 0))),
        reverse=True,
    )
    return [int(frame["index"]) for frame in ranked[:3]]


def build_timeline(
    *,
    duration_ms: int,
    frames: list[dict[str, Any]],
    transcript: list[dict[str, Any]],
    subtitles: list[dict[str, Any]] | None = None,
    ocr_screen: list[dict[str, Any]] | None = None,
    ocr_subtitle: list[dict[str, Any]] | None = None,
    vision: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """把多模态识别产物归并到统一毫秒时间轴并切分场景。"""
    max_frame_pts = max((int(item.get("pts_ms", 0)) for item in frames), default=0)
    max_asr_end = max((int(item.get("end_ms", 0)) for item in transcript), default=0)
    dur = max(1, duration_ms, max_frame_pts + 1000, max_asr_end)

    raw_events: list[dict[str, Any]] = []
    warnings: list[str] = []

    # 1. 字幕与 ASR 去重融合
    merged_ocr_sub = merge_subtitle_ocr(ocr_subtitle or [], duration_ms=dur)
    combined_subs = _combine_subtitles(subtitles or [], merged_ocr_sub)
    asr_consumed: set[int] = set()

    for sub in combined_subs:
        s_ms = max(0, min(dur, int(sub["start_ms"])))
        e_ms = max(s_ms, min(dur, int(sub["end_ms"])))
        conflict = False
        sources = list(sub["sources"])
        for a_idx, seg in enumerate(transcript):
            a_start = int(seg.get("start_ms", 0))
            a_end = max(a_start, int(seg.get("end_ms", a_start)))
            if _overlap_ratio(s_ms, e_ms, a_start, a_end) <= 0.60:
                continue
            sim = char_bigram_jaccard(sub["text"], str(seg.get("text", "")))
            if sim > 0.75:
                s_ms = min(s_ms, max(0, a_start))
                e_ms = max(e_ms, min(dur, a_end))
                if "asr" not in sources:
                    sources.append("asr")
                asr_consumed.add(a_idx)
            elif sim >= 0.40:
                conflict = True
        raw_events.append(
            {
                "start_ms": s_ms,
                "end_ms": e_ms,
                "kind": "subtitle",
                "text": sub["text"],
                "sources": sources,
                "ref": sub["ref"],
                "importance": 0.72,
                "conflict": conflict,
                **({"frame_index": sub["frame_index"]} if "frame_index" in sub else {}),
            }
        )

    for a_idx, seg in enumerate(transcript):
        if a_idx in asr_consumed:
            continue
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        s_ms = int(seg.get("start_ms", 0))
        e_ms = max(s_ms, int(seg.get("end_ms", s_ms)))
        if s_ms > dur or e_ms < 0:
            warnings.append(f"丢弃越界语音段：{s_ms}-{e_ms}ms")
            continue
        raw_events.append(
            {
                "start_ms": max(0, s_ms),
                "end_ms": min(dur, e_ms),
                "kind": "speech",
                "text": text,
                "sources": ["asr"],
                "ref": f"a-{a_idx:04d}",
                "importance": 0.70,
                "conflict": False,
            }
        )

    # 2. 画面文字 OCR
    for item in merge_screen_ocr(ocr_screen or [], duration_ms=dur):
        raw_events.append(
            {
                "start_ms": max(0, int(item["start_ms"])),
                "end_ms": min(dur, int(item["end_ms"])),
                "kind": "on_screen_text",
                "text": item["text"],
                "sources": ["ocr"],
                "ref": item["ref"],
                "frame_index": item["frame_index"],
                "importance": 0.60,
                "conflict": False,
            }
        )

    # 3. VLM 画面观察
    ordered_vision = sorted(vision or [], key=lambda item: int(item.get("pts_ms", 0)))
    for idx, item in enumerate(ordered_vision):
        desc = str(item.get("description", "")).strip()
        if not desc:
            continue
        pts = max(0, min(dur, int(item.get("pts_ms", 0))))
        next_pts = (
            int(ordered_vision[idx + 1].get("pts_ms", pts + 3000))
            if idx + 1 < len(ordered_vision)
            else pts + 3000
        )
        end_ms = min(dur, max(pts + 500, next_pts))
        raw_events.append(
            {
                "start_ms": pts,
                "end_ms": end_ms,
                "kind": "visual",
                "text": desc,
                "sources": ["vlm"],
                "ref": f"v-{int(item.get('index', idx)):04d}",
                "frame_index": int(item.get("index", idx)),
                "importance": float(item.get("importance", 0.5)),
                "conflict": False,
            }
        )

    raw_events.sort(key=lambda ev: (int(ev["start_ms"]), int(ev["end_ms"]), str(ev["kind"])))
    scenes = _segment_scenes(duration_ms=dur, frames=frames, events=raw_events)

    events: list[dict[str, Any]] = []
    for idx, ev in enumerate(raw_events, start=1):
        mid = (int(ev["start_ms"]) + int(ev["end_ms"])) // 2
        scene = next(
            (sc for sc in scenes if sc["start_ms"] <= mid <= sc["end_ms"]),
            scenes[-1],
        )
        events.append({"id": f"e{idx:04d}", "scene_id": scene["id"], **ev})

    # 4. 检测 > 60s 空洞
    gaps: list[dict[str, Any]] = []
    cursor = 0
    for ev in events:
        s_ms = int(ev["start_ms"])
        e_ms = int(ev["end_ms"])
        if s_ms - cursor > 60_000:
            gaps.append({"start_ms": cursor, "end_ms": s_ms, "reason": "no_events"})
        cursor = max(cursor, e_ms)
    if dur - cursor > 60_000:
        gaps.append({"start_ms": cursor, "end_ms": dur, "reason": "no_events"})

    return {
        "version": "timeline-1",
        "duration_ms": dur,
        "scenes": scenes,
        "events": events,
        "coverage": {"gaps": gaps},
        "warnings": warnings,
    }


def format_events_block(events: list[dict[str, Any]]) -> str:
    """把事件列表格式化成带 ID 与时间区间的审计文本。"""
    lines: list[str] = []
    for ev in events:
        s_sec = int(ev["start_ms"]) / 1000.0
        e_sec = int(ev["end_ms"]) / 1000.0
        frame_note = f" F{ev['frame_index']}" if "frame_index" in ev else ""
        lines.append(
            f"[{ev['id']} | {ev['ref']}{frame_note} | {s_sec:.1f}-{e_sec:.1f}s | {ev['kind']}] {ev['text']}"
        )
    return "\n".join(lines)


def chunk_timeline_for_distill(
    timeline: dict[str, Any],
    *,
    max_chars: int = 6000,
) -> list[dict[str, Any]]:
    """按场景与字符预算将时间轴切分为多个事实抽取块，避免长视频截断。"""
    events = list(timeline.get("events", []))
    if not events:
        return []

    scenes = list(timeline.get("scenes", []))
    by_scene: dict[str, list[dict[str, Any]]] = {}
    for ev in events:
        by_scene.setdefault(str(ev.get("scene_id", "sc0001")), []).append(ev)

    scene_order = [str(sc["id"]) for sc in scenes if str(sc["id"]) in by_scene]
    for sc_id in by_scene:
        if sc_id not in scene_order:
            scene_order.append(sc_id)

    # 先拆分超大单场景（按 60s 或 max_chars）。
    windows: list[tuple[str, list[dict[str, Any]]]] = []
    for sc_id in scene_order:
        sc_events = sorted(by_scene[sc_id], key=lambda item: int(item["start_ms"]))
        bucket: list[dict[str, Any]] = []
        bucket_start = int(sc_events[0]["start_ms"])
        for ev in sc_events:
            candidate = [*bucket, ev]
            span_ok = (int(ev["end_ms"]) - bucket_start) <= 60_000
            size_ok = len(format_events_block(candidate)) <= max_chars
            if bucket and (not span_ok or not size_ok):
                windows.append((sc_id, bucket))
                bucket = [ev]
                bucket_start = int(ev["start_ms"])
            else:
                bucket = candidate
        if bucket:
            windows.append((sc_id, bucket))

    # 再把小窗口按 max_chars 合并为分块。
    chunks: list[dict[str, Any]] = []
    cur_events: list[dict[str, Any]] = []
    cur_scenes: list[str] = []
    for sc_id, win_events in windows:
        candidate = [*cur_events, *win_events]
        if cur_events and len(format_events_block(candidate)) > max_chars:
            chunks.append(_make_chunk(len(chunks), cur_scenes, cur_events))
            cur_events = list(win_events)
            cur_scenes = [sc_id]
        else:
            cur_events = candidate
            if sc_id not in cur_scenes:
                cur_scenes.append(sc_id)
    if cur_events:
        chunks.append(_make_chunk(len(chunks), cur_scenes, cur_events))
    return chunks


def _make_chunk(index: int, scene_ids: list[str], events: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "chunk_index": index,
        "start_ms": min(int(ev["start_ms"]) for ev in events),
        "end_ms": max(int(ev["end_ms"]) for ev in events),
        "scene_ids": scene_ids,
        "events": events,
        "text": format_events_block(events),
    }
