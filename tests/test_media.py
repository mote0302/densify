"""媒体层单元测试：基于 ffmpeg lavfi 合成测试视频。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from densify.core.errors import MediaError
from densify.media.audio import extract_audio, parse_srt, split_audio_chunks
from densify.media.binaries import find_binary
from densify.media.frames import extract_frames, filter_and_dedup_frames, hamming_distance
from densify.media.probe import probe_video


def _make_synthetic_video(target: Path, duration_s: int = 4) -> Path:
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg 未安装")
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration_s}:size=320x240:rate=10",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_s}:sample_rate=16000",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(target),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return target


def test_probe_video_and_missing(tmp_path: Path) -> None:
    with pytest.raises(MediaError) as missing_exc:
        probe_video(tmp_path / "missing.mp4")
    assert missing_exc.value.code == "SOURCE_UNAVAILABLE"

    video = _make_synthetic_video(tmp_path / "sample.mp4", duration_s=4)
    info = probe_video(video)
    assert info.width == 320
    assert info.height == 240
    assert 3500 <= info.duration_ms <= 4500
    assert info.has_audio is True


def test_extract_frames_metrics_and_dedup(tmp_path: Path) -> None:
    video = _make_synthetic_video(tmp_path / "sample.mp4", duration_s=4)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    stale = frames_dir / "frame-999999.jpg"
    stale.write_bytes(b"stale")

    frames = extract_frames(video, frames_dir, fps=1.0, max_frames=10)
    assert not stale.exists()
    assert len(frames) >= 3
    assert all(frame.pts_ms >= 0 for frame in frames)
    assert [frame.pts_ms for frame in frames] == sorted(frame.pts_ms for frame in frames)
    assert all(len(frame.sha256) == 64 and len(frame.phash) == 16 for frame in frames)
    assert all(0.0 <= frame.sharpness <= 1.0 and 0.0 <= frame.luma <= 1.0 for frame in frames)

    kept, dropped = filter_and_dedup_frames(frames, phash_threshold=6)
    assert len(kept) >= 1
    assert len(kept) + len(dropped) == len(frames)
    assert hamming_distance(frames[0].phash, frames[0].phash) == 0


def test_extract_audio_and_split_chunks(tmp_path: Path) -> None:
    video = _make_synthetic_video(tmp_path / "sample.mp4", duration_s=4)
    wav = extract_audio(video, tmp_path / "audio.wav")
    assert wav is not None and wav.is_file()

    chunks = split_audio_chunks(wav, tmp_path / "chunks", max_chunk_s=2, overlap_ms=300)
    assert len(chunks) == 2
    assert chunks[0][1] == 0
    assert 1900 <= chunks[1][1] <= 2100
    assert all(path.is_file() for path, _ in chunks)


def test_parse_srt_merges_adjacent_duplicates() -> None:
    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\n第一句字幕\n\n"
        "2\n00:00:02,200 --> 00:00:03,500\n第一句字幕\n\n"
        "3\n00:00:05,000 --> 00:00:06,000\n{\\an8}第二句\n"
    )
    items = parse_srt(srt)
    assert len(items) == 2
    assert items[0]["start_ms"] == 1000 and items[0]["end_ms"] == 3500
    assert items[1]["text"] == "第二句"
