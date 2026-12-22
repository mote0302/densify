"""阿里云 NLS 实时语音识别（WebSocket，本地推流，不走 OSS）。

流程：
1. 用 AccessKey 调 ``CreateToken`` 换 Token（缓存到过期前）；
2. 连接 ``wss://nls-gateway-<region>.aliyuncs.com/ws/v1?token=...``；
3. 发 ``StartTranscription`` 并等待 ``TranscriptionStarted``；
4. 边推 16k 单声道 PCM 边并发接收 ``SentenceEnd``；
5. 发 ``StopTranscription`` 并等待 ``TranscriptionCompleted``。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from densify.core.config import ProviderConfig
from densify.core.errors import ProviderCallError
from densify.providers.aliyun_sign import sign_headers
from densify.providers.base import AsrSegment, ProviderCapability
from densify.providers.factory import register
from densify.providers.retry import retry_call
from densify.providers.secrets import resolve_secret

TOKEN_VERSION = "2019-08-13"
CHUNK_BYTES = 3200  # 16k * 2 bytes * 100ms
NAMESPACE = "SpeechTranscriber"


class AliyunNlsProvider:
    """NLS 实时流式 ASR。"""

    task = "asr"

    def __init__(self, *, name: str, config: ProviderConfig) -> None:
        self.name = name
        self.app_key = str(getattr(config, "app_key", "") or "")
        self.access_key_id = str(getattr(config, "access_key_id", "") or "")
        self.access_key_secret = resolve_secret(
            getattr(config, "access_key_secret_ref", None)
        )
        self.region = str(getattr(config, "region", "") or "cn-shanghai")
        self.timeout = float(config.timeout_s)
        self._token: str | None = None
        self._token_expire: float = 0.0
        self.capability = ProviderCapability(supports_word_timestamps=False)

    async def _get_token(self) -> str:
        if self._token and time.time() < self._token_expire - 60:
            return self._token
        if not self.access_key_id or not self.access_key_secret:
            raise ProviderCallError(
                "阿里 NLS 缺少 AccessKey",
                hint="在「设置 → 语音识别」里填写 AccessKey ID / Secret",
            )
        url = (
            f"https://nls-meta.{self.region}.aliyuncs.com/"
            f"?Action=CreateToken&Version={TOKEN_VERSION}&RegionId={self.region}"
        )

        async def _request_token() -> httpx.Response:
            headers = sign_headers(
                method="POST",
                url=url,
                action="CreateToken",
                version=TOKEN_VERSION,
                access_key_id=self.access_key_id,
                access_key_secret=self.access_key_secret,
            )
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(url, headers=headers)
            except httpx.HTTPError as exc:
                raise ProviderCallError("阿里 NLS Token 请求失败", hint=str(exc), retryable=True) from exc
            if response.status_code != 200:
                raise ProviderCallError(
                    f"阿里 NLS Token HTTP {response.status_code}",
                    hint=response.text[:300],
                    retryable=response.status_code >= 500 or response.status_code == 429,
                )
            return response

        response = await retry_call(_request_token, attempts=3, base_delay=1.0)
        payload = response.json()
        token = (payload.get("Token") or {}).get("Id")
        expire = float((payload.get("Token") or {}).get("ExpireTime") or 0)
        if not token:
            raise ProviderCallError("阿里 NLS 未返回 Token", hint=str(payload)[:300])
        self._token = str(token)
        self._token_expire = expire
        return self._token

    async def transcribe(
        self,
        audio_path: Path,
        *,
        language: str = "zh",
        progress: Callable[[float], None] | None = None,
    ) -> list[AsrSegment]:
        del language
        if not self.app_key:
            raise ProviderCallError("阿里 NLS 缺少 app_key")
        pcm = _read_pcm(audio_path)
        token = await self._get_token()
        uri = f"wss://nls-gateway-{self.region}.aliyuncs.com/ws/v1?token={token}"

        try:
            from websockets.asyncio.client import connect
        except ImportError as exc:  # pragma: no cover - 依赖缺失时给出明确提示
            raise ProviderCallError("缺少 websockets 依赖", hint="uv sync") from exc

        task_id = uuid.uuid4().hex
        segments: list[AsrSegment] = []
        try:
            async with connect(uri, max_size=None, open_timeout=self.timeout) as socket:
                await socket.send(json.dumps(_start_message(self.app_key, task_id)))
                deadline = time.monotonic() + self.timeout
                await _wait_started(socket, deadline=deadline)

                async def _recv_loop() -> None:
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise ProviderCallError("阿里 NLS 等待结果超时")
                        raw = await asyncio.wait_for(socket.recv(), timeout=remaining)
                        message = json.loads(raw)
                        header = message.get("header") or {}
                        name = header.get("name")
                        payload = message.get("payload") or {}
                        if name == "TaskFailed":
                            status = header.get("status")
                            status_text = header.get("status_text") or "未知错误"
                            raise ProviderCallError(
                                f"阿里 NLS 任务失败：{status_text}",
                                hint=f"status={status}",
                            )
                        if name == "SentenceEnd":
                            text = str(payload.get("result", "")).strip()
                            if text:
                                begin = int(payload.get("begin_time", 0))
                                end = max(begin, int(payload.get("time", begin)))
                                segments.append(AsrSegment(start_ms=begin, end_ms=end, text=text))
                        elif name == "TranscriptionCompleted":
                            break

                recv_task = asyncio.create_task(_recv_loop())
                try:
                    total = max(1, len(pcm))
                    for offset in range(0, len(pcm), CHUNK_BYTES):
                        if recv_task.done():
                            break
                        await socket.send(pcm[offset : offset + CHUNK_BYTES])
                        if progress:
                            progress(min(0.95, (offset + CHUNK_BYTES) / total))
                        await asyncio.sleep(0.02)
                    if not recv_task.done():
                        await socket.send(json.dumps(_stop_message(self.app_key, task_id)))
                    await recv_task
                except BaseException:
                    recv_task.cancel()
                    with contextlib.suppress(BaseException):
                        await recv_task
                    raise
        except ProviderCallError:
            raise
        except Exception as exc:  # WebSocket 异常类型较多，统一归一化
            raise ProviderCallError("阿里 NLS 连接失败", hint=str(exc)[:300], retryable=True) from exc
        if progress:
            progress(1.0)
        return segments


async def _wait_started(socket: Any, *, deadline: float) -> None:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProviderCallError("阿里 NLS 等待启动握手超时")
        raw = await asyncio.wait_for(socket.recv(), timeout=remaining)
        message = json.loads(raw)
        header = message.get("header") or {}
        name = header.get("name")
        if name == "TranscriptionStarted":
            return
        if name == "TaskFailed":
            status = header.get("status")
            status_text = header.get("status_text") or "启动失败"
            raise ProviderCallError(f"阿里 NLS 启动失败：{status_text}", hint=f"status={status}")


def _read_pcm(path: Path) -> bytes:
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getnchannels() != 1 or handle.getframerate() != 16000:
                raise ProviderCallError(
                    "NLS 需要 16k 单声道 WAV",
                    hint=f"实际 {handle.getframerate()}Hz / {handle.getnchannels()} 声道",
                )
            if handle.getsampwidth() != 2:
                raise ProviderCallError("NLS 需要 16-bit PCM WAV")
            return handle.readframes(handle.getnframes())
    except wave.Error as exc:
        raise ProviderCallError("音频不是合法的 WAV", hint=str(exc)) from exc


def _start_message(app_key: str, task_id: str) -> dict[str, Any]:
    return {
        "header": {
            "message_id": uuid.uuid4().hex,
            "task_id": task_id,
            "namespace": NAMESPACE,
            "name": "StartTranscription",
            "appkey": app_key,
        },
        "payload": {
            "format": "pcm",
            "sample_rate": 16000,
            "enable_intermediate_result": False,
            "enable_punctuation_prediction": True,
            "enable_inverse_text_normalization": True,
            "enable_voice_detection": True,
        },
    }


def _stop_message(app_key: str, task_id: str) -> dict[str, Any]:
    return {
        "header": {
            "message_id": uuid.uuid4().hex,
            "task_id": task_id,
            "namespace": NAMESPACE,
            "name": "StopTranscription",
            "appkey": app_key,
        },
        "payload": {},
    }


register("asr", "aliyun_nls")(AliyunNlsProvider)
