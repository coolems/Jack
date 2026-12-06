@echo off
setlocal enabledelayedexpansion
echo ========================================
echo  COOLEMS - Server / Client Launcher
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

REM Activate virtual environment (server root)
call "%~dp0venv\Scripts\activate.bat"

REM --- Fast start (2026-12): hash-stamp gate over requirements.txt.
REM The stamp holds the SHA256 of requirements.txt (computed with the venv's own
REM Python). Same hash as last time -> deps are known installed, skip pip entirely
REM (~0 s vs several seconds of network round-trips on every launch). Any edit to
REM requirements.txt changes the hash and triggers one exact reinstall, so no
REM hand-maintained import list can drift. If hashing fails for any reason, fall
REM back to installing (safe default).
set "REQ_STAMP=%~dp0config\.requirements.sha256"
set "REQ_HASH="
for /f %%H in ('python -c "import hashlib;print(hashlib.sha256(open(r'%~dp0requirements.txt','rb').read()).hexdigest())" 2^>nul') do if not defined REQ_HASH set "REQ_HASH=%%H"
if not defined REQ_HASH (
    echo [PIP] Could not hash requirements.txt - installing to be safe...
    pip install -r "%~dp0requirements.txt"
) else (
    set "STAMP_HASH="
    if exist "%REQ_STAMP%" set /p STAMP_HASH=<"%REQ_STAMP%"
    if /i not "!REQ_HASH!"=="!STAMP_HASH!" (
        echo [PIP] requirements.txt changed or first run - installing...
        pip install -r "%~dp0requirements.txt"
        if errorlevel 1 (
            echo [WARN] pip install failed - starting anyway with current environment.
        ) else (
            >"%REQ_STAMP%" echo !REQ_HASH!
        )
    )
)

python code.py %*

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