@echo off
setlocal EnableExtensions
chcp 65001 >nul
title COOLEMS - ZZZ llama updater

rem ===========================================================================
rem  ZZZ_LLAMA_UPDATE.bat - one double-click to REFRESH the llama.cpp binaries.
rem
rem  Re-downloads the PINNED build (utils\init_setup\constants.py -> LLAMA_BUILD)
rem  and extracts it FLAT into providers\llama\code\. Models in models\ are NOT
rem  touched. Real work is done by utils\zzz_llama_update.py (stdlib-only).
rem ===========================================================================

cd /d "%~dp0..\.." || (echo  [ERROR] Cannot cd to repo root. & pause & exit /b 1)

rem ---- find Python 3.12+ ----------------------------------------------------
set "PYCMD="
where py >nul 2>nul
if errorlevel 1 goto :try_plain
py -3.12 -c "import sys;sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>nul && set "PYCMD=py -3.12" && goto :found
py -3 -c "import sys;sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>nul && set "PYCMD=py -3" && goto :found

:try_plain
where python >nul 2>nul || goto :no_python
python -c "import sys;sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>nul && set "PYCMD=python" && goto :found
goto :no_python

:found
%PYCMD% utils\zzz_llama_update.py
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%

:no_python
echo.
echo  [!] No Python 3.12 or newer found on this machine.
echo      Install it from https://www.python.org/downloads/
echo      (tick "Add python.exe to PATH") and re-run this file.
echo.
pause
exit /b 1