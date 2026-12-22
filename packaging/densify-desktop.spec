# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：Mac .app / Windows .exe。

用法：
    uv run --extra desktop pyinstaller packaging/densify-desktop.spec --noconfirm

ffmpeg/ffprobe：
    放到仓库根目录 vendor/ffmpeg/ 下（或系统 PATH），spec 会自动收进包。
"""

from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

root = Path(SPECPATH).parent  # noqa: F821 - SPECPATH 由 PyInstaller 注入
src = root / "src"

datas = collect_data_files("rapidocr")
vendor_ffmpeg = root / "vendor" / "ffmpeg"
if vendor_ffmpeg.is_dir():
    datas.append((str(vendor_ffmpeg), "ffmpeg"))

hiddenimports = collect_submodules("densify") + [
    "onnxruntime",
    "rapidocr",
]

a = Analysis(
    [str(src / "densify" / "desktop" / "main.py")],
    pathex=[str(src)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Densify",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Densify",
)

if sys.platform == "darwin":  # noqa: F821 - sys 由 PyInstaller 注入
    app = BUNDLE(
        coll,
        name="Densify.app",
        icon=None,
        bundle_identifier="local.densify.desktop",
    )
