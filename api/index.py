"""Vercel Python Serverless 入口點，匯出 FastAPI app 實例。"""

import sys
from pathlib import Path

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from server import app  # noqa: E402, F401
