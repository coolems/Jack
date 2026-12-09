@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Llama.cpp - EuroLLM-9B-Instruct Q6_K_L - 32K ctx - port 8081

rem ===========================================================================
rem  ZZZ_LLAMA_EUROLLM_9B.bat
rem
rem  Starts ONE llama-server: EuroLLM-9B-Instruct Q6_K_L (utter-project,
rem  Apache-2.0), 32K context, q8_0 KV cache, flash-attn, port 8081.
rem
rem  Engine:  llama-server.exe + DLLs in THIS folder (kept current by update.bat).
rem  Weights: D:\AI\ZZ_models\Romanian_language_teacher\EuroLLM-9B
rem           (downloaded from bartowski/EuroLLM-9B-Instruct-GGUF).
rem
rem  why this model - EuroLLM is trained on the HPLT corpus, where Romanian is
rem  one of the core languages (39 European languages total). Same weight class
rem  as aya-expanse-8b, Apache-2.0 licensed, no gating.
rem
rem  template - --jinja makes llama-server use the EuroLLM (Gemma-based) Jinja
rem  chat template stored inside the GGUF, so the turn markers and the
rem  <end_of_turn> stop token are produced where the model was trained to
rem  produce them. JINJA=0 switches it off (not recommended).
rem
rem  sampling - the numbers from the EuroLLM model card: temperature 0.7,
rem  top-k 40, top-p 0.8, min-p 0.05, repetition penalty 1.05. min-p is
rem  spelled out because llama.cpp's own default is also 0.05 but only by
rem  accident - keeping it visible makes it explicit and easy to change.
rem  repeat-penalty 1.05 is the card value: low enough not to damage the
rem  grammar backbone (the, of, is, comma) inside the repeat window.
rem
rem  ctx - the model is trained for 32768 tokens (max_position_embeddings).
rem  No rope scaling: anything above 32K would need YaRN and degrades Romanian
rem  quality. 32768 is the native window.
rem
rem  gpu - -ngl 99 = every layer on the card. Q6_K_L is ~7.7 GB of weights,
rem  plus ~4 GiB of KV+compute buffers at 32K q8_0, so it wants a 12 GiB+ card
rem  with room. If a smaller card OOMs at load, drop CTX to 16384 first, then
rem  KVK/KVV to q4_0, before touching NGL.
rem  cpu - 22 physical cores (Xeon E5-2699 v4): -t 22 for generation, which is
rem  memory-bound and gains nothing from SMT, -tb 44 for prompt ingestion.
rem  kv  - q8_0/q8_0 halves the f16 size and needs -fa on, which is set.
rem
rem  Usage:
rem    ZZZ_LLAMA_EUROLLM_9B.bat            start the server, foreground
rem    ZZZ_LLAMA_EUROLLM_9B.bat check      run the checks, print the command
rem    extra arguments are passed through:  ZZZ_LLAMA_EUROLLM_9B.bat --temp 0.5
rem ===========================================================================

set "ROOT=%~dp0"
set "MODE=%~1"

rem ---- the model this file starts (absolute, on D:) --------------------------
set "GGUFDIR=D:\AI\ZZ_models\Romanian_language_teacher\EuroLLM-9B"
set "MODEL=%GGUFDIR%\EuroLLM-9B-Instruct-Q6_K_L.gguf"
rem Exact file size from the release (bartowski, verified via the HF API) -
rem a short file means a broken or still-running download.
set "MODEL_BYTES=7765908192"

rem ---- serving knobs -------------------------------------------------------
set "PORT=8081"
set "HOST=0.0.0.0"
set "CTX=32768"
set "KVK=q8_0"
set "KVV=q8_0"
set "TEMP=0.7"
set "REPEAT=1.05"
set "TOPK=40"
set "TOPP=0.8"
set "MINP=0.05"
set "PRES=0.0"
set "JINJA=1"
set "THREADS=22"
set "THREADSB=44"
set "NGL=99"
set "PARALLEL=1"
set "ALIAS=eurollm-9b-instruct-q6-k-l"

