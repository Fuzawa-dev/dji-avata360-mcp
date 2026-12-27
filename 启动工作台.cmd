@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
title AVATA 360 - Local Workbench
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m dji360.workbench %*
) else (
  uv run --locked python -m dji360.workbench %*
)
if errorlevel 1 pause
