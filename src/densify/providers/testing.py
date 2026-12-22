"""Provider 连通性与最小推理测试。"""

from __future__ import annotations

import io
import math
import struct
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, cast

from PIL import Image, ImageDraw
from pydantic import BaseModel

from densify.core.config import TASKS, Config, ProviderConfig, Task
from densify.core.errors import ConfigError
from densify.providers.base import (
    AsrProvider,
    LlmProvider,
    OcrProvider,
    VisionContext,
    VlmProvider,
)
from densify.providers.factory import build


class _PingSchema(BaseModel):
    ok: bool


def _make_sample_image_bytes() -> bytes:
    image = Image.new("RGB", (256, 96), color=(245, 245, 245))
    draw = ImageDraw.Draw(image)
    draw.rectangle((8, 8, 248, 88), outline=(30, 120, 200), width=3)
    draw.text((24, 38), "DENSIFY 123", fill=(20, 20, 20))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _write_sample_wav(path: Path, *, duration_s: float = 1.0, rate: int = 16000) -> None:
    frames = int(duration_s * rate)
    samples = bytearray()
    for i in range(frames):
        val = int(2000 * math.sin(2.0 * math.pi * 440.0 * i / rate))
        samples.extend(struct.pack("<h", val))
    with wave.open(str(path), "wb") as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(rate)
        dst.writeframes(bytes(samples))


async def test_provider_config(
    task: Task,
    name: str,
    provider_cfg: ProviderConfig,
    *,
    audio: Path | None = None,
    image: Path | None = None,
    prompt: str | None = None,
) -> dict[str, Any]:
    """针对单个 provider 配置发起一次真实调用测试。"""
    instance = build(task, name, provider_cfg)
    started = time.perf_counter()

    if task == "llm":
        llm = cast(LlmProvider, instance)
        result = await llm.complete_json(
            system='你是连通性探针，只返回严格 JSON：{"ok": true}。',
            user=prompt or "请返回 ok=true",
            schema=_PingSchema,
            temperature=0.0,
        )
        detail = f"ok={result.ok}"
    elif task == "vlm":
        vlm = cast(VlmProvider, instance)
        img_bytes = image.read_bytes() if image else _make_sample_image_bytes()
        obs = await vlm.observe(img_bytes, context=VisionContext(pts_ms=0, scene_index=0))
        detail = f"description={obs.description[:60]}"
    elif task == "ocr":
        ocr = cast(OcrProvider, instance)
        img_bytes = image.read_bytes() if image else _make_sample_image_bytes()
        blocks = await ocr.recognize(img_bytes, mode="screen")
        sample = " / ".join(block.text for block in blocks[:3])
        detail = f"blocks={len(blocks)}" + (f" ({sample})" if sample else "")
    elif task == "asr":
        asr = cast(AsrProvider, instance)
        if audio is not None:
            segments = await asr.transcribe(audio, language="zh")
            detail = f"segments={len(segments)}"
        else:
            with tempfile.TemporaryDirectory() as tmpdir:
                wav_path = Path(tmpdir) / "probe.wav"
                _write_sample_wav(wav_path)
                segments = await asr.transcribe(wav_path, language="zh")
                detail = f"segments={len(segments)}（1s 探针音频）"
    else:
        raise ConfigError(f"不支持测试 task={task!r}")

    latency_ms = round((time.perf_counter() - started) * 1000)
    return {
        "provider": f"{task}.{name}",
        "task": task,
        "type": provider_cfg.type,
        "ok": True,
        "latency_ms": latency_ms,
        "detail": detail,
    }


async def test_provider(
    config: Config,
    ref: str,
    *,
    audio: Path | None = None,
    image: Path | None = None,
    prompt: str | None = None,
) -> dict[str, Any]:
    """按 ``<task>.<name>`` 引用从配置加载并测试单个 provider。"""
    task_str, sep, name = ref.partition(".")
    if not sep or not name:
        raise ConfigError(
            f"provider 引用格式错误：{ref!r}",
            hint="格式应为 '<task>.<name>'，例如 asr.xiaomi 或 llm.default",
        )
    for valid_task in TASKS:
        if task_str == valid_task:
            provider_cfg = config.provider(valid_task, name)
            return await test_provider_config(
                valid_task,
                name,
                provider_cfg,
                audio=audio,
                image=image,
                prompt=prompt,
            )
    raise ConfigError(
        f"provider 引用格式错误：{ref!r}",
        hint="格式应为 '<task>.<name>'，例如 asr.xiaomi 或 llm.default",
    )
