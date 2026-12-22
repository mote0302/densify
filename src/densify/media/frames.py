"""真实帧抽取：select 保时间戳 + vfr 防复制 + frame_pts 校准 + 质量与去重指标。"""

from __future__ import annotations

import hashlib
import math
import re
import statistics
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from densify.core.errors import MediaError
from densify.media.binaries import find_binary

_DCT_SIZE = 32
_DCT_LOW = 8


def _build_dct_matrix(size: int = _DCT_SIZE) -> np.ndarray:
    k = np.arange(size)[:, None]
    n = np.arange(size)[None, :]
    matrix = np.cos(math.pi * (2 * n + 1) * k / (2 * size))
    matrix[0, :] *= 1.0 / math.sqrt(size)
    matrix[1:, :] *= math.sqrt(2.0 / size)
    return matrix.astype(np.float32)


_DCT_MATRIX = _build_dct_matrix()


@dataclass(frozen=True, slots=True)
class Frame:
    """抽帧产物及其画质/哈希特征。"""

    index: int
    pts_ms: int
    path: Path
    width: int
    height: int
    sha256: str = ""
    phash: str = ""
    sharpness: float = 0.0
    luma: float = 0.5


def compute_phash(gray_32: np.ndarray) -> str:
    """基于 32×32 灰度图 2D DCT 低频 8×8 计算 64-bit pHash（16 位 hex）。"""
    dct = _DCT_MATRIX @ gray_32.astype(np.float32) @ _DCT_MATRIX.T
    low = dct[:_DCT_LOW, :_DCT_LOW].flatten()
    # 排除 (0,0) 直流分量，避免整体亮度偏移主导哈希。
    ac = low[1:]
    median = float(np.median(ac))
    bits = 0
    for val in low:
        bits = (bits << 1) | (1 if float(val) > median else 0)
    return f"{bits:016x}"


def hamming_distance(first: str, second: str) -> int:
    """计算两个 hex pHash 的汉明距离。"""
    if not first or not second:
        return 64
    try:
        return (int(first, 16) ^ int(second, 16)).bit_count()
    except ValueError:
        return 64


def compute_frame_metrics(path: Path) -> tuple[int, int, str, str, float, float]:
    """计算单帧的宽高、sha256、pHash、清晰度（拉普拉斯方差归一化）与平均亮度。"""
    raw = path.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    with Image.open(path) as opened:
        width, height = opened.size
        gray_img = opened.convert("L")
        phash_arr = np.asarray(gray_img.resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.BILINEAR), dtype=np.float32)
        phash = compute_phash(phash_arr)

        max_edge = 512
        if max(width, height) > max_edge and width > 0 and height > 0:
            scale = max_edge / max(width, height)
            metric_img = gray_img.resize(
                (max(3, round(width * scale)), max(3, round(height * scale))),
                Image.Resampling.BILINEAR,
            )
        else:
            metric_img = gray_img
        arr = np.asarray(metric_img, dtype=np.float32)

    luma = float(np.mean(arr) / 255.0) if arr.size else 0.0
    if arr.shape[0] >= 3 and arr.shape[1] >= 3:
        center = arr[1:-1, 1:-1]
        lap = (
            arr[:-2, 1:-1]
            + arr[2:, 1:-1]
            + arr[1:-1, :-2]
            + arr[1:-1, 2:]
            - 4.0 * center
        )
        var = float(np.var(lap))
        sharpness = min(1.0, var / 500.0)
    else:
        sharpness = 0.0

    return width, height, sha256, phash, round(sharpness, 4), round(luma, 4)


def _packet_pts(path: Path) -> list[float]:
    ffprobe = find_binary("ffprobe")
    if not ffprobe:
        return []
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v",
                "-show_entries",
                "packet=pts_time",
                "-of",
                "csv=p=0",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
    except (subprocess.SubprocessError, OSError):
        return []
    if result.returncode != 0:
        return []
    values: list[float] = []
    for line in result.stdout.splitlines():
        token = line.strip().strip(",")
        if not token:
            continue
        try:
            values.append(float(token))
        except ValueError:
            continue
    return sorted(values)


