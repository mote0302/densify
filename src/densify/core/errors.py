"""Densify 统一异常与错误码。"""

from __future__ import annotations


class DensifyError(Exception):
    """所有可预期错误的基类：带稳定错误码与可选修复提示。"""

    code = "DENSIFY_ERROR"

    def __init__(self, message: str, *, hint: str | None = None, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        if self.hint:
            return f"{self.code}: {self.message}\n  hint: {self.hint}"
        return f"{self.code}: {self.message}"


class MediaError(DensifyError):
    """媒体不可读、格式不支持或 ffmpeg/ffprobe 缺失。"""

    code = "UNSUPPORTED_MEDIA"


class ConfigError(DensifyError):
    """配置缺失、格式错误或引用不合法。"""

    code = "CONFIG_INVALID"


class ProviderTypeUnknown(DensifyError):
    """配置里声明了尚未实现的 provider type。"""

    code = "PROVIDER_TYPE_UNKNOWN"


class ProviderNotConfigured(DensifyError):
    """按名称取 provider 时配置不存在。"""

    code = "PROVIDER_NOT_CONFIGURED"


class ProviderCallError(DensifyError):
    """provider 调用失败（网络/HTTP/输出不合法）。"""

    code = "PROVIDER_ERROR"

    def __init__(self, message: str, *, hint: str | None = None, retryable: bool = False) -> None:
        super().__init__(message, hint=hint)
        self.retryable = retryable
