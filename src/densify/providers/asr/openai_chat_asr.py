"""千问非实时语音转写（支持 DashScope 原生 ``multimodal-generation`` 与 OpenAI 兼容 ``chat/completions``）。

根据配置模型与地址自动匹配协议：
- ``qwen-audio-3.1-asr-flash`` 等 ``qwen-audio-*``：``POST .../api/v1/services/aigc/multimodal-generation/generation``；
- ``qwen3-asr-flash``：``POST .../compatible-mode/v1/chat/completions``；
均通过 ``input_audio`` 传递 ``data:audio/wav;base64,...``，长音频按短窗切片以提供时间区间。
"""

from __future__ import annotations

import base64
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from densify.core.config import ProviderConfig
from densify.core.errors import ProviderCallError
from densify.media.audio import split_audio_chunks
from densify.providers.base import AsrSegment, ProviderCapability
from densify.providers.factory import register
from densify.providers.http_utils import (
    format_http_error_hint,
    format_httpx_exception_hint,
    resolve_openai_endpoint,
)
from densify.providers.retry import retry_call
from densify.providers.secrets import (
    normalize_bearer_token,
    resolve_secret,
    strip_invisible_chars,
)

_DASHSCOPE_MM_SUFFIX = "/services/aigc/multimodal-generation/generation"
_DASHSCOPE_FULL_SUFFIX = "/api/v1/services/aigc/multimodal-generation/generation"
_COMPAT_STRIP_SUFFIXES = (
    "/compatible-mode/v1/chat/completions",
    "/compatible-mode/v1",
    "/v1/chat/completions",
    "/v1",
)


def _use_dashscope_native(model: str, base_url: str) -> bool:
    lower_model = model.strip().lower()
    lower_url = strip_invisible_chars(base_url).strip().rstrip("/").lower()
    return (
        lower_model.startswith("qwen-audio-")
        or _DASHSCOPE_MM_SUFFIX in lower_url
        or lower_url.endswith("/api/v1")
    )


def _resolve_dashscope_multimodal_endpoint(base_url: str) -> str:
    """将兼容/根地址规范化为 DashScope 原生多模态语音识别端点。"""
    cleaned = strip_invisible_chars(base_url).strip().rstrip("/")
    if cleaned.endswith(_DASHSCOPE_MM_SUFFIX):
        return cleaned
    if cleaned.endswith("/api/v1"):
        return f"{cleaned}{_DASHSCOPE_MM_SUFFIX}"
    for suffix in _COMPAT_STRIP_SUFFIXES:
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
            break
    return f"{cleaned}{_DASHSCOPE_FULL_SUFFIX}"


def _wav_duration_ms(path: Path) -> int:
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.getnframes()
            if rate <= 0:
                raise ProviderCallError("WAV 采样率无效")
            return max(1, round(frames * 1000.0 / rate))
    except wave.Error as exc:
        raise ProviderCallError("音频不是合法的 WAV", hint=str(exc)) from exc


