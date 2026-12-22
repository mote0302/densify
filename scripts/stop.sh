#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/python tools/modelctl.py stop all
PID=$(lsof -tiTCP:8787 -sTCP:LISTEN 2>/dev/null || true)
if [[ -n "${PID}" ]]; then
  kill "$PID" || true
fi
echo "stopped"
