"""阿里云 OCR（RecognizeGeneral，OpenAPI V3 签名）。"""

from __future__ import annotations

import io
import json
from typing import Any, Literal

import httpx
from PIL import Image

from densify.core.config import ProviderConfig
from densify.core.errors import ProviderCallError
from densify.providers.aliyun_sign import sign_headers
from densify.providers.base import OcrBlock, OcrMode, ProviderCapability
from densify.providers.factory import register
from densify.providers.ocr.preprocess import crop_subtitle_band, remap_subtitle_bbox
from densify.providers.retry import retry_call
from densify.providers.secrets import resolve_secret

API_VERSION = "2021-07-07"
DEFAULT_ENDPOINT = "https://ocr-api.cn-hangzhou.aliyuncs.com"


class AliyunOcrProvider:
    """通用文字识别，返回归一化 bbox。"""

    task = "ocr"

    def __init__(self, *, name: str, config: ProviderConfig) -> None:
        self.name = name
        self.endpoint = str(getattr(config, "endpoint", "") or DEFAULT_ENDPOINT).rstrip("/")
        self.access_key_id = str(getattr(config, "access_key_id", "") or "")
        self.access_key_secret = resolve_secret(
            getattr(config, "access_key_secret_ref", None)
        )
        self.timeout = float(config.timeout_s)
        self.capability = ProviderCapability()

    async def recognize(
        self,
        image: bytes,
        *,
        mode: OcrMode = "screen",
        hints: dict[str, object] | None = None,
    ) -> list[OcrBlock]:
        del hints
        if not self.access_key_id or not self.access_key_secret:
            raise ProviderCallError(
                "阿里 OCR 缺少 AccessKey",
                hint="在「设置 → 文字识别」里填写 AccessKey ID / Secret",
            )

        payload_bytes = image
        y_offset_ratio = 0.0
        height_ratio = 1.0
        if mode == "subtitle":
            payload_bytes, y_offset_ratio, height_ratio = crop_subtitle_band(image)

        url = f"{self.endpoint}/?Action=RecognizeGeneral&Version={API_VERSION}"

        async def _post() -> httpx.Response:
            headers = sign_headers(
                method="POST",
                url=url,
                action="RecognizeGeneral",
                version=API_VERSION,
                access_key_id=self.access_key_id,
                access_key_secret=self.access_key_secret,
                body=payload_bytes,
                extra_headers={"content-type": "application/octet-stream"},
            )
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(url, headers=headers, content=payload_bytes)
            except httpx.HTTPError as exc:
                raise ProviderCallError("阿里 OCR 请求失败", hint=str(exc), retryable=True) from exc
            if response.status_code != 200:
                raise ProviderCallError(
                    f"阿里 OCR HTTP {response.status_code}",
                    hint=response.text[:300],
                    retryable=response.status_code >= 500 or response.status_code == 429,
                )
            return response

        response = await retry_call(_post, attempts=3, base_delay=1.0)
        payload = response.json()
        data: Any = payload.get("Data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except json.JSONDecodeError as exc:
                raise ProviderCallError("阿里 OCR 返回的 Data 不是 JSON") from exc
        if not isinstance(data, dict):
            raise ProviderCallError("阿里 OCR 返回结构异常", hint=str(payload)[:300])

        width = int(data.get("width") or 0)
        height = int(data.get("height") or 0)
        if not width or not height:
            with Image.open(io.BytesIO(payload_bytes)) as img:
                width, height = img.size

        kinds: Literal["subtitle", "screen_text"] = (
            "subtitle" if mode == "subtitle" else "screen_text"
        )
        blocks: list[OcrBlock] = []
        for item in data.get("prism_wordsInfo", []):
            text = str(item.get("word", "")).strip()
            positions = item.get("pos") or []
            if not text or not positions:
                continue
            xs = [float(point.get("x", 0)) for point in positions]
            ys = [float(point.get("y", 0)) for point in positions]
            x0, y0 = min(xs), min(ys)
            x1, y1 = max(xs), max(ys)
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
                    text=text,
                    bbox=bbox,
                    confidence=None,
                    kind=kinds,
                )
            )
        return blocks


register("ocr", "aliyun_ocr")(AliyunOcrProvider)
