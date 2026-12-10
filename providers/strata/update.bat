@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Strata provider - update

rem ===========================================================================
rem  update.bat - keeps the Strata provider in THIS folder current.
rem
rem  What it is: the engine in components\ and the terminal distribution in
rem  control\. Both come from Strata's signed feed; the engine is installed by
rem  Strata itself (signature check + test start + rollback), the control
rem  archive is sha256-checked here and swapped with a backup.
rem
rem  Usage:
rem    update.bat                 check, then offer to update
rem    update.bat check           report only, change nothing      (exit 0/1)
rem    update.bat yes             no question asked
rem    update.bat control         control only
rem    update.bat engine          engine only
rem    update.bat -Root D:\X      another Strata provider folder
rem
rem  Exit: 0 current  1 updated  2 not a provider folder  3 download/hash failed
rem        4 nothing done  5 strata is running  6 control install failed
rem        7 engine install failed
rem  Log:  .temp\strata.log
rem ===========================================================================

set "ROOT=%~dp0"
if defined STRATA_ROOT set "ROOT=%STRATA_ROOT%\"
set "MODE=%~1"
set "EXTRA="
if /i "%~1"=="-Root" (
    if "%~2"=="" (
        echo  [X] -Root needs a folder.
        pause
        exit /b 2
    )
    set "EXTRA=-Root "%~2""
    set "MODE=check"
)
if "%MODE%"=="" set "MODE=check"

if not exist "%ROOT%control\strata.py" (
    echo  [X] Not a Strata provider folder: "%ROOT%control\strata.py" is missing.
    echo      This file belongs in the folder that holds control\, components\ and models\.
    pause
    exit /b 2
)

echo.
echo  Strata provider update - mode %MODE%
echo  powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%update.ps1" -Mode %MODE% %EXTRA%
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%update.ps1" -Mode %MODE% %EXTRA%
set "RC=%ERRORLEVEL%"

if "%RC%"=="1" if /i "%MODE%"=="check" if not defined STRATA_NO_PROMPT (
    echo.
    set /p "ANSWER= update now? [y/N] "
    if /i "!ANSWER!"=="y" (
        powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%update.ps1" -Mode yes %EXTRA%
        set "RC=%ERRORLEVEL%"
    )
)

echo.
if "%RC%"=="0" echo  [ok] the provider matches the feed.
if "%RC%"=="1" echo  [ok] update finished.
if "%RC%"=="2" echo  [X] not a Strata provider folder - see above.
if "%RC%"=="3" echo  [X] the feed or the download could not be trusted; nothing was installed.
if "%RC%"=="4" echo  [X] nothing was done.
if "%RC%"=="5" echo  [X] strata is running - stop it and run this again.
if "%RC%"=="6" echo  [X] control install failed; the previous control was restored.
if "%RC%"=="7" echo  [X] engine install failed; the previous engine is still in use.
echo  log: %ROOT%.temp\strata.log

endlocal & exit /b %RC%
