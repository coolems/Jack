@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen4-35B-A3B MXFP8 (port 8082)

rem  ZZZ_BASALT_CLI_QWEN4_MXFP8.bat - Basalt serve for Qwen4-35B-A3B-MXFP8.basalt.
rem  Usage:  <this file>          write config, start the server
rem          <this file> check    write config, print the GPU plan, exit
rem  Env:    BASALT_ROOT=<dir>   run another checkout   BASALT_API_KEY=<key>   Bearer key on /v1/*
rem  Pack:   C:\Transfer\Models\Basalt_qwen4_big\Qwen4-35B-A3B-MXFP8.basalt (.basalt v2, 57.62 GiB)
rem  Docs:   docs\models\qwen4-35b-a3b.md, docs\configuration\index.md,
rem          docs\configuration\sampling.md, docs\configuration\gpus.md

set "ROOT=%~dp0"
if defined BASALT_ROOT ( set "ROOT=%BASALT_ROOT%" & if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\%" )
set "MODE=%~1"

rem ---- pack ----------------------------------------------------------------
set "PACKJSON=C:/Transfer/Models/Basalt_qwen4_big/Qwen4-35B-A3B-MXFP8.basalt"
set "PACK=C:\Transfer\Models\Basalt_qwen4_big\Qwen4-35B-A3B-MXFP8.basalt"
set "PACK_BYTES=61871688510"
set "PACK_GIB=57.62"

rem ---- knobs ---------------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
set "ALIAS=qwen4-35b-a3b-basalt-mxfp8"
set "MAX_RUNNING=1"
rem MXFP8 is the 96 GB card pack: with these flags --gpu-plan keeps 4947 of 10240
rem routed experts on the 32 GB card (48%), the rest are read from RAM.
set "MAX_CONTEXT=524288"
set "KV=int8"
set "GPU=0"
set "GPU_MODE="
set "VISION=dynamic"
set "VRAM_RESERVE=4096"
set "RAM_RESERVE=8192"
set "SPEC=8"
rem direct reads the Q8_0 n-gram table from the SSD; ram locks ~20.3 GiB pinned.
set "PLE_IO=direct"
rem heartbeat timeout: an SSD expert read can run past the 60 s default (#1076).
set "STALL_SECONDS=180"
set "TEMPERATURE=1"
rem presence 1.5 over a 600-token window is the value measured here to break this
rem pack's phrase loops (the model file's own window is 64).
set "PRESENCE=1.5"
set "PENALTY_LAST_N=600"
rem answer-room: auto (engine default) keeps a quarter of the request's output cap
rem for the answer and cuts thinking early; 0 = no reserve, N = fixed reserve.
set "ANSWER_ROOM=0"
rem = --gpu-plan host.total (32437 MiB) + RAM_RESERVE (8192), rounded up.
set "NEED_FREE_MIB=40960"
rem PREWARM=0 = engine only.
set "PREWARM=1"
set "PREWARM_BLOCK_MIB=8"
set "PREWARM_THREADS=4"
set "PREWARM_AHEAD_MIB=1024"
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
if not "%GOT_BYTES%"=="%PACK_BYTES%" echo  [warn] %PACK% is %GOT_BYTES% bytes, this file expects %PACK_BYTES% ^(%PACK_GIB% GiB^) - starting anyway.

rem CUDA 13 cuBLAS: the runtime is linked into basalt.exe since 0.8.0; cuBLAS is
rem loaded on first use, so these two DLLs must be on PATH.
where cublas64_13.dll >nul 2>nul || (
    echo  [x] cublas64_13.dll not found on PATH. Basalt needs CUDA 13 cuBLAS.
    echo      Add C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.0\bin\x64 to PATH.
    pause
    exit /b 2
)
where cublasLt64_13.dll >nul 2>nul || (
    echo  [x] cublasLt64_13.dll not found on PATH. Basalt needs CUDA 13 cuBLASLt.
    echo      Add C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.0\bin\x64 to PATH.
    pause
    exit /b 2
)

rem ---- the run config (JSON, written fresh on every start) ------------------
rem answer-room is "auto" or a whole number: quote it only when it is auto.
set "ANSWER_ROOM_JSON=%ANSWER_ROOM%"
if /i "%ANSWER_ROOM%"=="auto" set "ANSWER_ROOM_JSON="auto""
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
>> "%CFG%" echo     "penalty-last-n": %PENALTY_LAST_N%,
>> "%CFG%" echo     "answer-room": %ANSWER_ROOM_JSON%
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
if errorlevel 1 ( echo  [x] The run config written to %CFG% is not valid JSON - fix it before starting. & pause & exit /b 4 )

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
echo  ====  %ALIAS%  ====
echo   engine   v%ENGINEV%  %EXE%
echo   pack     %PACK%  ^(%PACK_GIB% GiB^)
echo   cards    %GPU%  mode %GPU_MODE%  context %MAX_CONTEXT%  max-running %MAX_RUNNING%
echo   kv %KV%  spec %SPEC%  vision %VISION%  ple-io %PLE_IO%  stall %STALL_SECONDS%s
echo   sampling temp %TEMPERATURE%  presence %PRESENCE%  last-n %PENALTY_LAST_N%  answer-room %ANSWER_ROOM%
echo   reserves vram %VRAM_RESERVE% MiB  ram %RAM_RESERVE% MiB  need free %NEED_FREE_MIB% MiB
if /i "%PREWARM%"=="0" ( echo   prewarm  off ) else ( echo   prewarm  %PREWARM_BLOCK_MIB% MiB x%PREWARM_THREADS% streams, %PREWARM_AHEAD_MIB% MiB ahead, log cli\prewarm.log )
echo   api key  %BASALT_API_KEY%
echo   listen   http://%HOST%:%PORT%   LAN http://%LANIP%:%PORT%   ^(OpenAI + Anthropic^)
echo   config   %CFG%   log %USERPROFILE%\.cache\basalt\^<id^>\engine.log
echo.

if /i "%MODE%"=="check" (
    set "PLAN_ARGS=--gpu-plan --model "%PACK%" --gpu %GPU% --max-context %MAX_CONTEXT% --kv %KV% --ple-io %PLE_IO% --vram-reserve-mib %VRAM_RESERVE% --ram-reserve-mib %RAM_RESERVE%"
    if defined GPU_MODE set "PLAN_ARGS=!PLAN_ARGS! --gpu-mode %GPU_MODE%"
    echo  [check] config written and validated - engine probe:
    "%EXE%" !PLAN_ARGS!
    if errorlevel 1 ( echo  [x] gpu-plan probe failed ^(exit !ERRORLEVEL!^) - see the message above. & pause & exit /b 7 )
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
if defined BASALT_API_KEY ( "%EXE%" serve --config "%CFG%" --python "%PY%" --api-key "%BASALT_API_KEY%" ) else ( "%EXE%" serve --config "%CFG%" --python "%PY%" )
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
