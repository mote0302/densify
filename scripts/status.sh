#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/python tools/modelctl.py status
curl -s http://127.0.0.1:8787/health || true
echo