set "EXE=%ROOT%llama-server.exe"
set "BUILD=?"
if exist "%ROOT%.llama_build" for /f "usebackq delims=" %%v in ("%ROOT%.llama_build") do set "BUILD=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" (
    echo  [x] Engine missing: %EXE%
    echo      Get it first:  update.bat
    pause
    exit /b 2
)
if not exist "%MODEL%" (
    echo  [x] Model missing: %MODEL%
    echo      The download may still be running - check the Downloads panel.
    pause
    exit /b 2
)
set "GOT1=0"
for %%f in ("%MODEL%") do set "GOT1=%%~zf"
if not "%GOT1%"=="%MODEL_BYTES%" (
    echo  [x] %MODEL%
    echo      is !GOT1! bytes, the release file is %MODEL_BYTES%.
    echo      Partial download - wait for it to finish, or the quant tag changed.
    pause
    exit /b 2
)

rem ---- is the port free? ----------------------------------------------------
for /f "tokens=5" %%a in ('netstat -ano ^| findstr LISTENING ^| findstr ":%PORT%"') do (
    echo  [x] Port %PORT% is already taken by PID %%a. Stop that server first:
    echo        taskkill /PID %%a /F
    pause
    exit /b 5
)

set "LANIP="
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i "IPv4"') do if not defined LANIP set "LANIP=%%a"
if defined LANIP set "LANIP=!LANIP: =!"

rem ---- optional groups ------------------------------------------------------
set "JINJAARGS="
if "%JINJA%"=="1" set "JINJAARGS=--jinja"

set /a CTXK=%CTX%/1024

set "ARGS=-m "%MODEL%" --alias "%ALIAS%" --host %HOST% --port %PORT% %JINJAARGS% -c %CTX% -ctk %KVK% -ctv %KVV% -fa on -ngl %NGL% -t %THREADS% -tb %THREADSB% --temp %TEMP% --top-k %TOPK% --top-p %TOPP% --min-p %MINP% --presence-penalty %PRES% --repeat-penalty %REPEAT% -np %PARALLEL%"

echo.
echo  ============================================================
echo   llama-server   %ALIAS%
echo   engine     build %BUILD%   %EXE%
echo   model      %MODEL%
echo              ^(7.7 GB, Q6_K_L, Apache-2.0, HPLT Romanian core language^)
echo   context    %CTX% tokens ^(%CTXK%K^)   KV %KVK%/%KVV%   flash-attn on   native 32K, no rope scaling
echo   sampling   temp %TEMP%   top-k %TOPK%   top-p %TOPP%   min-p %MINP%
echo              presence-penalty %PRES%   repeat-penalty %REPEAT%
if "%JINJA%"=="1" echo   template   --jinja ^(GGUF EuroLLM template, correct stop token^)
if not "%JINJA%"=="1" echo   template   builtin fallback, no --jinja
echo   cpu        -t %THREADS% generation / -tb %THREADSB% prompt
echo   gpu        -ngl %NGL% ^(every layer in VRAM^)
echo   slots      %PARALLEL%
echo   listening  http://%HOST%:%PORT%   local network: http://%LANIP%:%PORT%
echo   OpenAI     http://%LANIP%:%PORT%/v1/models
echo   web ui     http://%LANIP%:%PORT%/
echo  ============================================================
echo.

if /i "%MODE%"=="check" (
    echo  [check] command:
    echo    "%EXE%" %ARGS% %2 %3 %4 %5
    echo  [check] done - nothing started.
    exit /b 0
)

rem ---- start (foreground; Ctrl+C stops it) ----------------------------------
cd /d "%ROOT%"
"%EXE%" %ARGS% %2 %3 %4 %5

echo.
echo  llama-server exited (code %ERRORLEVEL%).
pause
endlocal
