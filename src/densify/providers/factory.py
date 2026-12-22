"""provider type 注册表与构造入口。

主动调用制：配置声明 type，工厂按 type 构造实例；没有运行期注册、心跳或能力发现。
M0 只提供注册表骨架，具体实现由 M1/M2 通过 ``@register`` 挂入。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from densify.core.config import TASKS, Config, ProviderConfig, Task
from densify.core.errors import ProviderNotConfigured, ProviderTypeUnknown
from densify.providers.base import Provider

_FACTORIES: dict[str, dict[str, Callable[..., Any]]] = {task: {} for task in TASKS}


def register(task: Task, type_name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """把 provider 实现类注册到某个 task 下。

    Args:
        task: ``asr`` / ``ocr`` / ``vlm`` / ``llm``。
        type_name: 配置里 ``type`` 的取值，如 ``openai_audio``。
    """

    def decorator(cls: Callable[..., Any]) -> Callable[..., Any]:
        existing = _FACTORIES[task].get(type_name)
        if existing is not None and existing is not cls:
            raise ProviderTypeUnknown(
                f"provider type 重复注册：{task}.{type_name}",
                hint=f"已存在 {existing!r}",
            )
        _FACTORIES[task][type_name] = cls
        return cls

    return decorator


def known_types() -> dict[str, tuple[str, ...]]:
    """返回已实现的 type 清单，供 ``densify providers list`` 使用。"""
    return {task: tuple(sorted(types)) for task, types in _FACTORIES.items()}


def build(task: Task, name: str, config: ProviderConfig) -> Provider:
    """按配置构造 provider 实例。

    Raises:
        ProviderTypeUnknown: 配置的 ``type`` 尚未实现。
    """
    factory = _FACTORIES[task].get(config.type)
    if factory is None:
        raise ProviderTypeUnknown(
            f"provider type 未实现：{config.type}",
            hint=f"{task} 已实现类型：{', '.join(sorted(_FACTORIES[task])) or '（无）'}",
        )
    return factory(name=name, config=config)


def build_selected(config: Config, task: Task) -> Provider | None:
    """构造 ``selection`` 中选中的 provider；未选择时返回 None。"""
    selected = config.selected(task)
    if selected is None:
        return None
    name, provider_config = selected
    return build(task, name, provider_config)


def require_selected(config: Config, task: Task) -> Provider:
    """构造选中的 provider；未选择则抛 ConfigError。"""
    provider = build_selected(config, task)
    if provider is None:
        raise ProviderNotConfigured(
            f"未选择 {task} provider",
            hint=f'在配置的 [selection] 中设置 {task} = "{task}.<name>"',
        )
    return provider


# 导入即注册内置 provider。
from densify.providers import infer_json as _infer_json  # noqa: E402,F401
from densify.providers import openai_chat as _openai_chat  # noqa: E402,F401
from densify.providers.asr import aliyun_nls as _aliyun_nls  # noqa: E402,F401
from densify.providers.asr import openai_chat_asr as _openai_chat_asr  # noqa: E402,F401
from densify.providers.asr import xiaomi_audio as _xiaomi_audio  # noqa: E402,F401
from densify.providers.ocr import aliyun_ocr as _aliyun_ocr  # noqa: E402,F401
from densify.providers.ocr import rapidocr_local as _rapidocr_local  # noqa: E402,F401
