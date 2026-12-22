"""媒体探测：ffprobe 读取时长/分辨率/音轨/旋转/文本字幕轨。"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from densify.core.errors import MediaError
from densify.media.binaries import find_binary

TEXT_SUBTITLE_CODECS = frozenset({"subrip", "srt", "ass", "ssa", "webvtt", "mov_text"})


@dataclass(frozen=True, slots=True)
class VideoInfo:
    """媒体基础信息。"""

    path: Path
    duration_ms: int
    width: int
    height: int
    fps: float
    has_audio: bool
    size_bytes: int
    rotation: int = 0
    subtitle_streams: tuple[int, ...] = ()
    captured_ms: int | None = None
    capture_tag: str = ""
    capture_raw: str = ""
    assumed_zone: bool = False


def capture_time(payload: dict[str, Any], video: dict[str, Any]) -> tuple[int | None, str, str, bool]:
    """先用设备拍摄日期，再用封装创建日期，缺时区时按本机时区解释并标记。"""
    groups = [payload.get("format") or {}, video]
    for tag in ("com.apple.quicktime.creationdate", "date_time_original", "creation_time", "date"):
        for group in groups:
            tags = {k.lower(): v for k, v in (group.get("tags") or {}).items()}
            raw = str(tags.get(tag) or "").strip()
            if len(raw) < 16:
                continue
            try:
                stamp = datetime.fromisoformat(raw)
                if stamp.year <= 1970:
                    continue
                return round(stamp.timestamp() * 1000), tag, raw, stamp.tzinfo is None
            except (ValueError, OverflowError, OSError):
                continue
    return None, "", "", False


def _parse_rotation(video: dict[str, Any]) -> int:
    tags = video.get("tags") or {}
    if isinstance(tags, dict) and tags.get("rotate") is not None:
        try:
            return int(float(str(tags["rotate"])))
        except ValueError:
            pass
    side_data = video.get("side_data_list") or []
    if isinstance(side_data, list):
        for item in side_data:
            if isinstance(item, dict) and item.get("rotation") is not None:
                try:
                    return int(float(str(item["rotation"])))
                except ValueError:
                    continue
    return 0


def probe_video(path: Path) -> VideoInfo:
    """调用 ffprobe 读取视频元信息并校验基础可用性。"""
    if not path.exists() or not path.is_file():
        raise MediaError(
            f"源视频不存在或不可读：{path}",
            code="SOURCE_UNAVAILABLE",
            hint="请检查路径或重新挂载磁盘",
        )
    size_bytes = path.stat().st_size
    if size_bytes <= 0:
        raise MediaError(
            f"源视频文件为空：{path}",
            code="SOURCE_UNAVAILABLE",
        )

    ffprobe = find_binary("ffprobe")
    if not ffprobe:
        raise MediaError(
            "ffprobe 未安装",
            code="FFPROBE_MISSING",
            hint="请安装 ffmpeg/ffprobe 或将其放到 vendor/ffmpeg/",
        )

    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        payload = json.loads(result.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as exc:
        raise MediaError(
            f"媒体探测失败：{path.name}",
            code="UNSUPPORTED_MEDIA",
            hint=str(exc)[:300],
        ) from exc

    streams = payload.get("streams", [])
    video: dict[str, Any] | None = next((item for item in streams if item.get("codec_type") == "video"), None)
    if video is None:
        raise MediaError(f"文件不包含视频流：{path.name}", code="UNSUPPORTED_MEDIA")

    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    rate = str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "25/1")
    try:
        num, den = rate.split("/")
        fps = float(num) / float(den) if float(den) else 25.0
    except (ValueError, ZeroDivisionError):
        fps = 25.0

    duration_raw = payload.get("format", {}).get("duration") or video.get("duration") or 0.0
    try:
        duration_ms = round(float(duration_raw) * 1000)
    except (TypeError, ValueError):
        duration_ms = 0
    if duration_ms <= 0:
        raise MediaError(f"视频时长无效（{duration_ms}ms）：{path.name}", code="UNSUPPORTED_MEDIA")

    subtitle_indices: list[int] = []
    sub_ord = 0
    for stream in streams:
        if stream.get("codec_type") != "subtitle":
            continue
        codec = str(stream.get("codec_name") or "").lower()
        if codec in TEXT_SUBTITLE_CODECS:
            subtitle_indices.append(sub_ord)
        sub_ord += 1

    captured_ms, tag, raw, assumed = capture_time(payload, video)
    return VideoInfo(
        path=path,
        duration_ms=duration_ms,
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        fps=fps,
        has_audio=audio is not None,
        size_bytes=size_bytes,
        rotation=_parse_rotation(video),
        subtitle_streams=tuple(subtitle_indices),
        captured_ms=captured_ms,
        capture_tag=tag,
        capture_raw=raw,
        assumed_zone=assumed,
    )
