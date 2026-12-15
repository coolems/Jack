@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen4-35B-A3B MXFP8 (port 8082)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_QWEN4_MXFP8.bat - Basalt serve for the 8-bit MXFP8 Qwen4 pack.
rem
rem  Usage:  ZZZ_BASALT_CLI_QWEN4_MXFP8.bat          write config, start server
rem          ZZZ_BASALT_CLI_QWEN4_MXFP8.bat check    write config, print GPU plan, exit
rem  Env:    BASALT_ROOT=<dir>   run from another checkout of this folder
rem          BASALT_API_KEY=<key> require a Bearer key on /v1/*
rem  Pack:   C:\Transfer\Models\Basalt_qwen4_big\Qwen4-35B-A3B-MXFP8.basalt
rem          (jesdga/Qwen4-35B-A3B-Basalt on Hugging Face, .basalt v2, 57.62 GiB)
rem  Docs:   providers\basalt\docs\ (configuration.md, models\qwen4-35b-a3b.md,
rem          sampling.md, running.md)
rem ===========================================================================

set "ROOT=%~dp0"
if defined BASALT_ROOT (
    set "ROOT=%BASALT_ROOT%"
    if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\%"
)
set "MODE=%~1"

rem ---- the one pack this file starts ----------------------------------------
set "PACKJSON=C:/Transfer/Models/Basalt_qwen4_big/Qwen4-35B-A3B-MXFP8.basalt"
set "PACK=C:\Transfer\Models\Basalt_qwen4_big\Qwen4-35B-A3B-MXFP8.basalt"
set "PACK_BYTES=61871688510"
set "PACK_GIB=57.62"

rem ---- server ---------------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
set "ALIAS=qwen4-35b-a3b-basalt-mxfp8"
rem 0.7.x has no "parallel": slots come from the KV pool, this only caps how many
rem requests run at once (1..64, the rest queue). The spilled experts make each
rem extra slot cost more on this pack, so 1.
set "MAX_RUNNING=1"
rem Native ceiling 1,048,576. 512k of int8 KV is ~6 GiB next to 33.2 GB of experts
rem on a 32 GB card. Lower this first if the start log shows fewer cells planned.
set "MAX_CONTEXT=524288"
rem fp16 | int8 | q4_0 | k8v4 | k8v5 | nvfp4. int8 is the pack's recommendation.
set "KV=int8"
set "GPU=0"
set "GPU_MODE="
rem dynamic = in-engine encoder borrows expert-cache slots (no standing VRAM);
rem off = text only; cpu or a GPU number = sidecar encoder.
set "VISION=dynamic"
rem VRAM kept out of the KV pool (desktop + dynamic vision); lower it if the plan
rem shows fewer cells than MAX_CONTEXT, raise it if the desktop flickers.
set "VRAM_RESERVE=4096"
rem Free RAM the engine keeps (and the serve RAM guard holds). Keep the start
rem log's "RAM x GiB free" above RAM_RESERVE + 6144 or lower resident-budget-gib.
set "RAM_RESERVE=8192"
rem Preflight floor: free RAM needed before the start (32 GB card keeps ~24 GiB of
rem the 33.2 GB of experts, the rest streams from the RAM tier).
set "NEED_FREE_MIB=24576"
set "SPEC=8"
rem Request defaults for any field a request leaves out (a request's own wins):
rem   temperature 1.0, presence 1.5, penalty window 600.
rem This pack loops (a phrase or token cycle it keeps redrawing) and temperature
rem alone does not break it: presence-penalty 1.5 over a 600-token window is the
rem value measured here to stop the loop. The model file's own window is 64,
rem which is too short - a penalty over it only covers a phrase and the pack
rem restarts the same sentence just past it. 0 turns presence off.
set "TEMPERATURE=1"
set "PRESENCE=1.5"
set "PENALTY_LAST_N=600"
rem n-gram table is Q8_0 (~20.3 GiB): direct reads rows from the SSD (no RAM),
rem ram locks all of it page-locked (faster, only with the RAM to spare).
set "PLE_IO=direct"
rem Engine heartbeat timeout (default 60 s): a prompt layer reading experts from
rem the SSD can take longer than a decode step, and at 60 s the engine is ended
rem mid-read and restarted (#1076). Raised for this pack.
set "STALL_SECONDS=180"

rem ---- big-block prewarm of the pack ----------------------------------------
rem basalt.exe reads the pack in small requests (~300-350 MB/s on this drive);
rem 8 MiB blocks from several streams measure 0.8-3.0 GB/s. pack_prewarm.py
rem streams the pack PREWARM_AHEAD_MIB in front of the engine's own read counter
rem so the engine reads out of the OS file cache. Stops by itself; log is
rem cli\prewarm.log. PREWARM=0 = engine only.
set "PREWARM=1"
set "PREWARM_BLOCK_MIB=8"
set "PREWARM_THREADS=4"
set "PREWARM_AHEAD_MIB=1024"
rem Must stay ABOVE RAM_RESERVE, or the warm-up starves the serve RAM guard.
set "PREWARM_MIN_FREE_MIB=12288"
set "PREWARM_MAX_MINUTES=30"

set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-qwen4-35b-a3b-basalt-mxfp8.json"

set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% & pause & exit /b 2 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      Download: https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt/tree/main
    pause
    exit /b 2
)

set "GOT_BYTES=0"
for %%f in ("%PACK%") do set "GOT_BYTES=%%~zf"
if not "%GOT_BYTES%"=="%PACK_BYTES%" (
    echo  [warn] %PACK% is %GOT_BYTES% bytes, this file expects %PACK_BYTES% ^(%PACK_GIB% GiB^)
    echo         - different or partial file, starting anyway.
)

rem ---- CUDA 13 runtime DLLs must resolve on PATH ----------------------------
where cudart64_13.dll >nul 2>nul
if errorlevel 1 (
    echo  [x] cudart64_13.dll not found on PATH. Basalt needs CUDA 13.
    echo      Add C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.0\bin\x64 to PATH.
    pause
    exit /b 2
)

rem ---- the run config (JSON, written fresh on every start) ------------------
if not exist "%CLI%" mkdir "%CLI%"

> "%CFG%" echo {
>> "%CFG%" echo   "version": 2,
>> "%CFG%" echo   "models": [{
>> "%CFG%" echo     "model": "%PACKJSON%",
>> "%CFG%" echo     "alias": "%ALIAS%",
>> "%CFG%" echo     "gpu": "%GPU%",
if defined GPU_MODE >> "%CFG%" echo     "gpu-mode": "%GPU_MODE%",
>> "%CFG%" echo     "kv": "%KV%",
>> "%CFG%" echo     "max-context": %MAX_CONTEXT%,
>> "%CFG%" echo     "vision": "%VISION%",
>> "%CFG%" echo     "fit-max-tokens": true,
>> "%CFG%" echo     "max-running": %MAX_RUNNING%,
>> "%CFG%" echo     "temperature": %TEMPERATURE%,
>> "%CFG%" echo     "presence-penalty": %PRESENCE%,
>> "%CFG%" echo     "penalty-last-n": %PENALTY_LAST_N%
>> "%CFG%" echo   }],
>> "%CFG%" echo   "engine": {
>> "%CFG%" echo     "vram-reserve-mib": %VRAM_RESERVE%,
>> "%CFG%" echo     "ram-reserve-mib": %RAM_RESERVE%,
>> "%CFG%" echo     "spec": %SPEC%,
>> "%CFG%" echo     "stall-seconds": %STALL_SECONDS%,
>> "%CFG%" echo     "ple-io": "%PLE_IO%"
>> "%CFG%" echo   },
>> "%CFG%" echo   "server": { "host": "%HOST%", "port": %PORT% }
>> "%CFG%" echo }

"%PY%" -c "import json,sys; json.load(open(sys.argv[1], encoding='utf-8-sig')); print('[OK] run config valid JSON:', sys.argv[1])" "%CFG%" 2>nul
if errorlevel 1 (
    echo  [x] The run config written to %CFG% is not valid JSON - fix it before starting.
    pause
    exit /b 4
)

rem ---- enough free RAM for the experts that spill out of VRAM? --------------
set "FREE_MIB="
for /f "tokens=1 delims=" %%a in ('powershell -NoProfile -Command "[int]((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024)"') do set "FREE_MIB=%%a"
if defined FREE_MIB if %FREE_MIB% LSS %NEED_FREE_MIB% (
    echo  [x] Only %FREE_MIB% MiB of RAM free - this endpoint wants ~%NEED_FREE_MIB% MiB.
    echo      Close the other model servers ^(other Basalt CLIs, Strata^) first.
    pause
    exit /b 6
)

rem ---- is the port free? ----------------------------------------------------
for /f "tokens=5" %%a in ('netstat -ano ^| findstr LISTENING ^| findstr ":%PORT% "') do (
    echo  [x] Port %PORT% is already taken by PID %%a. Stop that server first.
    pause
    exit /b 5
)

set "LANIP="
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i "IPv4"') do if not defined LANIP set "LANIP=%%a"
if defined LANIP set "LANIP=!LANIP: =!"

echo.
echo  ============================================================
echo   Basalt CLI endpoint  -  %ALIAS%
echo   engine     v%ENGINEV%   %EXE%
echo   pack       %PACK%   ^(%PACK_GIB% GiB^)
echo   cards      %GPU%   mode %GPU_MODE%   context %MAX_CONTEXT%   max-running %MAX_RUNNING%
echo   kv %KV%   spec %SPEC%   vision %VISION%   ple-io %PLE_IO%   stall %STALL_SECONDS%s
echo   sampling   temp %TEMPERATURE%   presence-penalty %PRESENCE%   penalty-last-n %PENALTY_LAST_N%
echo   reserves   vram %VRAM_RESERVE% MiB   ram %RAM_RESERVE% MiB
if /i not "%PREWARM%"=="0" echo   prewarm    %PREWARM_BLOCK_MIB% MiB x%PREWARM_THREADS% streams, %PREWARM_AHEAD_MIB% MiB ahead, log cli\prewarm.log
if /i "%PREWARM%"=="0" echo   prewarm    off
echo   api key    %BASALT_API_KEY%
echo   listening  http://%HOST%:%PORT%   local network: http://%LANIP%:%PORT%
echo   OpenAI     http://%LANIP%:%PORT%/v1   ^(also Anthropic API^)
echo   config     %CFG%
echo   engine log %USERPROFILE%\.cache\basalt\^<id^>\engine.log
echo  ============================================================
echo.

if /i "%MODE%"=="check" (
    echo  [check] config written and validated - engine probe:
    "%EXE%" --gpu-plan --model "%PACK%" --max-context %MAX_CONTEXT% --kv %KV% --ram-reserve-mib %RAM_RESERVE%
    echo  [check] done - nothing started.
    exit /b 0
)

rem ---- big-block prewarm in front of the engine's small reads ---------------
if /i not "%PREWARM%"=="0" (
    if exist "%CLI%\prewarm.log" del "%CLI%\prewarm.log"
    start "basalt-prewarm" /b /low "%PY%" "%ROOT%pack_prewarm.py" --pack "%PACK%" --engine basalt.exe --block-mib %PREWARM_BLOCK_MIB% --threads %PREWARM_THREADS% --ahead-mib %PREWARM_AHEAD_MIB% --min-free-mib %PREWARM_MIN_FREE_MIB% --max-minutes %PREWARM_MAX_MINUTES% --log "%CLI%\prewarm.log"
    echo  prewarm    streaming the pack to the file cache beside the load
)

rem ---- the CLI call (foreground; the server runs as a child of basalt.exe) --
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONHOME="
set "PYTHONPATH="
cd /d "%ROOT%"

if defined BASALT_API_KEY (
    "%EXE%" serve --config "%CFG%" --python "%PY%" --api-key "%BASALT_API_KEY%"
) else (
    "%EXE%" serve --config "%CFG%" --python "%PY%"
)
set "RC=%ERRORLEVEL%"

echo.
echo  Basalt server exited (code %RC%).
if not "%RC%"=="0" (
    set "ENGLOG="
    for /f "delims=" %%f in ('powershell -NoProfile -Command "Get-ChildItem -Path (Join-Path $env:USERPROFILE '.cache\basalt') -Recurse -Filter engine.log -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName"') do set "ENGLOG=%%f"
    if defined ENGLOG (
        echo  engine log: !ENGLOG!
        powershell -NoProfile -Command "Get-Content -Tail 15 -LiteralPath '!ENGLOG!'"
    ) else (
        echo  no engine.log found under %USERPROFILE%\.cache\basalt
    )
)
pause
endlocal
