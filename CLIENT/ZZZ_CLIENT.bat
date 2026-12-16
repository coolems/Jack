@echo off
setlocal enabledelayedexpansion
echo ========================================
echo COOLEMS CLIENT - Desktop Launcher
echo ========================================

REM --- Auto-create venv if missing (needs Python 3.12+) ---
if not exist "%~dp0venv\Scripts\python.exe" (
    echo [VENV] Creating virtual environment in CLIENT_UPDATE/venv...
    py -3.12 -m venv "%~dp0venv" 2>nul
    if errorlevel 1 py -3 -m venv "%~dp0venv" 2>nul
    if not exist "%~dp0venv\Scripts\python.exe" python -m venv "%~dp0venv" 2>nul
    if not exist "%~dp0venv\Scripts\python.exe" goto :no_python
    "%~dp0venv\Scripts\python.exe" -c "import sys;sys.exit(0 if sys.version_info>=(3,12) else 3)"
    if errorlevel 1 goto :no_python
)

REM --- Activate virtual environment ---
call %~dp0venv\Scripts\activate.bat
if not defined VIRTUAL_ENV (
    echo [ERROR] venv activation failed - expected VIRTUAL_ENV to be set.
    pause
    exit /b 1
)
echo [VENV] Activated CLIENT_UPDATE/venv

REM --- Auto-install requirements if a hard dependency is missing (first run or new package added) ---
set DEPS_OK=1
python -c "import httpx" >nul 2>&1
if errorlevel 1 set DEPS_OK=0
python -c "import playwright" >nul 2>&1
if errorlevel 1 set DEPS_OK=0
python -c "import jinja2" >nul 2>&1
if errorlevel 1 set DEPS_OK=0
REM pywebview is the desktop shell itself (WebView2 window) - the client cannot start without it.
python -c "import webview" >nul 2>&1
if errorlevel 1 set DEPS_OK=0

if %DEPS_OK%==0 (
    echo [PIP] Installing dependencies from requirements.txt...
    pip install --upgrade pip >nul 2>&1
    pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo.
        echo [ERROR] Failed to install dependencies. Check internet connection.
        pause
        exit /b 1
    )
    echo [PIP] Dependencies installed successfully!
)

REM --- Install playwright browsers if missing (used by the web_interact tools) ---
python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.executable_path; p.stop()" >nul 2>&1
if errorlevel 1 (
    echo [PLAYWRIGHT] Installing browser binaries...
    python -m playwright install chromium
)

REM --- Pending update: hand back to the frozen updater (it re-pulls, then starts the client) ---
if exist "%~dp0pending.json" (
    echo [UPDATER] Pending update found - running client_updater...
    python -m client_updater %*
    exit /b !errorlevel!
)

REM --- Start the desktop app (no console window, no HTML server, no port) ---
REM The window is the native WebView2 app started by desktop.py; logs go to the
REM Settings > Client Logs tab and to logs\coolems.log / logs\errors.log.
echo [CLIENT] Starting COOLEMS desktop client...
start "" "%~dp0venv\Scripts\pythonw.exe" "%~dp0desktop.py" %*
exit /b 0

:no_python
echo.
echo [ERROR] COOLEMS needs Python 3.12 or newer, and this machine has none.
echo         1. Open   https://www.python.org/downloads/
echo         2. Install a 3.12+ Windows installer and tick "Add python.exe to PATH".
echo         3. Run this file again.
echo.
pause
exit /b 1
