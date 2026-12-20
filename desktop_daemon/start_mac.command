#!/bin/bash
# Double-click to start VoiceFlow on macOS. First run installs everything.
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "First run: setting up (takes a minute)…"
  python3 -m venv .venv && ./.venv/bin/pip install -q -r requirements.txt || exit 1
fi
exec ./.venv/bin/python listener.py
