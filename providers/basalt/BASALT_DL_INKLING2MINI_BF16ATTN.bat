@echo off
setlocal EnableExtensions
title Basalt pack download - Inkling-2-Mini NVFP4-MX8 BF16-ATTN
color 0B

rem ===========================================================================
rem  Standalone, resumable download of the harshav Inkling-2-Mini
rem  NVFP4-MX8-BF16-ATTN pack. The worker runs fully detached (no console, no
rem  job object), so it is not tied to this window or to the Jack UI. This window
rem  only watches it: closing it or pressing Ctrl+C stops the watch, never the
rem  download.
rem
rem    BASALT_DL_INKLING2MINI_BF16ATTN.bat            start or resume, then watch
rem    BASALT_DL_INKLING2MINI_BF16ATTN.bat status     one status line, exit
rem    BASALT_DL_INKLING2MINI_BF16ATTN.bat stop       stop the worker, resume later
rem    BASALT_DL_INKLING2MINI_BF16ATTN.bat clean      delete the .parts folder
rem
rem  Pack: https://huggingface.co/harshav/Inkling-2-Mini-Basalt
rem  18.82 GiB (20,210,354,301 bytes), .basalt format v2,
rem  NVFP4 routed experts (layers 0-19), MXFP8 routed experts (layers 20-23),
rem  BF16 attention projections, vision encoder and DSpark drafter inside.
rem  Needs a Basalt build with BF16-ATTN support.
rem ===========================================================================

set "HERE=%~dp0"
set "URL=https://huggingface.co/harshav/Inkling-2-Mini-Basalt/resolve/main/Inkling-2-Mini-NVFP4-MX8-BF16-ATTN.basalt"
set "DEST=%HERE%models"
set "NAME=Inkling-2-Mini-NVFP4-MX8-BF16-ATTN.basalt"
set "PY=%HERE%.venv\Scripts\python.exe"
set "MGR=%HERE%pack_manager.py"
set "DL=%HERE%pack_downloader.py"
set "SIZE_GIB=18.82"
set "ACTION=%~1"
if "%ACTION%"=="" set "ACTION=run"

if not exist "%PY%" echo [x] python venv not found: %PY%& goto fail
if not exist "%MGR%" echo [x] missing %MGR%& goto fail
if not exist "%DL%" echo [x] missing %DL%& goto fail
if not exist "%DEST%" mkdir "%DEST%" 2>nul

echo ==============================================================
echo  Basalt pack : Inkling-2-Mini NVFP4-MX8 BF16-ATTN   %SIZE_GIB% GiB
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
echo [i] next step:  ZZZ_BASALT_CLI_INKLING2MINI_BF16ATTN.bat check
echo                ZZZ_BASALT_CLI_INKLING2MINI_BF16ATTN.bat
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
