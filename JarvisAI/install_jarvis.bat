@echo off
setlocal EnableExtensions DisableDelayedExpansion
title JARVIS AI Original - Installer
cd /d "%~dp0"

echo ============================================================
echo   JARVIS AI (original version) - installer
echo   Folder: %CD%
echo ============================================================
echo.

REM Keep pip's download cache inside this folder. The shared cache in
REM %LOCALAPPDATA%\pip is the usual source of "[Errno 13] Permission denied"
REM (files left by another account, or held open by antivirus).
set "PIP_CACHE_DIR=%CD%\.pipcache"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
set "PYTHONUTF8=1"

REM ---------------------------------------------------------------
REM 1. Find Python 3.11 - 3.13 (install 3.12 if there is none)
REM ---------------------------------------------------------------
call :find_python
if defined PY goto :have_python

echo [!] Python 3.11 - 3.13 was not found. Installing Python 3.12 ...
where winget >nul 2>&1
if errorlevel 1 goto :python_direct
winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
call :find_python
if defined PY goto :have_python

:python_direct
echo [..] Downloading Python 3.12 from python.org ...
set "PYINST=%TEMP%\python-3.12-installer.exe"
call :download "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe" "%PYINST%"
if not exist "%PYINST%" goto :no_python
"%PYINST%" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_test=0
del "%PYINST%" >nul 2>&1
call :find_python
if defined PY goto :have_python

:no_python
echo.
echo [X] Python could not be installed automatically.
echo     Install Python 3.12 from https://www.python.org/downloads/
echo     (tick "Add python.exe to PATH"), then run this installer again.
goto :fail

:have_python
echo [OK] Using Python: %PY%
%PY% --version
echo.

REM ---------------------------------------------------------------
REM 2. Private environment (.venv) - rebuilt if it is broken
REM ---------------------------------------------------------------
set "VPY=%CD%\.venv\Scripts\python.exe"
if exist "%VPY%" (
    "%VPY%" -c "import sys, pip" >nul 2>&1
    if errorlevel 1 (
        echo [!] The existing .venv is damaged - rebuilding it ...
        rmdir /s /q ".venv"
    )
)
call :make_venv
if errorlevel 1 goto :fail

REM ---------------------------------------------------------------
REM 3. Install packages (setup.py retries without cache on its own;
REM    if it still fails, rebuild .venv once and try again)
REM ---------------------------------------------------------------
echo [..] Installing packages - 5 to 20 minutes the first time ...
"%VPY%" -m pip install --upgrade pip setuptools wheel
"%VPY%" setup.py
if not errorlevel 1 goto :packages_ok

echo.
echo [!] Package install failed - cleaning up and trying one more time ...
if exist ".pipcache" rmdir /s /q ".pipcache"
rmdir /s /q ".venv"
call :make_venv
if errorlevel 1 goto :fail
"%VPY%" -m pip install --upgrade pip setuptools wheel
"%VPY%" setup.py
if errorlevel 1 (
    echo.
    echo [X] Package installation failed twice. Scroll up to the first red
    echo     error line and send a screenshot of it.
    echo     Common causes: no internet, antivirus blocking Python, or a
    echo     disk that is full.
    goto :fail
)

:packages_ok
REM pywin32 needs a post-install step for fast shortcut creation. Not fatal.
if exist ".venv\Scripts\pywin32_postinstall.py" (
    "%VPY%" ".venv\Scripts\pywin32_postinstall.py" -install >nul 2>&1
)
if exist ".pipcache" rmdir /s /q ".pipcache"
echo.

REM ---------------------------------------------------------------
REM 4. Desktop shortcut
REM ---------------------------------------------------------------
echo [..] Creating desktop shortcut "JARVIS AI Original" ...
set "JV_DIR=%CD%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=[Environment]::GetFolderPath('Desktop'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'JARVIS AI Original.lnk')); $s.TargetPath=(Join-Path $env:JV_DIR 'start_jarvis.bat'); $s.WorkingDirectory=$env:JV_DIR; $s.IconLocation=(Join-Path $env:JV_DIR 'config\jarvis.ico'); $s.WindowStyle=7; $s.Save()"
if errorlevel 1 (
    echo [!] Shortcut not created - start JARVIS with start_jarvis.bat instead.
) else (
    echo [OK] Shortcut created on the desktop.
)

echo.
echo ============================================================
echo   Installation complete!
echo   Start JARVIS: double-click "JARVIS AI Original" on the desktop
echo   First start asks for your Gemini API key
echo   (free: https://aistudio.google.com/apikey)
echo ============================================================
echo.
choice /C YN /N /M "Start JARVIS now? [Y/N]: "
if errorlevel 2 goto :done
start "" "%CD%\start_jarvis.bat"
:done
endlocal
exit /b 0

:fail
echo.
pause
endlocal
exit /b 1

REM ================= helpers =================

:find_python
set "PY="
for %%V in (3.12 3.11 3.13) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if defined PY exit /b 0
for %%P in ("%LocalAppData%\Programs\Python\Python312\python.exe" "%LocalAppData%\Programs\Python\Python311\python.exe" "%LocalAppData%\Programs\Python\Python313\python.exe" "%ProgramFiles%\Python312\python.exe" "%ProgramFiles%\Python311\python.exe") do (
    if not defined PY (
        if exist %%P set "PY=%%P"
    )
)
if defined PY exit /b 0
python -c "import sys; sys.exit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>&1 && set "PY=python"
exit /b 0

:make_venv
if exist "%VPY%" exit /b 0
echo [..] Creating a private Python environment (.venv) ...
%PY% -m venv .venv
if errorlevel 1 (
    echo [X] Could not create the Python environment.
    exit /b 1
)
echo [OK] Environment ready.
exit /b 0

:download
REM %1 = url, %2 = output file. PowerShell first, curl.exe as fallback.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; try { Invoke-WebRequest -UseBasicParsing -Uri '%~1' -OutFile '%~2'; exit 0 } catch { exit 1 }"
if not errorlevel 1 exit /b 0
curl.exe -L --fail -o "%~2" "%~1"
exit /b %errorlevel%
