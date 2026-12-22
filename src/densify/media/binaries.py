"""ffmpeg / ffprobe 可执行文件定位（支持 PyInstaller 解包目录与本地 vendor）。"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Literal


def _candidate_names(name: str) -> tuple[str, ...]:
    if sys.platform == "win32":
        return (f"{name}.exe", name)
    return (name, f"{name}.exe")


def find_binary(name: Literal["ffmpeg", "ffprobe"]) -> str | None:
    """按优先级查找 ffmpeg/ffprobe 路径：PyInstaller 包内 → vendor/ffmpeg → 系统 PATH。"""
    candidates = _candidate_names(name)
    search_dirs: list[Path] = []

    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        search_dirs.append(Path(meipass) / "ffmpeg")

    repo_vendor = Path(__file__).resolve().parents[3] / "vendor" / "ffmpeg"
    search_dirs.append(repo_vendor)

    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for candidate in candidates:
            target = directory / candidate
            if target.is_file():
                return str(target)

    return shutil.which(name)
