"""音频抽取（16k 单声道 WAV）、超长音频切块与内挂字幕抽取。"""

from __future__ import annotations

import re
import subprocess
import wave
from pathlib import Path
from typing import Any

from densify.media.binaries import find_binary

_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)
_TAG_RE = re.compile(r"\{\\[^}]*\}|<[^>]+>")


def extract_audio(path: Path, target: Path) -> Path | None:
    """从视频抽取 16kHz 单声道 16-bit PCM WAV；无音轨或失败返回 None。"""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg,
        "-v",
        "error",
        "-y",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(target),
    ]
    result = subprocess.run(command, capture_output=True, timeout=900)
    return target if result.returncode == 0 and target.exists() else None


def split_audio_chunks(
    wav_path: Path,
    out_dir: Path,
    *,
    max_chunk_s: int = 600,
    overlap_ms: int = 300,
) -> list[tuple[Path, int]]:
    """按上限时长切分 WAV，返回 ``[(chunk_path, offset_ms), ...]``。"""
    with wave.open(str(wav_path), "rb") as source:
        channels = source.getnchannels()
        sampwidth = source.getsampwidth()
        framerate = source.getframerate()
        nframes = source.getnframes()

        if framerate <= 0 or nframes <= 0:
            return [(wav_path, 0)]

        duration_s = nframes / framerate
        if duration_s <= max_chunk_s:
            return [(wav_path, 0)]

        out_dir.mkdir(parents=True, exist_ok=True)
        for stale in out_dir.glob("chunk-*.wav"):
            stale.unlink(missing_ok=True)

        step_frames = max(1, int(max_chunk_s * framerate))
        overlap_frames = max(0, int(overlap_ms / 1000.0 * framerate))

        chunks: list[tuple[Path, int]] = []
        start_frame = 0
        index = 0
        while start_frame < nframes:
            if index > 0 and (nframes - start_frame) <= overlap_frames:
                break
            read_count = min(nframes - start_frame, step_frames + overlap_frames)
            source.setpos(start_frame)
            pcm = source.readframes(read_count)

            chunk_path = out_dir / f"chunk-{index:03d}.wav"
            with wave.open(str(chunk_path), "wb") as dst:
                dst.setnchannels(channels)
                dst.setsampwidth(sampwidth)
                dst.setframerate(framerate)
                dst.writeframes(pcm)

            offset_ms = round(start_frame * 1000.0 / framerate)
            chunks.append((chunk_path, offset_ms))
            start_frame += step_frames
            index += 1

    return chunks


def _hms_to_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 3600 + int(m) * 60 + int(s)) * 1000) + int(ms)


def parse_srt(srt_text: str) -> list[dict[str, Any]]:
    """解析 SRT 字幕文本并合并相邻重复句。"""
    items: list[dict[str, Any]] = []
    blocks = re.split(r"\r?\n\s*\r?\n", srt_text.strip())
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        time_idx = next((i for i, line in enumerate(lines) if _SRT_TIME_RE.search(line)), -1)
        if time_idx < 0:
            continue
        match = _SRT_TIME_RE.search(lines[time_idx])
        if match is None:
            continue
        start_ms = _hms_to_ms(*match.groups()[:4])
        end_ms = max(start_ms, _hms_to_ms(*match.groups()[4:]))
        raw_text = " ".join(lines[time_idx + 1 :])
        clean = re.sub(r"\s+", " ", _TAG_RE.sub("", raw_text)).strip()
        if not clean:
            continue
        if items and items[-1]["text"] == clean and start_ms <= items[-1]["end_ms"] + 500:
            items[-1]["end_ms"] = max(items[-1]["end_ms"], end_ms)
        else:
            items.append({"start_ms": start_ms, "end_ms": end_ms, "text": clean})
    return items


def extract_subtitles(
    path: Path,
    out_srt: Path,
    *,
    stream_index: int = 0,
) -> list[dict[str, Any]]:
    """抽取内挂文本字幕轨并解析；失败或无字幕返回空列表。"""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        return []
    out_srt.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg,
        "-v",
        "error",
        "-y",
        "-i",
        str(path),
        "-map",
        f"0:s:{stream_index}",
        "-c:s",
        "srt",
        str(out_srt),
    ]
    result = subprocess.run(command, capture_output=True, timeout=180)
    if result.returncode != 0 or not out_srt.exists():
        return []
    return parse_srt(out_srt.read_text(encoding="utf-8", errors="replace"))
