@echo off
REM Double-click to start VoiceFlow on Windows. First run installs everything.
cd /d "%~dp0"
if not exist .venv (
  echo First run: setting up, this takes a minute...
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\pip install -q -r requirements.txt || pause
)
start "" .venv\Scripts\pythonw.exe listener.py
