"""pytest 全局配置。

本机沙箱对 ``mkdir(exist_ok=True)`` 有拦截（目录已存在时会报 EEXIST），
pytest 内置的 ``tmp_path`` 正好会这样建 ``pytest-of-<user>``。这里用项目内
唯一目录覆盖内置 fixture，避开沙箱与系统临时目录的权限问题。
"""

from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

import pytest

_TMP_ROOT = Path(__file__).resolve().parents[1] / ".pytest-tmp"
if not _TMP_ROOT.exists():
    _TMP_ROOT.mkdir(parents=True, exist_ok=True)

os.environ["LOGNAME"] = os.environ.get("USER", "densify")
os.environ["TMPDIR"] = str(_TMP_ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tempfile.tempdir = str(_TMP_ROOT)


@pytest.fixture
def tmp_path() -> Path:
    """每个测试一个独立目录，落在项目内，避免系统临时目录权限问题。"""
    path = _TMP_ROOT / f"case-{uuid.uuid4().hex[:12]}"
    path.mkdir()
    return path


@pytest.fixture(scope="session")
def qapp() -> Any:
    """全会话复用单个 QApplication，避免跨模块析构导致 PySide6 崩溃。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    return instance
