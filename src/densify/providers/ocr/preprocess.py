"""OCR 前处理：字幕带裁剪放大与归一化坐标还原。"""

from __future__ import annotations

import io

from PIL import Image


def crop_subtitle_band(image: bytes) -> tuple[bytes, float, float]:
    """裁剪底部字幕区域并放大 2 倍，返回 ``(jpeg_bytes, y_offset_ratio, height_ratio)``。"""
    with Image.open(io.BytesIO(image)) as opened:
        rgb = opened.convert("RGB")
        width, height = rgb.size
        if width <= 0 or height <= 0:
            return image, 0.0, 1.0
        band_ratio = 0.25 if height > width else 0.32
        top = max(0, min(height - 1, round(height * (1.0 - band_ratio))))
        cropped = rgb.crop((0, top, width, height))
        upscaled = cropped.resize(
            (max(1, cropped.width * 2), max(1, cropped.height * 2)),
            Image.Resampling.LANCZOS,
        )
        buf = io.BytesIO()
        upscaled.save(buf, format="JPEG", quality=90)
        y_offset_ratio = top / height
        height_ratio = (height - top) / height
        return buf.getvalue(), y_offset_ratio, height_ratio


def remap_subtitle_bbox(
    bbox: tuple[float, float, float, float],
    y_offset_ratio: float,
    height_ratio: float,
) -> tuple[float, float, float, float]:
    """把字幕带内的归一化坐标映射回原图 ``[0, 1]`` 坐标系。"""
    x, y, w, h = bbox
    mapped_y = y_offset_ratio + y * height_ratio
    mapped_h = h * height_ratio
    return (
        max(0.0, min(1.0, x)),
        max(0.0, min(1.0, mapped_y)),
        max(0.0, min(1.0, w)),
        max(0.0, min(1.0, mapped_h)),
    )
