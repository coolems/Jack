@echo off
setlocal enabledelayedexpansion

REM --- help: ZZZ_SERVER.bat --help (also -h / /?) ---
if "%~1"=="--help" goto :help
if "%~1"=="-h" goto :help
if "%~1"=="/?" goto :help

echo ========================================
echo  COOLEMS - SERVER launcher
echo ========================================
echo   default : app UI (WebView2 window)      --headless : relay only
echo   --auto  : install what is missing, then start (no questions)
echo   --help  : all options
echo ========================================

REM --- Auto-create venv if missing (needs Python 3.12+) ---
if not exist "%~dp0venv\Scripts\python.exe" (
    echo [VENV] Creating virtual environment in venv\ ...
    py -3.12 -m venv "%~dp0venv" 2>nul
    if errorlevel 1 py -3 -m venv "%~dp0venv" 2>nul
    if not exist "%~dp0venv\Scripts\python.exe" python -m venv "%~dp0venv" 2>nul
    if not exist "%~dp0venv\Scripts\python.exe" goto :no_python
    "%~dp0venv\Scripts\python.exe" -c "import sys;sys.exit(0 if sys.version_info>=(3,12) else 3)"
    if errorlevel 1 goto :no_python
)

call "%~dp0venv\Scripts\activate.bat"
pip install -r requirements.txt

python code.py %*

echo.
echo ========================================
echo Process exited with code: %ERRORLEVEL%
echo ========================================
pause
exit /b %ERRORLEVEL%

:help
echo COOLEMS SERVER launcher
echo.
echo Usage: ZZZ_SERVER.bat [options]
echo.
echo   (no options)        start the SERVER app UI (WebView2 window) + relay
echo   --auto              install anything missing first (llama.cpp binaries, best model
echo                       for this machine, OCR model, provider configs, admin API key,
echo                       profiles, license) without asking, set the chosen provider to
echo                       auto_start and then start normally (relay + provider up). Anything
echo                       already present is left untouched. The admin client (email +
echo                       API key) is logged.
echo   --headless          relay only, no UI (also: headless=1)
echo   provider=NAME       local ^| deepseek ^| openai ^| dynamic (legacy llama^|strata = local)
echo   --port N / port=N   WS relay port (COOLEMS_DIRECT_WS_PORT)
echo   log=min^|med^|full   log verbosity (env COOLEMS_LOG_MODE)
echo   --help, -h          this help
echo.
echo Examples:
echo   ZZZ_SERVER.bat                     UI + relay
echo   ZZZ_SERVER.bat --auto              first start on a new machine, no questions
echo   ZZZ_SERVER.bat --auto --headless   unattended server (relay only)
echo   ZZZ_SERVER.bat --headless provider=local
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
