@echo off
setlocal
title Search Layout Settings
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Cannot find .venv\Scripts\python.exe
    pause
    exit /b 1
)
echo Configure Search layouts. No production or uploads will run.
".venv\Scripts\python.exe" -u search.py --configure-only %*
if errorlevel 1 echo [FAILED] Review the error above.
pause
