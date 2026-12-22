#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z "${DENSIFY_LLM_KEY:-}" ]]; then
  echo "DENSIFY_LLM_KEY 未设置；VLM/LLM 阶段会失败。" >&2
  echo "示例：export DENSIFY_LLM_KEY='sk-...'" >&2
fi
.venv/bin/python tools/modelctl.py start all
export PYTHONPATH=src
exec .venv/bin/python -m uvicorn densify.api.app:app --host 127.0.0.1 --port 8787
