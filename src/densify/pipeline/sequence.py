"""将逐条独立融合的时间轴映射到一个项目，保留原片坐标。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from densify.pipeline.runner import RunState


def merge_clips(run: RunState, clips: list[RunState]) -> None:
    """按确认顺序分配全局时间、事件、场景和帧号，不跨片对齐音画。"""
    offset = 0
    events: list[dict[str, Any]] = []
    scenes: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    warnings: list[str] = []
    for attr in ("frames", "transcript", "ocr", "ocr_subtitle", "vision", "subtitles"):
        setattr(run, attr, [])
    for ordinal, (src, clip) in enumerate(zip(run.sources, clips, strict=True), 1):
        duration = int(clip.info["duration_ms"])
        src["offset_ms"] = offset
        frame_ids = {f["index"]: len(run.frames) + i for i, f in enumerate(clip.frames)}
        scene_ids = {s["id"]: f"sc{len(scenes) + i:04d}" for i, s in enumerate(clip.timeline.get("scenes", []), 1)}

        def shift(
            row: dict[str, Any],
            *,
            start: int = offset,
            length: int = duration,
            source: str = src["source_id"],
            indices: dict[int, int] = frame_ids,
        ) -> dict[str, Any]:
            result = {**row, "source_id": source}
            for key in ("pts_ms", "start_ms", "end_ms"):
                if key in row:
                    result["source_" + key] = row[key]
                    result[key] = start + min(length, max(0, int(row[key])))
            if row.get("frame_index") is not None:
                result["source_frame_index"] = row["frame_index"]
                result["frame_index"] = indices[row["frame_index"]]
            return result

        for attr in ("frames", "vision", "ocr", "ocr_subtitle"):
            for row in getattr(clip, attr):
                mapped = shift(row)
                mapped["source_frame_index"] = row["index"]
                mapped["index"] = frame_ids[row["index"]]
                getattr(run, attr).append(mapped)
        for attr in ("transcript", "subtitles"):
            getattr(run, attr).extend(shift(row) for row in getattr(clip, attr))
        for scene in clip.timeline.get("scenes", []):
            mapped = shift(scene)
            mapped["id"] = scene_ids[scene["id"]]
            mapped["key_frame_ids"] = [frame_ids[idx] for idx in scene.get("key_frame_ids", [])]
            scenes.append(mapped)
        for event in clip.timeline.get("events", []):
            mapped = shift(event)
            mapped.update(
                id=f"e{len(events) + 1:04d}",
                scene_id=scene_ids[event["scene_id"]],
                ref=f"c{ordinal:04d}-{event['ref']}",
                clip_order=ordinal,
            )
            events.append(mapped)
        gaps.extend(shift(g) for g in clip.timeline.get("coverage", {}).get("gaps", []))
        warnings.extend(f"原片 {ordinal} · {w}" for w in clip.warnings)
        offset += duration
    run.info = {
        "duration_ms": offset,
        "source_count": len(clips),
        "has_audio": any(c.info["has_audio"] for c in clips),
        "size_bytes": sum(c.info["size_bytes"] for c in clips),
    }
    run.timeline = {
        "version": "timeline-1",
        "duration_ms": offset,
        "events": events,
        "scenes": scenes,
        "coverage": {"gaps": gaps},
        "warnings": warnings,
    }
    run.warnings.extend(w for w in warnings if w not in run.warnings)
