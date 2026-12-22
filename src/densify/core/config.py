"""配置模型与分层加载。

优先级（低 → 高）：内置默认值 → ``~/.densify/config.toml`` → ``<workspace>/densify.toml``
→ 环境变量 ``DENSIFY_<SECTION>_<KEY>``（仅标量）。

provider 配置按 name 深度合并，不整体替换；密钥只保存 ``api_key_ref``，不保存明文。
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, TypeAlias

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from densify.core.errors import ConfigError

Task: TypeAlias = Literal["asr", "ocr", "face", "vlm", "llm"]
Sampling: TypeAlias = Literal["fast", "standard", "thorough"]
PriceUnit: TypeAlias = Literal["audio_second", "image", "1k_token"]

TASKS: tuple[Task, ...] = ("asr", "ocr", "face", "vlm", "llm")
TASK_PRICE_UNITS: dict[str, PriceUnit] = {
    "asr": "audio_second",
    "ocr": "image",
    "face": "image",
    "vlm": "image",
    "llm": "1k_token",
}

_GLOBAL_CONFIG = Path("~/.densify/config.toml")
_PROJECT_CONFIG = "densify.toml"

# 环境变量只允许覆盖标量字段，避免半截 JSON/列表污染配置。
_ENV_SCALARS: dict[str, frozenset[str]] = {
    "app": frozenset({"language", "sampling", "target_chars", "budget_cny", "default_style"}),
    "selection": frozenset(TASKS),
}


class AppConfig(BaseModel):
    """应用级设置。"""

    model_config = ConfigDict(extra="forbid")

    language: str = "zh"
    sampling: Sampling = "standard"
    target_chars: int = Field(default=2000, ge=200, le=20_000)
    budget_cny: float = Field(default=8.0, gt=0)
    allowed_roots: list[str] = Field(default_factory=lambda: ["~/Movies", "~/Documents", "/Volumes"])
    default_style: str = "preset:知识科普"

    @field_validator("allowed_roots")
    @classmethod
    def _check_allowed_roots(cls, value: list[str]) -> list[str]:
        for root in value:
            if not (root.startswith("~") or Path(root).is_absolute()):
                raise ValueError(f"allowed_roots 必须是绝对路径或 ~ 开头：{root!r}")
        return value


class ProviderConfig(BaseModel):
    """单个 provider 声明；各 type 的私有字段通过 extra 保留。"""

    model_config = ConfigDict(extra="allow")

    type: str = Field(min_length=1)
    base_url: str | None = None
    model: str | None = None
    api_key_ref: str | None = None
    timeout_s: float = Field(default=120.0, gt=0)
    max_concurrency: int = Field(default=1, ge=1)
    supports_json_mode: bool = False
    supports_word_timestamps: bool = False
    enable_thinking: bool | None = None

    @field_validator("api_key_ref")
    @classmethod
    def _check_api_key_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        prefix, sep, rest = value.partition(":")
        if not sep or not rest:
            raise ValueError("api_key_ref 必须是 env:NAME / keyring:service/user / file:/abs/path")
        if prefix not in {"env", "keyring", "file"}:
            raise ValueError(f"不支持的 api_key_ref 前缀：{prefix!r}")
        if prefix == "file" and not rest.startswith(("/", "~")):
            raise ValueError("file: 引用必须是绝对路径或 ~ 开头")
        return value


class SelectionConfig(BaseModel):
    """当前选中的 provider（形如 ``asr.xiaomi``）。"""

    model_config = ConfigDict(extra="forbid")

    asr: str | None = None
    ocr: str | None = None
    face: str | None = None
    vlm: str | None = None
    llm: str | None = None


class FallbackConfig(BaseModel):
    """按 task 的降级链，元素形如 ``asr.local``。"""

    model_config = ConfigDict(extra="forbid")

    asr: list[str] = Field(default_factory=list)
    ocr: list[str] = Field(default_factory=list)
    face: list[str] = Field(default_factory=list)
    vlm: list[str] = Field(default_factory=list)
    llm: list[str] = Field(default_factory=list)


class PricingConfig(BaseModel):
    """计费单价；单位必须与 task 匹配。"""

    model_config = ConfigDict(extra="forbid")

    unit: PriceUnit
    price: float | None = Field(default=None, ge=0)
    input_price: float | None = Field(default=None, ge=0)
    output_price: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_price_fields(self) -> PricingConfig:
        if self.unit == "1k_token":
            if self.input_price is None or self.output_price is None:
                raise ValueError("unit=1k_token 需要 input_price 与 output_price")
        elif self.price is None:
            raise ValueError(f"unit={self.unit} 需要 price")
        return self


class Config(BaseModel):
    """完整配置。"""

    model_config = ConfigDict(extra="forbid")

    app: AppConfig = Field(default_factory=AppConfig)
    providers: dict[str, dict[str, ProviderConfig]] = Field(default_factory=dict)
    selection: SelectionConfig = Field(default_factory=SelectionConfig)
    fallback: FallbackConfig = Field(default_factory=FallbackConfig)
    pricing: dict[str, PricingConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_references(self) -> Config:
        for task, providers in self.providers.items():
            if task not in TASKS:
                raise ValueError(f"providers.{task} 不是合法 task（应为 {TASKS}）")
            for name in providers:
                if not name or "." in name:
                    raise ValueError(f"providers.{task} 的 name 不能为空或包含 '.'：{name!r}")

        for task in TASKS:
            selected = getattr(self.selection, task)
            if selected is not None:
                self._require_provider(selected, task=task)

            for ref in getattr(self.fallback, task):
                self._require_provider(ref, task=task)
                if ref == selected:
                    raise ValueError(f"fallback.{task} 不得包含选中的 provider 自己：{ref}")

        for key, pricing in self.pricing.items():
            task, _, name = key.partition(".")
            if task not in TASKS or not name:
                raise ValueError(f"pricing.{key} 必须形如 '<task>.<name>'")
            expected = TASK_PRICE_UNITS[task]
            if pricing.unit != expected:
                raise ValueError(f"pricing.{key}.unit 应为 {expected!r}，实际 {pricing.unit!r}")
        return self

    def _require_provider(self, ref: str, *, task: str) -> ProviderConfig:
        ref_task, _, name = ref.partition(".")
        if ref_task != task or not name:
            raise ValueError(f"provider 引用 {ref!r} 与 task {task!r} 不匹配")
        providers = self.providers.get(task, {})
        if name not in providers:
            raise ValueError(f"引用的 provider 不存在：{ref}")
        return providers[name]

    def provider(self, task: Task, name: str) -> ProviderConfig:
        """取指定 task 下的 provider 配置，不存在则抛 ConfigError。"""
        try:
            return self.providers[task][name]
        except KeyError as exc:
            raise ConfigError(f"provider 未配置：{task}.{name}") from exc

    def selected(self, task: Task) -> tuple[str, ProviderConfig] | None:
        """取当前选中的 provider；未选择时返回 None。"""
        ref = getattr(self.selection, task)
        if ref is None:
            return None
        _, _, name = ref.partition(".")
        return name, self.provider(task, name)


def _deep_merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """递归合并字典；标量与列表由 override 整体替换。"""
    result = dict(base)
    for key, value in override.items():
        current = result.get(key)
        if isinstance(current, dict) and isinstance(value, Mapping):
            result[key] = _deep_merge(current, value)
        else:
            result[key] = value
    return result


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"TOML 解析失败：{path}", hint=str(exc)) from exc
    except OSError as exc:
        raise ConfigError(f"读取配置失败：{path}", hint=str(exc)) from exc
    return data


def _env_overrides(env: Mapping[str, str]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    for key, value in env.items():
        if not key.startswith("DENSIFY_"):
            continue
        section, _, field_name = key.removeprefix("DENSIFY_").lower().partition("_")
        allowed = _ENV_SCALARS.get(section)
        if allowed is None or field_name not in allowed:
            continue
        overrides.setdefault(section, {})[field_name] = value
    return overrides


def _format_validation_error(exc: ValidationError, source: Path | str) -> ConfigError:
    lines: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"])
        lines.append(f"{location}: {error['msg']}")
    return ConfigError(f"配置校验失败（{source}）", hint="；".join(lines))


def load_config(
    project_root: Path | None = None,
    *,
    global_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Config:
    """按优先级加载并校验配置。

    Args:
        project_root: 若提供，读取其下的 ``densify.toml``。
        global_path: 全局配置路径，默认 ``~/.densify/config.toml``。
        env: 环境变量映射，默认 ``os.environ``。
    """
    merged: dict[str, Any] = {}
    global_file = (global_path or _GLOBAL_CONFIG).expanduser()
    merged = _deep_merge(merged, _read_toml(global_file))

    if project_root is not None:
        project_file = project_root.expanduser() / _PROJECT_CONFIG
        merged = _deep_merge(merged, _read_toml(project_file))

    merged = _deep_merge(merged, _env_overrides(env if env is not None else os.environ))

    try:
        return Config.model_validate(merged)
    except ValidationError as exc:
        source = project_root or global_file
        raise _format_validation_error(exc, source) from exc
