@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Llama.cpp - Qwen4-35B-A3B UD-Q6_K_XL - 256K ctx - port 8082

rem ===========================================================================
rem  ZZZ_LLAMA_QWEN4_Q6_K_XL.bat
rem
rem  Starts ONE llama-server: Qwen4-35B-A3B Unsloth UD-Q6_K_XL (2 shards) with a
rem  256K context, an 8-bit KV cache (q8_0 for K and V) on port 8082.
rem
rem  Engine: llama-server.exe + DLLs in THIS folder (kept current by update.bat).
rem  Weights: D:\AI\ZZ_models\qwen4-35b-ud6-unsloth (named absolutely below).
rem
rem    context  262144 tokens - the model itself allows 1048576
rem    KV       q8_0 / q8_0 -> half the size of f16 and it needs -fa on, which
rem             is set. Real FP8 instead?  set KVK=f8_e4m3 and KVV=f8_e4m3
rem    GPU      -ngl 99 puts every layer on the RTX 5090, but the experts of the
rem             first NCMOE layers stay in CPU RAM: 48.6 GiB of Q6_K_XL does not
rem             fit 32 GB of VRAM. More free VRAM -> lower NCMOE. Out of memory
rem             -> raise it (each layer is ~630 MiB of experts).
rem    CPU      -t 22 = the 22 physical cores (SMT does not help the memory-bound
rem             expert math), -tb 44 = all 44 logical threads for prompt
rem             processing, which IS compute bound. NCMOE=12 keeps 12 layers of
rem             experts (~7.5 GiB) in RAM, so the CPU really does the work -
rem             NCMOE=8 was the VRAM-tight setting. Higher NCMOE = more CPU,
rem             lower tokens/s.
rem    sampling --temp 0.4 overrides the 1.0 that the GGUF itself asks for.
rem    shard 2  per_layer_token_embd (20.3 GiB) is read on demand by llama.cpp
rem             (lazy mode auto) - it is never held in RAM or VRAM.
rem
rem  Usage:
rem    ZZZ_LLAMA_QWEN4_Q6_K_XL.bat            start the server, foreground
rem    ZZZ_LLAMA_QWEN4_Q6_K_XL.bat check      run the checks, print the command
rem    extra arguments are passed through:  ZZZ_LLAMA_QWEN4_Q6_K_XL.bat --temp 0.7
rem
rem  Measured here (RTX 5090 32 GB, 64 GB RAM, build b12977): ~4 min to load
rem  from D:, ~105 tok/s prompt, ~11-20 tok/s generation.
rem ===========================================================================

set "ROOT=%~dp0"
set "MODE=%~1"

rem ---- the model this file starts (absolute, on D:) --------------------------
set "GGUFDIR=D:\AI\ZZ_models\qwen4-35b-ud6-unsloth"
set "MODEL=%GGUFDIR%\Qwen4-35B-A3B-UD-Q6_K_XL-00001-of-00002.gguf"
set "SHARD2=%GGUFDIR%\Qwen4-35B-A3B-UD-Q6_K_XL-00002-of-00002.gguf"
rem Exact release sizes - a short file means a broken/resumed download.
set "MODEL_BYTES=30450999392"
set "SHARD2_BYTES=21760487616"

rem ---- serving knobs -------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
set "CTX=262144"
set "KVK=q8_0"
set "KVV=q8_0"
set "TEMP=0.4"
set "THREADS=22"
set "THREADSB=40"
set "NGL=99"
set "NCMOE=7"
set "PARALLEL=1"
set "ALIAS=qwen4-35b-a3b-q6-k-xl"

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
    echo  [x] Model shard 1 missing: %MODEL%
    pause
    exit /b 2
)
if not exist "%SHARD2%" (
    echo  [x] Model shard 2 missing: %SHARD2%
    echo      llama.cpp needs BOTH shards; pass shard 1, it finds this one itself.
    pause
    exit /b 2
)
set "GOT1=0"
for %%f in ("%MODEL%") do set "GOT1=%%~zf"
set "GOT2=0"
for %%f in ("%SHARD2%") do set "GOT2=%%~zf"
if not "%GOT1%"=="%MODEL_BYTES%" (
    echo  [x] %MODEL%
    echo      is !GOT1! bytes, the release shard is %MODEL_BYTES%. Partial download.
    pause
    exit /b 2
)
if not "%GOT2%"=="%SHARD2_BYTES%" (
    echo  [x] %SHARD2%
    echo      is !GOT2! bytes, the release shard is %SHARD2_BYTES%. Partial download.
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

set "ARGS=-m "%MODEL%" --alias "%ALIAS%" --host %HOST% --port %PORT% -c %CTX% -ctk %KVK% -ctv %KVV% -fa on -ngl %NGL% -ncmoe %NCMOE% -t %THREADS% -tb %THREADSB% --temp %TEMP% -np %PARALLEL%"

echo.
echo  ============================================================
echo   llama-server   %ALIAS%
echo   engine     build %BUILD%   %EXE%
echo   model      %MODEL%
echo              + shard 2   ^(48.6 GiB total, 20.3 GiB of it lazy-loaded^)
echo   context    %CTX%   KV %KVK%/%KVV%   flash-attn on   temp %TEMP%
echo   cpu        -t %THREADS% generation / -tb %THREADSB% prompt
echo   gpu        -ngl %NGL%   -ncmoe %NCMOE% ^(experts of first %NCMOE% layers in RAM^)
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
