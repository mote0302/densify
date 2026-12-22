"""通过 infer-json 协议调用本地模型服务（主动调用，非注册制）。"""

from __future__ import annotations

import base64
from collections.abc import Callable
from pathlib import Path

import httpx
from PIL import Image

from densify.core.config import ProviderConfig
from densify.core.errors import ProviderCallError
from densify.providers.base import (
    AsrSegment,
    OcrBlock,
    OcrMode,
    ProviderCapability,
    WordTiming,
)
from densify.providers.factory import register


class _InferJsonProvider:
    task: str = ""

    def __init__(self, *, name: str, config: ProviderConfig) -> None:
        if not config.base_url:
            raise ProviderCallError("infer_json provider 缺少 base_url")
        self.name = name
        self.base_url = config.base_url.rstrip("/")
        self.model_id = str(getattr(config, "model_id", name))
        self.timeout = float(config.timeout_s)
        self.capability = ProviderCapability()

    async def _post(self, payload: dict) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(f"{self.base_url}/infer", json=payload)
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                f"本地模型服务不可达：{self.base_url}",
                hint=str(exc),
                retryable=True,
            ) from exc
        if response.status_code != 200:
            detail = response.text[:500]
            raise ProviderCallError(
                f"本地模型服务 HTTP {response.status_code}",
                hint=detail,
                retryable=response.status_code >= 500 or response.status_code == 429,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderCallError("本地模型服务返回非 JSON", retryable=True) from exc
        outputs = data.get("outputs")
        if not isinstance(outputs, dict):
            raise ProviderCallError("本地模型服务响应缺少 outputs")
        return outputs

    def _request(self, data: bytes, params: dict) -> dict:
        return {
            "task": self.task,
            "input_base64": base64.b64encode(data).decode("ascii"),
            "params": params,
            "model_id": self.model_id,
            "model_version": "1",
        }


@register("asr", "infer_json")
class InferJsonAsr(_InferJsonProvider):
    task = "asr"

    async def transcribe(
        self,
        audio_path: Path,
        *,
        language: str,
        progress: Callable[[float], None] | None = None,
    ) -> list[AsrSegment]:
        data = audio_path.read_bytes()
        outputs = await self._post(self._request(data, {"language": language, "word_timestamps": True}))
        segments: list[AsrSegment] = []
        for item in outputs.get("segments", []):
            start_ms = round(float(item.get("start", 0.0)) * 1000)
            end_ms = round(float(item.get("end", 0.0)) * 1000)
            words = None
            if item.get("words"):
                words = [
                    WordTiming(
                        start_ms=round(float(word.get("start", 0.0)) * 1000),
                        end_ms=round(float(word.get("end", 0.0)) * 1000),
                        text=str(word.get("text", "")),
                    )
                    for word in item["words"]
                ]
            segments.append(
                AsrSegment(
                    start_ms=start_ms,
                    end_ms=end_ms,
                    text=str(item.get("text", "")).strip(),
                    confidence=item.get("confidence"),
                    words=words,
                )
            )
        if progress:
            progress(1.0)
        return segments


@register("ocr", "infer_json")
class InferJsonOcr(_InferJsonProvider):
    task = "ocr"

    async def recognize(
        self,
        image: bytes,
        *,
        mode: OcrMode,
        hints: dict[str, object] | None = None,
    ) -> list[OcrBlock]:
        outputs = await self._post(self._request(image, {"mode": mode}))
        width = int(outputs.get("image_width") or 0)
        height = int(outputs.get("image_height") or 0)
        if not width or not height:
            with Image.open(__import__("io").BytesIO(image)) as opened:
                width, height = opened.size
        blocks: list[OcrBlock] = []
        for item in outputs.get("blocks", []):
            x, y, w, h = (float(value) for value in item.get("bbox", [0, 0, 0, 0]))
            blocks.append(
                OcrBlock(
                    text=str(item.get("text", "")).strip(),
                    bbox=(
                        max(0.0, min(1.0, x / width)),
                        max(0.0, min(1.0, y / height)),
                        max(0.0, min(1.0, w / width)),
                        max(0.0, min(1.0, h / height)),
                    ),
                    confidence=item.get("confidence"),
                    kind=item.get("kind", "screen_text"),
                )
            )
        return blocks
