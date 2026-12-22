"""本地人脸服务：YuNet 检测 + 5 关键点。

只做检测/关键点，不做身份识别，也不落特征。
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.api import InferRequest, decode_input

MODEL_PATH = Path(
    os.environ.get(
        "DENSIFY_FACE_MODEL",
        str(Path.home() / ".densify/models/face/face_detection_yunet_2023mar.onnx"),
    )
).expanduser()

app = FastAPI(title="Densify Face Service", version="0.1.0")
STARTED = time.time()
_detector = None
_last_error: str | None = None


def _create(width: int, height: int):
    if not MODEL_PATH.exists():
        raise RuntimeError(f"model path not found: {MODEL_PATH}")
    detector = cv2.FaceDetectorYN_create(str(MODEL_PATH), "", (max(1, width), max(1, height)), 0.6, 0.3, 5000)
    detector.setInputSize((max(1, width), max(1, height)))
    return detector


def _load() -> None:
    global _detector, _last_error
    if _detector is not None:
        return
    try:
        _detector = _create(320, 320)
        _last_error = None
    except Exception as exc:
        _last_error = str(exc)[:500]


@app.get("/health")
def health() -> dict:
    _load()
    return {
        "status": "ok" if _detector is not None else "degraded",
        "model_loaded": _detector is not None,
        "device": "cpu",
        "model_id": "local-face",
        "model_version": MODEL_PATH.stem,
        "model_path": str(MODEL_PATH),
        "uptime_s": round(time.time() - STARTED, 1),
        "error": _last_error,
    }


@app.post("/infer")
def infer(request: InferRequest) -> dict:
    if request.task != "face":
        raise HTTPException(
            status_code=400, detail={"error": {"code": "TASK_MISMATCH", "message": "expected task=face"}}
        )
    _load()
    if _detector is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": {"code": "MODEL_NOT_READY", "message": _last_error or "model not ready", "retryable": True}
            },
        )
    data = decode_input(request)
    if not data:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_INPUT", "message": "empty image"}})
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_IMAGE", "message": "decode failed"}})
    height, width = image.shape[:2]
    score_threshold = float(request.params.get("score_threshold", 0.6))
    max_faces = int(request.params.get("max_faces", 50))
    started = time.time()
    try:
        detector = _create(width, height)
        detector.setScoreThreshold(score_threshold)
        _count, faces = detector.detect(image)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail={"error": {"code": "FACE_FAILED", "message": str(exc)[:500], "retryable": True}}
        ) from exc
    detections: list[dict] = []
    for face in faces if faces is not None else []:
        values = [float(value) for value in face]
        bbox = values[:4]
        landmarks = [[round(values[4 + index * 2], 1), round(values[4 + index * 2 + 1], 1)] for index in range(5)]
        detections.append(
            {
                "bbox": [round(value, 1) for value in bbox],
                "score": round(values[-1], 4),
                "landmarks": landmarks,
                "feature": None,
            }
        )
    detections.sort(key=lambda item: item["score"], reverse=True)
    detections = detections[:max_faces]
    return {
        "outputs": {
            "detections": detections,
            "image_width": width,
            "image_height": height,
        },
        "model_id": "local-face",
        "model_version": MODEL_PATH.stem,
        "elapsed_ms": int((time.time() - started) * 1000),
    }
