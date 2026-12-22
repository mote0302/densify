"""模型服务共用的小工具：请求模型、解码、错误响应。"""

from __future__ import annotations

import base64
import binascii
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field


class InferRequest(BaseModel):
    """对齐旧项目 infer-json 协议。"""

    task: str
    input_base64: str
    params: dict[str, Any] = Field(default_factory=dict)
    model_id: str = ""
    model_version: str = ""


def decode_input(request: InferRequest) -> bytes:
    """解码 base64；失败抛 400，不把底层异常暴露给调用方。"""
    try:
        return base64.b64decode(request.input_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "INVALID_INPUT", "message": "input_base64 解码失败", "retryable": False}},
        ) from exc


def error(status_code: int, code: str, message: str, retryable: bool = False) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error": {"code": code, "message": message, "retryable": retryable}},
    )
