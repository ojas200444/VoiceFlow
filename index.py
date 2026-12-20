"""Vercel entrypoint: the whole VoiceFlow backend + dashboard as one function.

Vercel builds the dashboard into ./web (see vercel.json) and loads `app` from here.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("FRONTEND_DIST", str(ROOT / "web"))

from app.main import app  # noqa: E402,F401
