@echo off
REM Start JARVIS with automatic restart after a crash.
title JARVIS AI
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" run_jarvis.py
) else (
    python run_jarvis.py
)
if errorlevel 1 (
    echo.
    echo JARVIS stopped with an error. If it is the first run, use install_jarvis.bat.
    echo Crash details: logs\jarvis_crash.log
    pause
)
