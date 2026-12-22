"""目录原片清单，绝对路径、内容指纹和时间来源均保留在本机。"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from densify.core.errors import DensifyError, MediaError
from densify.media.binaries import find_binary
from densify.media.probe import VideoInfo, probe_video

VIDEO_EXTS = frozenset({".mov", ".mp4", ".m4v", ".webm", ".avi", ".mkv", ".mts", ".m2ts"})


@dataclass
class Source:
    """目录扫描中的一条素材。元数据不确定时保留原值和人工确认状态。"""

    path: str
    source_id: str = ""
    duration_ms: int = 0
    size_bytes: int = 0
    modified_ms: int = 0
    captured_ms: int | None = None
    time_source: str = ""
    time_raw: str = ""
    assumed_zone: bool = False
    confirmed: bool = False
    included: bool = True
    error: str = ""
    duplicate_of: str = ""
    time_conflict: bool = False

    @property
    def uncertain(self) -> bool:
        """缺时间、缺时区、文件名推断都需要提示用户。"""
        return self.captured_ms is None or self.assumed_zone or self.time_source == "filename" or self.time_conflict

    @property
    def sort_key(self) -> tuple[bool, int, list[str]]:
        """空时间置后，同一时刻按自然文件名排序。"""
        name = Path(self.path).name.casefold()
        return (
            self.captured_ms is None,
            self.captured_ms or 0,
            [part.zfill(24) if part.isdigit() else part for part in re.split(r"(\d+)", name)],
        )


def fingerprint(path: Path, cancelled: Callable[[], bool]) -> str:
    """流式计算完整指纹，避免按文件名或前缀误删同机位片段。"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            if cancelled():
                raise DensifyError("已取消", code="RUN_CANCELLED")
            digest.update(chunk)
    return digest.hexdigest()


def _source(info: VideoInfo, cancelled: Callable[[], bool]) -> Source:
    path = info.path
    before = path.stat()
    digest = fingerprint(path, cancelled)
    after = path.stat()
    if before.st_mtime_ns != after.st_mtime_ns or info.size_bytes != after.st_size:
        raise MediaError("扫描期间文件发生变化，请重新扫描")
    item = Source(
        str(path),
        digest,
        info.duration_ms,
        info.size_bytes,
        after.st_mtime_ns // 1_000_000,
        info.captured_ms,
        info.capture_tag,
        info.capture_raw,
        info.assumed_zone,
    )
    if item.captured_ms is None:
        match = re.search(
            r"(?<!\d)(20\d{2})[-_]?(\d{2})[-_]?(\d{2})[T _-]?(\d{2})[-:]?(\d{2})[-:]?(\d{2})(?!\d)", path.stem
        )
        if match:
            try:
                stamp = datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S")
                item.captured_ms = round(stamp.timestamp() * 1000)
                item.time_source, item.time_raw, item.assumed_zone = "filename", match.group(), True
            except (ValueError, OSError, OverflowError):
                pass
    return item


def scan_directory(
    root: Path,
    *,
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[int, int, Path], None] | None = None,
) -> list[Source]:
    """只扫描当前层普通视频文件，保留失败项及重复项以便核对。"""
    paths = sorted(
        p
        for p in root.resolve().iterdir()
        if not p.name.startswith(".") and p.suffix.lower() in VIDEO_EXTS and not p.is_symlink() and p.is_file()
    )
    sources: list[Source] = []
    for n, path in enumerate(paths, 1):
        if cancelled():
            raise DensifyError("已取消", code="RUN_CANCELLED")
        if progress:
            progress(n, len(paths), path)
        try:
            item = _source(probe_video(path), cancelled)
        except (OSError, MediaError) as exc:
            item = Source(str(path), included=False, error=exc.message if isinstance(exc, MediaError) else str(exc))
        sources.append(item)
    sources.sort(key=lambda s: s.sort_key)
    seen: dict[str, str] = {}
    for item in sources:
        if not item.error:
            if item.source_id in seen:
                item.duplicate_of = seen[item.source_id]
                item.included = False
            else:
                seen[item.source_id] = Path(item.path).name
    earlier: Source | None = None
    for item in sources:
        if not item.included or item.captured_ms is None:
            continue
        if (
            earlier is not None
            and earlier.captured_ms is not None
            and item.captured_ms < earlier.captured_ms + earlier.duration_ms
        ):
            item.time_conflict = earlier.time_conflict = True
            if item.captured_ms + item.duration_ms <= earlier.captured_ms + earlier.duration_ms:
                continue
        earlier = item
    return sources


def preview_bytes(source: Source) -> bytes:
    """读取靠近片头的一张缩略图，仅用于桌面清单，不写入原片目录。"""
    binary = find_binary("ffmpeg")
    if not binary:
        return b""
    try:
        result = subprocess.run(
            [
                binary,
                "-nostdin",
                "-v",
                "error",
                "-ss",
                f"{min(1, source.duration_ms / 5000):.3f}",
                "-i",
                source.path,
                "-frames:v",
                "1",
                "-vf",
                "scale=160:90:force_original_aspect_ratio=decrease",
                "-f",
                "image2pipe",
                "-c:v",
                "mjpeg",
                "pipe:1",
            ],
            capture_output=True,
            timeout=10,
            check=True,
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        return b""