def _select_pts(values: list[float], interval: float, limit: int) -> list[float]:
    selected: list[float] = []
    previous: float | None = None
    for value in values:
        if previous is None or value - previous >= interval:
            selected.append(value)
            previous = value
            if len(selected) >= limit:
                break
    return selected


def _frame_number(item: Path) -> int:
    match = re.search(r"frame-(\d+)", item.name)
    return int(match.group(1)) if match else 10**9


def _calibrate_pts_ms(
    frame_nums: list[int],
    selected: list[float],
    interval: float,
) -> list[int]:
    ratios: list[float] = []
    for index, frame_num in enumerate(frame_nums):
        if index >= len(selected) or frame_num <= 0 or frame_num >= 10**9:
            continue
        if selected[index] > 0:
            ratios.append(selected[index] / frame_num)
    scale = statistics.median(ratios) if ratios else None

    result: list[int] = []
    for index, frame_num in enumerate(frame_nums):
        if scale is not None and 0 <= frame_num < 10**9:
            result.append(round(frame_num * scale * 1000))
        elif index < len(selected):
            result.append(round(selected[index] * 1000))
        else:
            result.append(round(index * interval * 1000))
    return result


def extract_frames(
    path: Path,
    out_dir: Path,
    *,
    fps: float = 1.0 / 3.0,
    max_frames: int = 120,
) -> list[Frame]:
    """按固定采样率抽帧，校准真实 PTS 并计算图像特征。"""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        raise MediaError("ffmpeg 未安装", code="FFMPEG_MISSING", hint="请安装 ffmpeg 或将其放到 vendor/ffmpeg/")
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("frame-*.jpg"):
        stale.unlink(missing_ok=True)

    interval = 1.0 / fps if fps > 0 else 3.0
    selected = _select_pts(_packet_pts(path), interval, max_frames)
    pattern = str(out_dir / "frame-%d.jpg")
    command = [
        ffmpeg,
        "-v",
        "error",
        "-i",
        str(path),
        "-vf",
        f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{interval:g})'",
        "-fps_mode",
        "vfr",
        "-frame_pts",
        "1",
        "-frames:v",
        str(max_frames),
        "-q:v",
        "3",
        pattern,
    ]
    subprocess.run(command, capture_output=True, timeout=900, check=True)

    paths = sorted(out_dir.glob("frame-*.jpg"), key=_frame_number)
    frame_nums = [_frame_number(item) for item in paths]
    pts_list = _calibrate_pts_ms(frame_nums, selected, interval)

    frames: list[Frame] = []
    for index, frame_path in enumerate(paths):
        width, height, sha256, phash, sharpness, luma = compute_frame_metrics(frame_path)
        frames.append(
            Frame(
                index=index,
                pts_ms=pts_list[index],
                path=frame_path,
                width=width,
                height=height,
                sha256=sha256,
                phash=phash,
                sharpness=sharpness,
                luma=luma,
            )
        )
    return frames


def filter_and_dedup_frames(
    frames: list[Frame],
    *,
    phash_threshold: int = 6,
) -> tuple[list[Frame], list[Frame]]:
    """过滤黑场/过曝/极模糊帧并按 pHash 去重；至少保底保留 1 帧。"""
    if not frames:
        return [], []

    quality_ok: list[Frame] = []
    dropped: list[Frame] = []
    for frame in frames:
        if frame.luma < 0.03 or frame.luma > 0.97 or frame.sharpness < 0.05:
            dropped.append(frame)
        else:
            quality_ok.append(frame)

    if not quality_ok:
        best = max(frames, key=lambda item: (item.sharpness, -item.index))
        return [best], [item for item in frames if item is not best]

    kept: list[Frame] = []
    for frame in quality_ok:
        if kept and hamming_distance(frame.phash, kept[-1].phash) <= phash_threshold:
            if frame.sharpness > kept[-1].sharpness:
                dropped.append(kept[-1])
                kept[-1] = frame
            else:
                dropped.append(frame)
            continue
        kept.append(frame)

    return kept, dropped
