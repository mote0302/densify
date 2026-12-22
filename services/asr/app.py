"""本地 ASR 服务：mlx-whisper（Apple GPU）。

接口对齐旧项目 infer-json：
  POST /infer  {"task":"asr","input_base64":"<wav>","params":{...}}
  GET  /health
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import contextlib

from common.api import InferRequest, decode_input

MODEL_PATH = Path(
    os.environ.get(
        "DENSIFY_ASR_MODEL",
        str(Path.home() / ".densify/models/whisper-large-v3-turbo"),
    )
).expanduser()
TMP_DIR = Path(os.environ.get("DENSIFY_TMP", str(Path.home() / ".densify/tmp")))
TMP_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Densify ASR Service", version="0.1.0")
STARTED = time.time()
_model_ready = False
_last_error: str | None = None


def _load() -> None:
    global _model_ready, _last_error
    if _model_ready:
        return
    if not MODEL_PATH.exists():
        _last_error = f"model path not found: {MODEL_PATH}"
        return
    # mlx_whisper lazily loads weights on first transcribe; touching the import
    # here makes /health reflect missing dependencies early.
    import mlx_whisper  # noqa: F401

    _model_ready = True
    _last_error = None


def _transcribe(audio_path: Path, language: str, word_timestamps: bool) -> dict:
    import mlx_whisper

    result = mlx_whisper.transcribe(
        str(audio_path),
        path_or_hf_repo=str(MODEL_PATH),
        language=language or "zh",
        word_timestamps=word_timestamps,
        verbose=False,
    )
    segments = []
    for item in result.get("segments", []):
        segment = {
            "start": round(float(item.get("start", 0.0)), 3),
            "end": round(float(item.get("end", 0.0)), 3),
            "text": str(item.get("text", "")).strip(),
        }
        words = item.get("words") or []
        if words:
            segment["words"] = [
                {
                    "start": round(float(word.get("start", 0.0)), 3),
                    "end": round(float(word.get("end", 0.0)), 3),
                    "text": str(word.get("word", "")),
                }
                for word in words
            ]
        segments.append(segment)
    return {
        "segments": segments,
        "language": result.get("language") or (language or "zh"),
        "text": str(result.get("text", "")).strip(),
    }


@app.get("/health")
def health() -> dict:
    _load()
    return {
        "status": "ok" if _model_ready else "degraded",
        "model_loaded": _model_ready,
        "device": "mlx-metal",
        "model_id": "local-asr",
        "model_version": MODEL_PATH.name,
        "model_path": str(MODEL_PATH),
        "uptime_s": round(time.time() - STARTED, 1),
        "error": _last_error,
    }


@app.post("/infer")
async def infer(request: InferRequest) -> dict:
    if request.task != "asr":
        raise HTTPException(
            status_code=400, detail={"error": {"code": "TASK_MISMATCH", "message": "expected task=asr"}}
        )
    _load()
    if not _model_ready:
        raise HTTPException(
            status_code=503,
            detail={
                "error": {"code": "MODEL_NOT_READY", "message": _last_error or "model not ready", "retryable": True}
            },
        )
    data = decode_input(request)
    if not data:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_INPUT", "message": "empty audio"}})

    suffix = ".wav" if data[:4] == b"RIFF" else ".bin"
    audio_path = TMP_DIR / f"asr-{uuid.uuid4().hex}{suffix}"
    audio_path.write_bytes(data)
    started = time.time()
    try:
        language = str(request.params.get("language", "zh"))
        word_timestamps = bool(request.params.get("word_timestamps", True))
        outputs = await asyncio.to_thread(_transcribe, audio_path, language, word_timestamps)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail={"error": {"code": "ASR_FAILED", "message": str(exc)[:500], "retryable": True}},
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            audio_path.unlink(missing_ok=True)
    return {
        "outputs": outputs,
        "model_id": "local-asr",
        "model_version": MODEL_PATH.name,
        "elapsed_ms": int((time.time() - started) * 1000),
    }
