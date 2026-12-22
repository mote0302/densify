"""OpenAI 兼容 Chat Completions provider（VLM / LLM）。"""

from __future__ import annotations

import base64
import re
from typing import Any

import httpx
from pydantic import ValidationError

from densify.core.config import ProviderConfig
from densify.core.errors import ProviderCallError
from densify.providers.base import ModelT, ProviderCapability, VisionContext, VisionObservation
from densify.providers.factory import register
from densify.providers.http_utils import (
    format_http_error_hint,
    format_httpx_exception_hint,
    resolve_openai_endpoint,
)
from densify.providers.retry import retry_call
from densify.providers.secrets import normalize_bearer_token, resolve_secret


def _extract_json(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return text[start : end + 1]
    return text


def _is_qwen_thinking_model(model: str) -> bool:
    normalized = model.strip().lower().rsplit("/", 1)[-1]
    return normalized.startswith(("qwen3", "qwen-3"))


class OpenAICompatibleProvider:
    """一个 provider 实例同时覆盖 vlm/llm，按 task 分流。"""

    def __init__(self, *, name: str, config: ProviderConfig, task: str) -> None:
        if not config.base_url or not config.base_url.strip():
            raise ProviderCallError("openai_chat provider 缺少 base_url")
        self.name = name
        self.task = task
        self.base_url = config.base_url.strip().rstrip("/")
        self.endpoint = resolve_openai_endpoint(config.base_url, "/chat/completions")
        self.model = config.model or "qwen3.8-flash"
        self.api_key = normalize_bearer_token(resolve_secret(config.api_key_ref))
        self.timeout = float(config.timeout_s)
        self.supports_json_mode = bool(config.supports_json_mode)
        self.enable_thinking: bool | None = config.enable_thinking
        self._disable_thinking: bool = (self.enable_thinking is False) or (
            self.enable_thinking is None and _is_qwen_thinking_model(self.model)
        )
        self._thinking_param_supported = True
        self.capability = ProviderCapability(supports_json_mode=self.supports_json_mode)

    async def _chat(self, messages: list[dict[str, Any]], temperature: float) -> str:
        if not self.api_key:
            raise ProviderCallError(
                "LLM API key 未配置",
                hint="设置 api_key_ref 指向有效密钥，或在桌面「设置」填写 API Key",
            )
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if self.supports_json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self._disable_thinking and self._thinking_param_supported:
            payload["enable_thinking"] = False

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        async def _send(body_payload: dict[str, Any]) -> httpx.Response:
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    return await client.post(
                        self.endpoint,
                        headers=headers,
                        json=body_payload,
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
                        f"LLM 请求超时（>{int(self.timeout)}s）",
                        hint=hint,
                        retryable=True,
                    ) from exc
                raise ProviderCallError(
                    f"LLM 服务不可达（{type(exc).__name__}）",
                    hint=hint,
                    retryable=True,
                ) from exc

        async def _post() -> httpx.Response:
            response = await _send(payload)
            if (
                response.status_code == 400
                and "enable_thinking" in payload
                and "enable_thinking" in response.text
            ):
                self._thinking_param_supported = False
                fallback_payload = {k: v for k, v in payload.items() if k != "enable_thinking"}
                response = await _send(fallback_payload)
            if response.status_code != 200:
                raise ProviderCallError(
                    f"LLM HTTP {response.status_code}",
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
        try:
            body = response.json()
            return str(body["choices"][0]["message"]["content"]).strip()
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderCallError("LLM 响应缺少 choices[0].message.content", retryable=True) from exc

    async def observe(self, image: bytes, *, context: VisionContext) -> VisionObservation:
        """观察单帧并在 JSON Schema 校验失败时自动修复重试一次。"""
        data_uri = "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")
        system = (
            "你是视频画面记录员。只描述画面中可见的事实，不推测身份、动机或地点。"
            "输出严格 JSON，字段：description(中文一句话)、subjects(数组)、actions(数组)、"
            "objects(数组)、visible_text(数组，只抄字面文字)、shot_type(字符串)、"
            "quality(clear|blurry|dark|transition)、importance(0-1)。"
        )
        user: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"时间 {context.pts_ms}ms，场景 {context.scene_index}。"
                    f"上一帧：{context.prev_description or '无'}。请输出 JSON。"
                ),
            },
            {"type": "image_url", "image_url": {"url": data_uri}},
        ]
        content = await self._chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.2,
        )
        try:
            return VisionObservation.model_validate_json(_extract_json(content))
        except (ValidationError, ValueError) as exc:
            repair = await self._chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "你只输出符合 VisionObservation 的合法 JSON（description/subjects/actions/"
                            "objects/visible_text/shot_type/quality/importance），不要解释。"
                        ),
                    },
                    {"role": "user", "content": f"原输出：{content}\n校验错误：{exc}\n请修复并只输出 JSON。"},
                ],
                temperature=0.0,
            )
            try:
                return VisionObservation.model_validate_json(_extract_json(repair))
            except (ValidationError, ValueError) as exc2:
                raise ProviderCallError(
                    "VLM 输出不符合 schema（已修复一次）",
                    hint=f"{exc2}; raw={content[:300]}",
                    retryable=False,
                ) from exc2

    async def complete_json(
        self, *, system: str, user: str, schema: type[ModelT], temperature: float = 0.2
    ) -> ModelT:
        """请求结构化 JSON 输出，解析或校验失败时自动修复重试一次。"""
        content = await self._chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=temperature,
        )
        try:
            return schema.model_validate_json(_extract_json(content))
        except (ValidationError, ValueError) as exc:
            repair = await self._chat(
                [
                    {"role": "system", "content": "你只输出符合给定 JSON Schema 的 JSON，不要解释。"},
                    {"role": "user", "content": f"原输出：{content}\n校验错误：{exc}\n请修复并只输出 JSON。"},
                ],
                temperature=0.0,
            )
            try:
                return schema.model_validate_json(_extract_json(repair))
            except (ValidationError, ValueError) as exc2:
                raise ProviderCallError(
                    "LLM 输出不符合 schema（已修复一次）",
                    hint=f"{exc2}; raw={content[:300]}",
                    retryable=False,
                ) from exc2


@register("vlm", "openai_chat")
class OpenAIVlm(OpenAICompatibleProvider):
    def __init__(self, *, name: str, config: ProviderConfig) -> None:
        super().__init__(name=name, config=config, task="vlm")


@register("llm", "openai_chat")
class OpenAILlm(OpenAICompatibleProvider):
    def __init__(self, *, name: str, config: ProviderConfig) -> None:
        super().__init__(name=name, config=config, task="llm")
