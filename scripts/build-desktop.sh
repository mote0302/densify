#!/usr/bin/env bash
# 打包桌面版：macOS 生成 dist/Densify.app，Windows 生成 dist/Densify/。
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v ffmpeg >/dev/null 2>&1 && [[ ! -d vendor/ffmpeg ]]; then
  echo "警告：未找到 ffmpeg。把 ffmpeg/ffprobe 放到 vendor/ffmpeg/ 后再打包。" >&2
fi

uv run --extra desktop pyinstaller packaging/densify-desktop.spec --noconfirm
echo "完成：dist/ 目录"
