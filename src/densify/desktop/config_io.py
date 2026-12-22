"""桌面端配置：``~/.densify/config.toml`` 与 0600 密钥文件。"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

import tomli_w

from densify.core.config import Config, load_config

HOME = Path.home() / ".densify"
CONFIG_PATH = HOME / "config.toml"
SECRETS_DIR = HOME / "secrets"

DEFAULT_CONFIG: dict[str, Any] = {
    "app": {
        "language": "zh",
        "sampling": "standard",
        "target_chars": 2000,
    },
    "providers": {
        "vlm": {
            "default": {
                "type": "openai_chat",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "model": "qwen3.8-flash",
                "api_key_ref": f"file:{SECRETS_DIR / 'llm'}",
            }
        },
        "llm": {
            "default": {
                "type": "openai_chat",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "model": "qwen3.8-flash",
                "api_key_ref": f"file:{SECRETS_DIR / 'llm'}",
            }
        },
    },
    "selection": {
        "vlm": "vlm.default",
        "llm": "llm.default",
    },
}


def read_raw() -> dict[str, Any]:
    """读取原始 TOML；文件不存在或损坏时返回空字典。"""
    try:
        return tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, tomllib.TOMLDecodeError, OSError):
        return {}


def save_raw(data: dict[str, Any]) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(tomli_w.dumps(data), encoding="utf-8")


def ensure_default() -> None:
    """首次启动时写入默认配置，不覆盖已有文件。"""
    if not CONFIG_PATH.exists():
        save_raw(DEFAULT_CONFIG)


def load() -> Config:
    ensure_default()
    return load_config(global_path=CONFIG_PATH)


def write_secret(name: str, value: str) -> Path:
    """写 0600 密钥文件，返回路径。"""
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    path = SECRETS_DIR / name
    path.write_text(value.strip(), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def read_secret(name: str) -> str:
    try:
        return (SECRETS_DIR / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def secret_ref(name: str) -> str:
    return f"file:{SECRETS_DIR / name}"
