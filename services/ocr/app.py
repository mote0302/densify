"""本地 OCR 服务：RapidOCR（PP-OCR ONNX）。

支持两种模式：
  - screen  : 整帧文字
  - subtitle: 裁底部 32% 再识别，bbox 映射回原图
"""

from __future__ import annotations

import io
import sys
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.api import InferRequest, decode_input

app = FastAPI(title="Densify OCR Service", version="0.1.0")
STARTED = time.time()
_ocr = None
_last_error: str | None = None


def _load() -> None:
    global _ocr, _last_error
    if _ocr is not None:
        return
    try:
        from rapidocr_onnxruntime import RapidOCR

        _ocr = RapidOCR()
        _last_error = None
    except Exception as exc:
        _last_error = str(exc)[:500]


def _bbox_from_points(points: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def _recognize(image: Image.Image, mode: str) -> list[dict]:
    _load()
    if _ocr is None:
        raise RuntimeError(_last_error or "ocr not ready")

    offset_y = 0
    width, height = image.size
    working = image
    if mode == "subtitle":
        top = int(height * 0.68)
        working = image.crop((0, top, width, height))
        offset_y = top

    import numpy as np

    result, _elapse = _ocr(np.array(working.convert("RGB")))
    blocks: list[dict] = []
    for item in result or []:
        points, text, score = item[0], item[1], item[2]
        if not text or not str(text).strip():
            continue
        x, y, w, h = _bbox_from_points(points)
        blocks.append(
            {
                "text": str(text).strip(),
                "bbox": [round(x, 1), round(y + offset_y, 1), round(w, 1), round(h, 1)],
                "confidence": round(float(score), 4) if score is not None else None,
                "kind": "subtitle" if mode == "subtitle" else "screen_text",
            }
        )
    blocks.sort(key=lambda block: (block["bbox"][1], block["bbox"][0]))
    return blocks


@app.get("/health")
def health() -> dict:
    _load()
    return {
        "status": "ok" if _ocr is not None else "degraded",
        "model_loaded": _ocr is not None,
        "device": "cpu",
        "model_id": "local-ocr",
        "model_version": "ppocr-onnx",
        "uptime_s": round(time.time() - STARTED, 1),
        "error": _last_error,
    }


@app.post("/infer")
def infer(request: InferRequest) -> dict:
    if request.task != "ocr":
        raise HTTPException(
            status_code=400, detail={"error": {"code": "TASK_MISMATCH", "message": "expected task=ocr"}}
        )
    data = decode_input(request)
    if not data:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_INPUT", "message": "empty image"}})
    mode = str(request.params.get("mode", "screen"))
    if mode not in {"screen", "subtitle"}:
        raise HTTPException(
            status_code=400, detail={"error": {"code": "INVALID_MODE", "message": "mode must be screen|subtitle"}}
        )
    started = time.time()
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail={"error": {"code": "INVALID_IMAGE", "message": str(exc)[:200]}}
        ) from exc
    try:
        blocks = _recognize(image, mode)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail={"error": {"code": "OCR_FAILED", "message": str(exc)[:500], "retryable": True}}
        ) from exc
    return {
        "outputs": {"blocks": blocks, "image_width": image.width, "image_height": image.height, "mode": mode},
        "model_id": "local-ocr",
        "model_version": "ppocr-onnx",
        "elapsed_ms": int((time.time() - started) * 1000),
    }
