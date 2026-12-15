#!/usr/bin/env bash
# Linux / macOS 启动
cd "$(dirname "$0")"
echo "[memory-core] starting on http://127.0.0.1:8765 ..."
python -m uvicorn main:app --host 127.0.0.1 --port 8765
