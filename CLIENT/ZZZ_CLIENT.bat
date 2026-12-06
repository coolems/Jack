@echo off
setlocal enabledelayedexpansion
echo ========================================
echo COOLEMS CLIENT - Launcher
echo ========================================

REM --- Auto-create venv if missing (needs Python 3.12+) ---
if not exist "%~dp0venv\Scripts\python.exe" (
    echo [VENV] Creating virtual environment in CLIENT/venv...
    py -3.12 -m venv "%~dp0venv" 2>nul
    if errorlevel 1 py -3 -m venv "%~dp0venv" 2>nul
    if not exist "%~dp0venv\Scripts\python.exe" python -m venv "%~dp0venv" 2>nul
    if not exist "%~dp0venv\Scripts\python.exe" goto :no_python
    "%~dp0venv\Scripts\python.exe" -c "import sys;sys.exit(0 if sys.version_info>=(3,12) else 3)"
    if errorlevel 1 goto :no_python
)

REM --- Activate virtual environment ---
REM %~dp0 ALWAYS ends with a backslash ("...\CLIENT\"), so the old quoted form
REM "...%~dp0venv\..." produced a doubled separator that cmd rejected. Unquoted
REM works because this path never contains spaces; activation is verified after.
call %~dp0venv\Scripts\activate.bat
if not defined VIRTUAL_ENV (
    echo [ERROR] venv activation failed - expected VIRTUAL_ENV to be set.
    pause
    exit /b 1
)
echo [VENV] Activated CLIENT/venv

REM --- Outbound API key (2026-10-08): read from CLIENT/client_config/.api_client_keys.json ---
REM No registry reads/writes anywhere: the per-machine credential lives in the
REM CLIENT config file (written by UI "Set API Key" and by init). A stale
REM COOLEMS_CLIENT_API_KEY env var from a parent shell is ignored while the config
REM file holds a key - so no refresh step is needed here. If the file has no key,
REM the client starts in SETUP MODE with its UI immediately available (the only
REM place a key can be entered before anything else works).

REM --- Auto-install requirements if a hard dependency is missing (first run or new package added) ---
REM (2026-12 fast-boot) ONE interpreter spawn instead of three: httpx + playwright + jinja2
REM checked together (jinja2 needed since the 2026-01-31 main-page split).
set DEPS_OK=1
python -c "import httpx, playwright, jinja2" >nul 2>&1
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

REM --- Install playwright browsers if missing ---
python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.executable_path; p.stop()" >nul 2>&1
if errorlevel 1 (
    echo [PLAYWRIGHT] Installing browser binaries...
    python -m playwright install chromium
)

REM --- Stale-process cleanup is delegated to Python (code review L6 fix) ---
REM This launcher used to kill port occupants itself with
REM   netstat -ano | findstr :8000 | findstr LISTENING
REM which had two bugs: it ignored CLIENT_UI_PORT (configurable in client_config/config.py
REM and overridable per launch via --port N / port=N), and ":8000" also substring-matched
REM ports like 80000. The real work now lives in ONE place: entry/port_manager.py
REM ensure_port_free(), called by code_client.py just before uvicorn binds. It matches the
REM port as an exact FIELD (never a substring), checks TCP/TCP6 + LISTENING, retries, and
REM verifies the socket actually freed up. No batch-side duplicate remains.

REM --- Start the client application ---
python code_client.py %*

echo.
echo ========================================
echo Process exited with code: %ERRORLEVEL%
echo ========================================
pause
exit /b %ERRORLEVEL%

:no_python
echo.
echo [ERROR] COOLEMS needs Python 3.12 or newer, and this machine has none.
echo         1. Open   https://www.python.org/downloads/
echo         2. Install a 3.12+ Windows installer and tick "Add python.exe to PATH".
echo         3. Run this file again.
echo.
pause
exit /b 1
