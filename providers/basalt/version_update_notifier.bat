@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Basalt version notifier
cd /d "%~dp0"

rem ===========================================================================
rem  version_update_notifier.bat
rem
rem  Keeps running and checks once a minute whether github.com/jesdga95/basalt
rem  has published a release that differs from the version installed here
rem  (read from .basalt_version, else the newest docs\changelog\x.y.z.md).
rem
rem  While the two differ, one full-width line flashes on the console until you
rem  press a key. The console then keeps the alert visible and the checking goes on.
rem
rem  Keys while it runs
rem    c  check immediately (does not wait for the minute)
rem    a  flash the alert again
rem    q  quit         (Esc and Ctrl+C quit too)
rem
rem  Usage
rem    version_update_notifier.bat              watch, check every 60 s
rem    version_update_notifier.bat 30           check every 30 s (a bare number = seconds)
rem    version_update_notifier.bat -Once        one check, print the result, exit
rem    version_update_notifier.bat -Root D:\X   watch another Basalt install
rem    version_update_notifier.bat -Interval 15 -Root D:\X    (full arguments pass through)
rem
rem  This file only starts version_update_notifier.ps1 next to it and never
rem  changes anything on disk. To install an update, run update.bat.
rem ===========================================================================

set "PS1=%~dp0version_update_notifier.ps1"
if not exist "%PS1%" (
    echo.
    echo  [X] version_update_notifier.ps1 is missing next to this file.
    echo      Both files belong in the Basalt folder that holds bin\ and serve\.
    echo.
    pause
    exit /b 2
)

where powershell.exe >nul 2>nul
if errorlevel 1 (
    echo.
    echo  [X] powershell.exe was not found on this system.
    echo.
    pause
    exit /b 2
)

echo.
echo  Starting the Basalt version notifier ...
echo  It checks github.com/jesdga95/basalt every minute and flashes a full-width
echo  line while the published version differs from the one installed here.
echo  Keys:  c = check now    a = flash again    q = quit
echo.

set "ARGS=%*"
rem A bare number as the only argument is the polling interval in seconds.
set "A1=%~1"
set "A2=%~2"
if not "%A1%"=="" if "%A2%"=="" (
    echo %A1%| findstr /r /c:"^[0-9][0-9]*$" >nul
    if not errorlevel 1 set "ARGS=-Interval %A1%"
)

powershell.exe -NoProfile -NoLogo -ExecutionPolicy Bypass -File "%PS1%" %ARGS%
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo  Notifier exit code %RC%  ^(0 = versions match, 1 = versions differ,
    echo  2 = could not tell - see .temp\update\notifier.log^)
    echo.
    pause
)
endlocal
exit /b %RC%
