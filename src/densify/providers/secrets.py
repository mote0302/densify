"""``api_key_ref`` 解析：env / file / keyring。"""

from __future__ import annotations

import os
import re
from pathlib import Path

_INVISIBLE_CHARS = ("\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u00a0")


def strip_invisible_chars(value: str) -> str:
    """移除零宽字符、BOM 与不换行空格。"""
    for char in _INVISIBLE_CHARS:
        value = value.replace(char, "")
    return value


def _strip_matching_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1].strip()
    return value


def normalize_bearer_token(raw: str) -> str:
    """清洗 API Key：移除不可见字符、换行、外层引号及重复的 Bearer 前缀。"""
    cleaned = strip_invisible_chars(raw).replace("\r", "").replace("\n", "").strip()
    cleaned = _strip_matching_quotes(cleaned)
    cleaned = re.sub(r"^bearer\s+", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = _strip_matching_quotes(cleaned)
    return cleaned


def mask_secret(secret: str) -> str:
    """按最小暴露原则脱敏显示密钥长度与末 4 位，绝不返回完整密钥。"""
    if not secret:
        return "empty"
    if len(secret) <= 8:
        return f"len={len(secret)}"
    return f"len={len(secret)}, tail=***{secret[-4:]}"


def resolve_secret(ref: str | None) -> str:
    """按引用读取密钥；缺失时返回空字符串，由调用方决定是否报错。"""
    if not ref:
        return ""
    prefix, _, rest = ref.partition(":")
    if prefix == "env":
        return os.environ.get(rest, "")
    if prefix == "file":
        try:
            return Path(rest).expanduser().read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    if prefix == "keyring":
        try:
            import keyring

            service, _, user = rest.partition("/")
            return keyring.get_password(service, user) or ""
        except Exception:
            return ""
    return ""
