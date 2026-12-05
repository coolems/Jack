@echo off
setlocal EnableExtensions
title Basalt pack download - Qwen4-35B-A3B Unsloth UD-Q8_K_XL
color 0B

rem ===========================================================================
rem  Standalone, resumable download of the samurai-hps Qwen4-35B-A3B UD-Q8_K_XL
rem  pack. The worker runs fully detached (no console, no job object), so it is
rem  not tied to this window or to the Jack UI. This window only watches it:
rem  closing it or pressing Ctrl+C stops the watch, never the download.
rem
rem    BASALT_DL_QWEN4_Q8_K_XL.bat            start or resume, then watch
rem    BASALT_DL_QWEN4_Q8_K_XL.bat status     one status line, exit
rem    BASALT_DL_QWEN4_Q8_K_XL.bat stop       stop the worker, resume later
rem    BASALT_DL_QWEN4_Q8_K_XL.bat clean      delete the .parts folder
rem
rem  Pack: https://huggingface.co/samurai-hps/Qwen4-35B-A3B-UD-Q8_K_XL-Basalt
rem  56.6 GiB (60,766,868,660 bytes), .basalt format v2,
rem  sha256 81111ea00d9d895afe5c118268103e707b79ae084b491ad3fa3560b6e4eb815a
rem ===========================================================================

set "URL=https://huggingface.co/samurai-hps/Qwen4-35B-A3B-UD-Q8_K_XL-Basalt/resolve/main/Qwen4-35B-A3B-UD-Q8_K_XL.basalt"
set "DEST=D:\AI\ZZ_models\qwen4-35b-a3b-q8-k-xl"
set "NAME=Qwen4-35B-A3B-UD-Q8_K_XL.basalt"
set "HERE=%~dp0"
set "PY=%HERE%.venv\Scripts\python.exe"
set "MGR=%HERE%pack_manager.py"
set "DL=%HERE%pack_downloader.py"
set "SIZE_GIB=56.60"
set "ACTION=%~1"
if "%ACTION%"=="" set "ACTION=run"

if not exist "%PY%" echo [x] python venv not found: %PY%& goto fail
if not exist "%MGR%" echo [x] missing %MGR%& goto fail
if not exist "%DL%" echo [x] missing %DL%& goto fail
if not exist "%DEST%" mkdir "%DEST%" 2>nul

echo ==============================================================
echo  Basalt pack : Qwen4-35B-A3B Unsloth UD-Q8_K_XL   %SIZE_GIB% GiB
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
echo [i] next step:  ZZZ_BASALT_CLI_QWEN4_Q8_K_XL.bat check
echo                ZZZ_BASALT_CLI_QWEN4_Q8_K_XL.bat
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
