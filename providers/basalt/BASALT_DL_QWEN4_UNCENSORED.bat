@echo off
setlocal EnableExtensions
title Basalt pack download - Qwen4-35B-A3B Uncensored NVFP4
color 0B

rem ===========================================================================
rem  Standalone, resumable download of the Shockem Qwen4-35B-A3B-Uncensored
rem  NVFP4 pack. The worker runs fully detached (no console, no job object), so
rem  it is not tied to this window or to the Jack UI. This window only watches
rem  it: closing it or pressing Ctrl+C stops the watch, never the download.
rem
rem    BASALT_DL_QWEN4_UNCENSORED.bat            start or resume, then watch
rem    BASALT_DL_QWEN4_UNCENSORED.bat status     one status line, exit
rem    BASALT_DL_QWEN4_UNCENSORED.bat stop       stop the worker, resume later
rem    BASALT_DL_QWEN4_UNCENSORED.bat clean      delete the .parts folder
rem
rem  Pack: https://huggingface.co/Shockem/Qwen4-35B-A3B-Uncensored-NVFP4-Basalt
rem  42.24 GiB (45,358,982,945 bytes), .basalt format v2.
rem ===========================================================================

set "URL=https://huggingface.co/Shockem/Qwen4-35B-A3B-Uncensored-NVFP4-Basalt/resolve/main/Qwen4-35B-A3B-Uncensored-NVFP4.basalt"
set "DEST=D:\AI\ZZ_models\qwen4-35b-a3b-uncensored"
set "NAME=Qwen4-35B-A3B-Uncensored-NVFP4.basalt"
set "HERE=%~dp0"
set "PY=%HERE%.venv\Scripts\python.exe"
set "MGR=%HERE%pack_manager.py"
set "DL=%HERE%pack_downloader.py"
set "SIZE_GIB=42.24"
set "ACTION=%~1"
if "%ACTION%"=="" set "ACTION=run"

if not exist "%PY%" echo [x] python venv not found: %PY%& goto fail
if not exist "%MGR%" echo [x] missing %MGR%& goto fail
if not exist "%DL%" echo [x] missing %DL%& goto fail
if not exist "%DEST%" mkdir "%DEST%" 2>nul

echo ==============================================================
echo  Basalt pack : Qwen4-35B-A3B Uncensored  NVFP4   %SIZE_GIB% GiB
echo  target      : %DEST%\%NAME%
echo  engine      : %HERE%bin\basalt.exe
echo  action      : %ACTION%
echo ==============================================================

if /i "%ACTION%"=="run" goto run
if /i "%ACTION%"=="status" goto status
if /i "%ACTION%"=="stop" goto stop
if /i "%ACTION%"=="clean" goto clean
echo [x] unknown action: %ACTION%
echo     use: run ^| status ^| stop ^| clean
goto fail

:run
echo.
echo [i] worker is detached - closing this window does NOT stop the download
echo [i] Ctrl+C stops watching only
echo.
"%PY%" "%MGR%" run "%URL%" "%DEST%" "%NAME%"
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" goto success
if "%RC%"=="3" goto stopped
if "%RC%"=="5" goto badsize
echo [x] unexpected exit code %RC%
goto end_keep

:success
echo [ok] pack verified complete
echo.
choice /c YN /n /t 30 /d Y /m "Delete the .parts folder to free about %SIZE_GIB% GiB? [Y/N] "
if errorlevel 2 goto skipclean
"%PY%" "%MGR%" clean "%URL%" "%DEST%" "%NAME%"
goto afterclean
:skipclean
echo [i] keeping the .parts folder - you can delete it later with: %~nx0 clean
:afterclean
echo.
echo [i] next step:  ZZZ_BASALT_CLI_QWEN4_UNCENSORED.bat check
echo                ZZZ_BASALT_CLI_QWEN4_UNCENSORED.bat
goto end_ok

:stopped
echo [!] pack is not complete yet
echo     run this file again to resume from the bytes already on disk
goto end_keep

:badsize
echo [x] final file size does not match the remote size
echo     delete %DEST%\%NAME% and the .parts folder, then run again
goto fail

:status
"%PY%" "%MGR%" status "%URL%" "%DEST%" "%NAME%"
goto end_ok

:stop
"%PY%" "%MGR%" stop "%URL%" "%DEST%" "%NAME%"
goto end_ok

:clean
"%PY%" "%MGR%" clean "%URL%" "%DEST%" "%NAME%"
goto end_ok

:end_ok
echo.
pause
exit /b 0

:end_keep
echo.
pause
exit /b 0

:fail
echo.
pause
exit /b 1
