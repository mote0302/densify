"""原子文件与目录写入工具，防止中断留下半截产物。"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """先写同目录临时文件再 ``os.replace`` 原子替换目标文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding=encoding)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    """以 UTF-8 格式化 JSON 原子落盘。"""
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def atomic_replace_dir(tmp_dir: Path, target_dir: Path) -> None:
    """用已写完的 ``tmp_dir`` 原子替换 ``target_dir``。"""
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    if not target_dir.exists():
        os.replace(tmp_dir, target_dir)
        return

    backup = target_dir.with_name(f".{target_dir.name}.bak-{uuid4().hex[:8]}")
    os.replace(target_dir, backup)
    try:
        os.replace(tmp_dir, target_dir)
    except BaseException:
        if not target_dir.exists() and backup.exists():
            os.replace(backup, target_dir)
        raise
    shutil.rmtree(backup, ignore_errors=True)
