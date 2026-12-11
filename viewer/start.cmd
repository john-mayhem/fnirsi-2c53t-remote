@echo off
rem 2C53T viewer: double-click to start. Errors go to logs\crash.log, link events to logs\link.log.
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" viewer.py
