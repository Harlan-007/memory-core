@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [memory-core] starting on http://127.0.0.1:8765 ...
python -m uvicorn main:app --host 127.0.0.1 --port 8765
