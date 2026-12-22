"""RapidOCR（PP-OCR，ONNX）进程内 OCR。

不启动本地服务：模型在进程内加载，随包分发；首次调用初始化约 1–2 秒。
"""

from __future__ import annotations

import asyncio
import io
from typing import Any, Literal

from PIL import Image

from densify.core.config import ProviderConfig
from densify.core.errors import ProviderCallError
from densify.providers.base import OcrBlock, OcrMode, ProviderCapability
from densify.providers.factory import register
from densify.providers.ocr.preprocess import crop_subtitle_band, remap_subtitle_bbox


class RapidOcrProvider:
    """本地库形式的 OCR，返回归一化 bbox。"""

    task = "ocr"

    def __init__(self, *, name: str, config: ProviderConfig) -> None:
        self.name = name
        self._engine: Any | None = None
        self.capability = ProviderCapability()

    def _get_engine(self) -> Any:
        if self._engine is None:
            try:
                from rapidocr import RapidOCR
            except ImportError as exc:
                raise ProviderCallError(
                    "未安装 rapidocr",
                    hint="运行 uv sync --extra desktop",
                ) from exc
            self._engine = RapidOCR()
        return self._engine

    async def recognize(
        self,
        image: bytes,
        *,
        mode: OcrMode = "screen",
        hints: dict[str, object] | None = None,
    ) -> list[OcrBlock]:
        del hints
        return await asyncio.to_thread(self._recognize_sync, image, mode)

    def _recognize_sync(self, image: bytes, mode: OcrMode) -> list[OcrBlock]:
        payload_bytes = image
        y_offset_ratio = 0.0
        height_ratio = 1.0
        if mode == "subtitle":
            payload_bytes, y_offset_ratio, height_ratio = crop_subtitle_band(image)

        with Image.open(io.BytesIO(payload_bytes)) as img:
            width, height = img.size
        output = self._get_engine()(payload_bytes)
        boxes = getattr(output, "boxes", None)
        texts = getattr(output, "txts", None)
        scores = getattr(output, "scores", None)
        if boxes is None or texts is None:
            return []
        kinds: Literal["subtitle", "screen_text"] = (
            "subtitle" if mode == "subtitle" else "screen_text"
        )
        blocks: list[OcrBlock] = []
        for index, (box, text) in enumerate(zip(boxes, texts, strict=False)):
            value = str(text).strip()
            if not value:
                continue
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
            x0, y0 = min(xs), min(ys)
            x1, y1 = max(xs), max(ys)
            score = None
            if scores is not None and index < len(scores):
                score = float(scores[index])
            bbox: tuple[float, float, float, float] = (
                max(0.0, x0 / width),
                max(0.0, y0 / height),
                min(1.0, (x1 - x0) / width),
                min(1.0, (y1 - y0) / height),
            )
            if mode == "subtitle":
                bbox = remap_subtitle_bbox(bbox, y_offset_ratio, height_ratio)
            blocks.append(
                OcrBlock(
                    text=value,
                    bbox=bbox,
                    confidence=score,
                    kind=kinds,
                )
            )
        return blocks


register("ocr", "rapidocr")(RapidOcrProvider)
