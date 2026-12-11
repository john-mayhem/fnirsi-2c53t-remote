@echo off
rem One-time setup: a private Python environment for the viewer in .venv (Python 3.10+ from python.org).
cd /d "%~dp0"
py -3 -m venv .venv || python -m venv .venv
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo.
echo Done. Start the viewer with start.cmd.
pause
