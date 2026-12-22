"""OpenAI 兼容 HTTP 端点拼接与安全诊断辅助。"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit
from urllib.request import getproxies

import httpx

from densify.providers.secrets import mask_secret, strip_invisible_chars


def resolve_openai_endpoint(base_url: str, suffix: str) -> str:
    """规范化 OpenAI 兼容 URL，避免重复拼接接口后缀。"""
    cleaned = strip_invisible_chars(base_url).strip().rstrip("/")
    normalized_suffix = suffix if suffix.startswith("/") else f"/{suffix}"
    if cleaned.endswith(normalized_suffix):
        return cleaned
    return f"{cleaned}{normalized_suffix}"


def _sanitize_proxy_url(url: str) -> str:
    """移除代理 URL 中的账号密码，防止凭据进入错误提示。"""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    if "@" not in parsed.netloc:
        return url
    _, _, hostport = parsed.netloc.rpartition("@")
    return urlunsplit((parsed.scheme, hostport, parsed.path, parsed.query, parsed.fragment))


def _format_proxy_part() -> str | None:
    proxies = getproxies()
    if not proxies:
        return None
    proxy_desc = ", ".join(f"{k}={_sanitize_proxy_url(v)}" for k, v in sorted(proxies.items()))
    return f"proxy={proxy_desc}"


def format_httpx_exception_hint(
    *,
    endpoint: str,
    model: str | None,
    timeout_s: float,
    exc: httpx.HTTPError,
) -> str:
    """构造 httpx 网络或超时异常的脱敏诊断摘要，避免空消息遮蔽真实原因。"""
    timeout_str = str(int(timeout_s)) if timeout_s.is_integer() else f"{timeout_s:g}"
    parts: list[str] = [f"POST {endpoint}"]
    if model:
        parts.append(f"model={model}")
    parts.append(f"timeout={timeout_str}s")

    detail = str(exc).strip()
    err_desc = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    parts.append(f"error={err_desc}")

    proxy_part = _format_proxy_part()
    if proxy_part:
        parts.append(proxy_part)
    return " | ".join(parts)


def format_http_error_hint(
    *,
    endpoint: str,
    model: str | None,
    api_key: str,
    response: httpx.Response,
) -> str:
    """构造非 200 HTTP 响应的脱敏诊断摘要，便于排查 401 等鉴权失败。"""
    parts: list[str] = [f"POST {endpoint}"]
    if model:
        parts.append(f"model={model}")
    parts.append(f"key=({mask_secret(api_key)})")

    location = response.headers.get("location")
    if location:
        parts.append(f"location={location}")

    www_auth = response.headers.get("www-authenticate")
    if www_auth:
        parts.append(f"www-authenticate={www_auth}")

    proxy_part = _format_proxy_part()
    if proxy_part:
        parts.append(proxy_part)

    body = response.text.strip()[:500]
    if body:
        parts.append(f"body={body}")
    return " | ".join(parts)
