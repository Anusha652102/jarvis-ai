@echo off
REM Start the original JARVIS AI.
title JARVIS AI Original
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py
) else (
    python main.py
)
if errorlevel 1 (
    echo.
    echo JARVIS stopped with an error. If this is the first run, use install_jarvis.bat.
    pause
)
