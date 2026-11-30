@echo off
setlocal EnableExtensions EnableDelayedExpansion
title JARVIS AI - Installer
cd /d "%~dp0"

echo ============================================================
echo   JARVIS AI - one-click installer
echo   Folder: %CD%
echo ============================================================
echo.

REM ---------------------------------------------------------------
REM 1. Find a suitable Python (3.11 - 3.13)
REM ---------------------------------------------------------------
set "PY="
for %%V in (3.12 3.13 3.11) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "import sys; sys.exit(0 if (3,11) <= sys.version_info[:2] else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
    if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "PY="%LocalAppData%\Programs\Python\Python312\python.exe""
)

if not defined PY (
    echo [!] Python 3.11 - 3.13 was not found on this PC.
    echo     Installing Python 3.12 with winget ...
    winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
    if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
        set "PY="%LocalAppData%\Programs\Python\Python312\python.exe""
    ) else (
        echo.
        echo [X] Could not install Python automatically.
        echo     Install Python 3.12 from https://www.python.org/downloads/
        echo     ^(tick "Add python.exe to PATH"^), then run this installer again.
        pause
        exit /b 1
    )
)
echo [OK] Using Python: %PY%
%PY% --version
echo.

REM ---------------------------------------------------------------
REM 2. Private environment so JARVIS never clashes with other projects
REM ---------------------------------------------------------------
if not exist ".venv\Scripts\python.exe" (
    echo [..] Creating a private Python environment ^(.venv^) ...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo [X] Could not create the environment.
        pause
        exit /b 1
    )
)
set "VPY=%CD%\.venv\Scripts\python.exe"
echo [OK] Environment ready.
echo.

REM ---------------------------------------------------------------
REM 3. Install all packages (+ Playwright browsers) via setup.py
REM ---------------------------------------------------------------
echo [..] Installing packages - this can take 5-15 minutes the first time ...
"%VPY%" -m pip install --upgrade pip
"%VPY%" setup.py
if errorlevel 1 (
    echo.
    echo [X] Package installation failed. Scroll up to see which package.
    echo     Check your internet connection and run install_jarvis.bat again.
    pause
    exit /b 1
)
echo.

REM ---------------------------------------------------------------
REM 4. Desktop shortcut that starts JARVIS with auto-restart
REM ---------------------------------------------------------------
echo [..] Creating desktop shortcut "JARVIS AI" ...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\JARVIS AI.lnk');" ^
  "$s.TargetPath='%CD%\start_jarvis.bat';$s.WorkingDirectory='%CD%';" ^
  "$s.IconLocation='%CD%\config\jarvis.ico';$s.WindowStyle=7;$s.Save()"
if errorlevel 1 (
    echo [!] Shortcut not created - you can still start JARVIS with start_jarvis.bat
) else (
    echo [OK] Shortcut created on the desktop.
)

echo.
echo ============================================================
echo   Installation complete!
echo   Start JARVIS: double-click "JARVIS AI" on the desktop
echo                 ^(or start_jarvis.bat in this folder^)
echo   First start asks for your Gemini API key.
echo ============================================================
echo.
set /p RUNNOW=Start JARVIS now? (Y/N): 
if /i "!RUNNOW!"=="Y" (
    start "" "%CD%\start_jarvis.bat"
)
endlocal
exit /b 0
