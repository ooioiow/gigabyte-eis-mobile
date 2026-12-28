#!/usr/bin/env bash
# GIGABYTE EIS Mobile-end Server (macOS / Linux one-click launcher)
set -e
cd "$(dirname "$0")"

echo "========================================================"
echo "  GIGABYTE EIS Mobile-end Server (macOS / Linux)"
echo "========================================================"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  PY="python"
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] Creating virtual environment .venv ..."
  "$PY" -m venv .venv
fi

if ! .venv/bin/python -c "import fastapi, uvicorn, docx, httpx" >/dev/null 2>&1; then
  echo "[2/3] Installing dependencies from requirements.txt ..."
  .venv/bin/python -m pip install -r requirements.txt
fi

echo "[3/3] Starting FastAPI server at http://127.0.0.1:8000"
echo "      Press Ctrl + C to stop."

(sleep 2 && (open "http://127.0.0.1:8000" 2>/dev/null || xdg-open "http://127.0.0.1:8000" 2>/dev/null || true)) &
exec .venv/bin/python -m uvicorn server:app --host 127.0.0.1 --port 8000
