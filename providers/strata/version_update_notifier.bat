@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Strata provider - version verifier

rem ===========================================================================
rem  version_update_notifier.bat - does the Strata provider in this folder match
rem  the published one? It asks the provider's own CLI, so the answer is the same
rem  one the engine would act on (control\ + components\ vs Strata's signed feed).
rem
rem  Usage:
rem    version_update_notifier.bat            watch, 60 s between checks
rem    version_update_notifier.bat 30         every 30 s
rem    version_update_notifier.bat -Once      one check, one line, exit 0/1
rem    version_update_notifier.bat -Root D:\X another provider folder
rem
rem  Keys while watching:  c = update control   a = update everything
rem                        r = re-check          q = quit
rem  Exit: 0 current  1 newer published  2 not a Strata provider  3 feed unreachable
rem  Log:  .temp\strata.log
rem ===========================================================================

set "ROOT=%~dp0"
if defined STRATA_ROOT set "ROOT=%STRATA_ROOT%\"
set "PSARGS="

:parse
if "%~1"=="" goto run
if /i "%~1"=="-Once"    set "PSARGS=%PSARGS% -Once" & shift & goto parse
if /i "%~1"=="-Root"    set "ROOT=%~2\" & set "PSARGS=%PSARGS% -Root ""%~2""" & shift & shift & goto parse
set "NUM=%~1"
set "NUM=!NUM:-=!"
echo !NUM!| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 (
    echo  [X] Unknown argument: %~1
    echo      Use a number of seconds, -Once, or -Root ^<folder^>.
    pause
    exit /b 4
)
set "PSARGS=%PSARGS% -Interval %~1"
shift
goto parse

:run
if not exist "%ROOT%control\strata.py" (
    echo  [X] Not a Strata provider folder: "%ROOT%control\strata.py" is missing.
    pause
    exit /b 2
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%version_update_notifier.ps1" %PSARGS%
set "RC=%ERRORLEVEL%"

if "%RC%"=="2" echo  [X] not a Strata provider folder - see above.
if "%RC%"=="3" echo  [X] the signed feed could not be read - check the network.
if "%RC%"=="1" echo  [..] a newer control or engine is published: run update.bat

endlocal & exit /b %RC%
