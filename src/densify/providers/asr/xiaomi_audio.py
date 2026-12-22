"""小米推理服务 ASR：OpenAI Audio Transcriptions 兼容。

请求：``POST {base_url}/audio/transcriptions``，multipart 上传 WAV。
要求返回 ``response_format=verbose_json`` 的 ``segments``；缺少 segments 字段时显式失败，
不伪造分段。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx

from densify.core.config import ProviderConfig
from densify.core.errors import ProviderCallError
from densify.providers.base import AsrSegment, ProviderCapability
from densify.providers.factory import register
from densify.providers.http_utils import (
    format_http_error_hint,
    format_httpx_exception_hint,
    resolve_openai_endpoint,
)
from densify.providers.retry import retry_call
from densify.providers.secrets import normalize_bearer_token, resolve_secret


class XiaomiAudioProvider:
    """小米（或任何 OpenAI 兼容）语音转写。"""

    task = "asr"

    def __init__(self, *, name: str, config: ProviderConfig) -> None:
        if not config.base_url or not config.base_url.strip():
            raise ProviderCallError("xiaomi_audio 缺少 base_url")
        self.name = name
        self.base_url = config.base_url.strip().rstrip("/")
        self.endpoint = resolve_openai_endpoint(config.base_url, "/audio/transcriptions")
        self.model = config.model or "whisper-large-v3"
        self.timeout = float(config.timeout_s)
        self.api_key = normalize_bearer_token(resolve_secret(config.api_key_ref))
        self.capability = ProviderCapability(
            supports_word_timestamps=bool(config.supports_word_timestamps)
        )

    async def transcribe(
        self,
        audio_path: Path,
        *,
        language: str = "zh",
        progress: Callable[[float], None] | None = None,
    ) -> list[AsrSegment]:
        if not self.api_key:
            raise ProviderCallError(
                "小米 ASR 缺少 API Key",
                hint="在「设置 → 语音识别」里填写，或把 api_key_ref 指向有效的 env/file/keyring",
            )
        audio_bytes = audio_path.read_bytes()

        async def _post() -> httpx.Response:
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(
                        self.endpoint,
                        headers={
                            "Authorization": f"Bearer {self.api_key}",
                            "Accept": "application/json",
                        },
                        files={"file": (audio_path.name, audio_bytes, "audio/wav")},
                        data={
                            "model": self.model,
                            "language": language,
                            "response_format": "verbose_json",
                        },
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
                        f"小米 ASR 请求超时（>{int(self.timeout)}s）",
                        hint=hint,
                        retryable=True,
                    ) from exc
                raise ProviderCallError(
                    f"小米 ASR 请求失败（{type(exc).__name__}）",
                    hint=hint,
                    retryable=True,
                ) from exc
            if response.status_code != 200:
                raise ProviderCallError(
                    f"小米 ASR HTTP {response.status_code}",
                    hint=format_http_error_hint(
                        endpoint=self.endpoint,
                        model=self.model,
                        api_key=self.api_key,
                        response=response,
                    ),
                    retryable=response.status_code >= 500 or response.status_code == 429,
                )
            return response

        response = await retry_call(_post, attempts=3, base_delay=1.0)
        payload = response.json()
        segments = payload.get("segments")
        if not isinstance(segments, list):
            raise ProviderCallError(
                "小米 ASR 未返回时间戳分段",
                hint="确认服务支持 response_format=verbose_json 并返回 segments",
            )
        result: list[AsrSegment] = []
        for item in segments:
            start = item.get("start")
            end = item.get("end")
            text = str(item.get("text", "")).strip()
            if start is None or end is None or not text:
                continue
            result.append(
                AsrSegment(
                    start_ms=int(float(start) * 1000),
                    end_ms=int(float(end) * 1000),
                    text=text,
                )
            )
        if progress:
            progress(1.0)
        return result


register("asr", "xiaomi_audio")(XiaomiAudioProvider)
register("asr", "openai_audio")(XiaomiAudioProvider)