def _normalize_content_value(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
        return "".join(parts).strip()
    return str(content).strip() if content is not None else ""


def _extract_content(payload: dict[str, Any]) -> str:
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ProviderCallError("ASR 响应缺少 choices[0].message.content", retryable=True) from exc
    return _normalize_content_value(content)


def _extract_dashscope_content(payload: dict[str, Any]) -> str:
    output = payload.get("output")
    if not isinstance(output, dict):
        raise ProviderCallError("千问 ASR 响应缺少 output.text", retryable=True)
    if output.get("text") is not None:
        return str(output["text"]).strip()
    choices = output.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            message = first.get("message")
            if isinstance(message, dict) and "content" in message:
                return _normalize_content_value(message["content"])
    if "text" in output:
        return ""
    raise ProviderCallError("千问 ASR 响应缺少 output.text", retryable=True)


def _is_no_speech_response(response: httpx.Response) -> bool:
    """判断 400 是否由无人声/静音切片（ASR_RESPONSE_HAVE_NO_WORDS）引起。"""
    return "ASR_RESPONSE_HAVE_NO_WORDS" in response.text


class OpenAIChatAsrProvider:
    """千问非实时语音识别（自动适配 DashScope 原生多模态或 OpenAI Chat 音频）。"""

    task = "asr"

    def __init__(self, *, name: str, config: ProviderConfig) -> None:
        if not config.base_url or not config.base_url.strip():
            raise ProviderCallError("openai_chat_asr 缺少 base_url")
        self.name = name
        self.base_url = config.base_url.strip().rstrip("/")
        self.model = config.model or "qwen-audio-3.1-asr-flash"
        self.protocol = (
            "dashscope_multimodal"
            if _use_dashscope_native(self.model, self.base_url)
            else "openai_chat"
        )
        self.endpoint = (
            _resolve_dashscope_multimodal_endpoint(config.base_url)
            if self.protocol == "dashscope_multimodal"
            else resolve_openai_endpoint(config.base_url, "/chat/completions")
        )
        self.timeout = float(config.timeout_s)
        self.api_key = normalize_bearer_token(resolve_secret(config.api_key_ref))
        chunk_raw = getattr(config, "chunk_seconds", 30)
        self.chunk_seconds = max(5, int(chunk_raw or 30))
        self.capability = ProviderCapability(
            max_input_seconds=self.chunk_seconds,
            supports_word_timestamps=False,
        )

    async def _send_request(
        self,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)

        async def _post() -> httpx.Response:
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(
                        self.endpoint,
                        headers=headers,
                        json=payload,
                    )
            except httpx.HTTPError as exc:
                hint = format_httpx_exception_hint(
                    endpoint=self.endpoint,
                    model=self.model,
                    timeout_s=self.timeout,
                    exc=exc,
                )
                if isinstance(exc, httpx.TimeoutException):
                    raise ProviderCallError(
                        f"千问 ASR 请求超时（>{int(self.timeout)}s）",
                        hint=hint,
                        retryable=True,
                    ) from exc
                raise ProviderCallError(
                    f"千问 ASR 请求失败（{type(exc).__name__}）",
                    hint=hint,
                    retryable=True,
                ) from exc
            if response.status_code >= 500 or response.status_code == 429:
                raise ProviderCallError(
                    f"千问 ASR HTTP {response.status_code}",
                    hint=format_http_error_hint(
                        endpoint=self.endpoint,
                        model=self.model,
                        api_key=self.api_key,
                        response=response,
                    ),
                    retryable=True,
                )
            return response

        return await retry_call(_post, attempts=3, base_delay=1.0)

    async def _transcribe_chunk(self, chunk_path: Path, *, language: str) -> str:
        b64 = base64.b64encode(chunk_path.read_bytes()).decode("ascii")
        data_uri = f"data:audio/wav;base64,{b64}"
        if self.protocol == "dashscope_multimodal":
            payload: dict[str, Any] = {
                "model": self.model,
                "input": {
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_audio",
                                    "input_audio": {"data": data_uri},
                                }
                            ],
                        }
                    ]
                },
                "parameters": {
                    "format": "wav",
                    "sample_rate": "16000",
                },
            }
            response = await self._send_request(
                payload,
                extra_headers={"X-DashScope-SSE": "disable"},
            )
            if response.status_code == 400 and _is_no_speech_response(response):
                return ""
            if response.status_code != 200:
                raise ProviderCallError(
                    f"千问 ASR HTTP {response.status_code}",
                    hint=format_http_error_hint(
                        endpoint=self.endpoint,
                        model=self.model,
                        api_key=self.api_key,
                        response=response,
                    ),
                )
            return _extract_dashscope_content(response.json())

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": data_uri},
                        }
                    ],
                }
            ],
            "asr_options": {"language": language, "enable_itn": True},
            "stream": False,
        }
        response = await self._send_request(payload)
        if response.status_code == 400 and "asr_options" in response.text:
            fallback_payload = {k: v for k, v in payload.items() if k != "asr_options"}
            response = await self._send_request(fallback_payload)

        if response.status_code == 400 and _is_no_speech_response(response):
            return ""
        if response.status_code != 200:
            raise ProviderCallError(
                f"千问 ASR HTTP {response.status_code}",
                hint=format_http_error_hint(
                    endpoint=self.endpoint,
                    model=self.model,
                    api_key=self.api_key,
                    response=response,
                ),
            )
        return _extract_content(response.json())

    async def transcribe(
        self,
        audio_path: Path,
        *,
        language: str = "zh",
        progress: Callable[[float], None] | None = None,
    ) -> list[AsrSegment]:
        """转写音频文件；超出 ``chunk_seconds`` 时自动切片并附带分段起止时间。"""
        if not self.api_key:
            raise ProviderCallError(
                "千问 ASR 缺少 API Key",
                hint="在「设置 → 语音识别」里填写 API Key，或点击复用文本模型 Key",
            )

        total_ms = _wav_duration_ms(audio_path)
        if total_ms <= self.chunk_seconds * 1000:
            text = await self._transcribe_chunk(audio_path, language=language)
            if progress:
                progress(1.0)
            return [AsrSegment(start_ms=0, end_ms=total_ms, text=text)] if text else []

        segments: list[AsrSegment] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            chunks = split_audio_chunks(
                audio_path,
                Path(tmpdir),
                max_chunk_s=self.chunk_seconds,
                overlap_ms=300,
            )
            total = max(1, len(chunks))
            for idx, (chunk_path, offset_ms) in enumerate(chunks, start=1):
                chunk_dur = _wav_duration_ms(chunk_path)
                text = await self._transcribe_chunk(chunk_path, language=language)
                if text:
                    segments.append(
                        AsrSegment(
                            start_ms=offset_ms,
                            end_ms=offset_ms + chunk_dur,
                            text=text,
                        )
                    )
                if progress:
                    progress(idx / total)
        return segments


register("asr", "openai_chat_asr")(OpenAIChatAsrProvider)
register("asr", "qwen_asr")(OpenAIChatAsrProvider)
