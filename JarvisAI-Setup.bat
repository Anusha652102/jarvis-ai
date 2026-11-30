@echo off
setlocal EnableExtensions
title JARVIS AI - Setup
REM ================================================================
REM  JARVIS AI - one-file setup
REM  Double-click this file on any Windows PC. It downloads the latest
REM  JARVIS from GitHub, installs everything and puts a "JARVIS AI"
REM  shortcut on the desktop. Run it again later to UPDATE - your API
REM  keys, saved chats and memory are kept.
REM ================================================================
set "REPO=Anusha652102/jarvis-ai"
set "BRANCH=main"
set "DEST=%USERPROFILE%\JarvisAI"
set "WORK=%TEMP%\jarvis-ai-setup-%RANDOM%%RANDOM%"
set "ZIP=%WORK%\jarvis.zip"

echo ============================================================
echo   JARVIS AI - Setup
echo   Install folder: %DEST%
echo ============================================================
echo.

mkdir "%WORK%" >nul 2>&1

echo [1/3] Downloading the latest JARVIS from GitHub ...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ProgressPreference='SilentlyContinue';" ^
  "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
  "try { Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/%REPO%/archive/refs/heads/%BRANCH%.zip' -OutFile '%ZIP%'; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
if errorlevel 1 (
    echo.
    echo [X] Download failed. Check the internet connection and try again.
    goto :fail
)

echo [2/3] Unpacking ...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "try { Expand-Archive -Force -LiteralPath '%ZIP%' -DestinationPath '%WORK%\src'; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
if errorlevel 1 (
    echo [X] Could not unpack the download.
    goto :fail
)

set "SRC="
for /d %%D in ("%WORK%\src\*") do (
    if exist "%%~fD\JarvisAI\main.py" set "SRC=%%~fD\JarvisAI"
)
if not defined SRC (
    echo [X] The download does not contain JarvisAI\main.py.
    goto :fail
)

echo [3/3] Copying files to %DEST% ...
REM /E copies everything; without /MIR nothing that exists only in the
REM install folder is deleted, so api_keys.json, chats, memory and the
REM .venv from an earlier install are all kept.
robocopy "%SRC%" "%DEST%" /E /NFL /NDL /NJH /NJS /NP /R:2 /W:2 >nul
if errorlevel 8 (
    echo [X] Copy failed. Close JARVIS if it is running and try again.
    goto :fail
)
rmdir /s /q "%WORK%" >nul 2>&1

echo.
echo Starting the installer ...
echo.
call "%DEST%\install_jarvis.bat"
exit /b %errorlevel%

:fail
rmdir /s /q "%WORK%" >nul 2>&1
echo.
pause
exit /b 1
