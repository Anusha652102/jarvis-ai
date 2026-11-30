@echo off
setlocal EnableExtensions DisableDelayedExpansion
title JARVIS AI Original - Setup
REM ================================================================
REM  JARVIS AI (ORIGINAL, unmodified version) - one-file setup
REM  Double-click on any Windows 10/11 PC. Downloads the latest JARVIS
REM  from GitHub, installs Python if needed, installs everything and
REM  puts a "JARVIS AI Original" shortcut on the desktop. Run again to UPDATE -
REM  API keys, saved chats and memory are kept.
REM ================================================================
set "REPO=Anusha652102/jarvis-ai"
set "BRANCH=original"
set "DEST=%USERPROFILE%\JarvisAI-Original"
set "WORK=%TEMP%\jarvis-ai-setup-%RANDOM%%RANDOM%"
set "ZIP=%WORK%\jarvis.zip"
set "URL=https://github.com/%REPO%/archive/refs/heads/%BRANCH%.zip"

echo ============================================================
echo   JARVIS AI Original - Setup
echo   Install folder: %DEST%
echo ============================================================
echo.

REM A running JARVIS keeps its files locked; ask the user to close it.
tasklist /v /fi "imagename eq python.exe" 2>nul | find /i "JARVIS" >nul
if not errorlevel 1 (
    echo [!] JARVIS seems to be running. Close the JARVIS window first,
    echo     then press any key to continue.
    pause >nul
)

mkdir "%WORK%" >nul 2>&1

echo [1/3] Downloading the latest JARVIS from GitHub ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; try { Invoke-WebRequest -UseBasicParsing -Uri $env:URL -OutFile $env:ZIP; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
if not errorlevel 1 goto :downloaded
echo [..] Trying a second download method ...
curl.exe -L --fail --retry 3 -o "%ZIP%" "%URL%"
if errorlevel 1 (
    echo [X] Download failed. Check the internet connection and try again.
    goto :fail
)
:downloaded

echo [2/3] Unpacking ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Expand-Archive -Force -LiteralPath $env:ZIP -DestinationPath (Join-Path $env:WORK 'src'); exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
if errorlevel 1 (
    echo [..] Trying tar instead ...
    mkdir "%WORK%\src" >nul 2>&1
    tar -xf "%ZIP%" -C "%WORK%\src"
    if errorlevel 1 (
        echo [X] Could not unpack the download.
        goto :fail
    )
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
REM /E without /MIR: files that exist only in the install folder (API keys,
REM chats, memory, .venv) are never deleted.
robocopy "%SRC%" "%DEST%" /E /NFL /NDL /NJH /NJS /NP /R:3 /W:2 >nul
if errorlevel 8 (
    echo [X] Copy failed. Close JARVIS and any open file from
    echo     %DEST%, then run this setup again.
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
