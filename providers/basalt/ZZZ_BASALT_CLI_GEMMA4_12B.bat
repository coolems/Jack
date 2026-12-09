@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Gemma 4 12B F8 endpoint (port 8081)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_GEMMA4_12B.bat - one Basalt CLI call (basalt serve) for the
rem  jesdga Gemma-4-Basalt FP8 pack (Gemma 4 12B dense, text only), nothing else.
rem
rem  This file lives in the providers\basalt root (the folder holding bin\,
rem  serve\, cli\, .venv). Paths under this folder are built from "%~dp0";
rem  the pack itself is on D: and is named absolutely at PACK / PACKJSON below.
rem
rem  - port 8081 bound to 0.0.0.0  -> broadcast on the local network.
rem    8081 is SHARED with the llama.cpp starter files in providers\llama
rem    (ZZZ_LLAMA_EUROLLM_9B, ZZZ_LLAMA_GEMMA_4_12B, ZZZ_LLAMA_GEMMA_4_E2B,
rem    ZZZ_LLAMA_QWEN_3_6_35B_A3B): those and this one all listen on 8081, so
rem    run exactly ONE of them - the port check below refuses to start a second
rem    server on the same port.
rem    8082 the 27B CLI, 8084 Flash-Next, 8087 Inkling 2 Mini, 8088 Qwen4
rem    NVFP4 - free for the other Basalt packs.
rem  - no API key by default. Set BASALT_API_KEY before calling to require one.
rem  - writes its own run config per start:
rem      cli\basalt-cli-gemma4-12b-f8.json
rem
rem  Usage:
rem    ZZZ_BASALT_CLI_GEMMA4_12B.bat          write the config, validate it,
rem                                           start the endpoint
rem    ZZZ_BASALT_CLI_GEMMA4_12B.bat check    write + validate the config,
rem                                           print the GPU plan, exit
rem
rem  Pack (jesdga/Gemma-4-Basalt on Hugging Face, .basalt format v2):
rem      Gemma-4-12B-it-F8.basalt
rem      D:\AI\ZZ_models\Basalt_gemma4_12b\Gemma-4-12B-it-F8.basalt
rem      https://huggingface.co/jesdga/Gemma-4-Basalt/resolve/main/Gemma-4-12B-it-F8.basalt
rem  PACK_BYTES below is the FINAL byte count of the released pack. The size
rem  check in the preflight is advisory only: a mismatch prints a warning and
rem  the endpoint starts anyway, so a finished download is never blocked by a
rem  stale number in this file.
rem
rem  Jack side: add it as an OpenAI endpoint http://<this PC's LAN IP>:8081/v1
rem  (Basalt also speaks the Anthropic API on the same port).
rem ===========================================================================

set "ROOT=%~dp0"
rem Optional override: run this file from anywhere and still use another root.
rem The trailing backslash matters: every path below is built as "%ROOT%bin\..."
if defined BASALT_ROOT (
    set "ROOT=%BASALT_ROOT%"
    if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\""
)
set "MODE=%~1"

rem ---- the one pack this file starts ----------------------------------------
rem Absolute, on D:. PACKJSON is the same path with forward slashes for the
rem config JSON (no escaping); PACK is the Windows form for the exists checks.
set "PACKJSON=D:/AI/ZZ_models/Basalt_gemma4_12b/Gemma-4-12B-it-F8.basalt"
set "PACK=D:\AI\ZZ_models\Basalt_gemma4_12b\Gemma-4-12B-it-F8.basalt"
rem Byte count of the released pack (jesdga HF repo: Gemma-4-12B-it-F8.basalt).
set "PACK_BYTES=14386134288"
set "PACK_GIB=13.40"

rem ---- serving knobs --------------------------------------------------------
set "PORT=8081"
set "HOST=0.0.0.0"
rem Basalt 0.7.x has no "parallel" key: slots come from the model's KV pool on
rem their own, "max-running" only caps how many requests run at once (1..64)
rem and the rest queue. 2 keeps two Jack conversations moving on one card; at
rem 1 they take turns. The batch windows are sized for this at start, so 2
rem reserves a little more VRAM than 1.
set "MAX_RUNNING=2"
rem 64K. The pack is trained to 262,144 (no rope scaling anywhere), so 65536
rem is a quarter of its window; raise MAX_CONTEXT up to 262144 if the card has
rem room at start.
set "MAX_CONTEXT=65536"
rem Gemma 4's caches: sliding-window layers keep a fixed 1,024 ring (no growth
rem with context), full-attention layers keep one cell per position and store
rem keys = values once. "fp8" halves those cells (unit-scale E4M3); "fp16"
rem keeps them unrounded. At 32 GB fp8 reaches 262,144 with 16.4 GiB free and
rem fp16 the same context with 15.2 GiB free, so 64K fits either way and fp8
rem just leaves more headroom. Other values stop the start.
set "KV=fp8"
rem One card (this machine has one). Two cards: "0,1" with GPU_MODE=peer.
set "GPU=0"
set "GPU_MODE="
rem The 12B pack is TEXT ONLY: Google's 12B image and audio inputs are not
rem converted into it, so there is no vision tower. Keep VISION empty - naming
rem a mode on a pack without a tower stops the start.
set "VISION="
rem Basalt keeps this much VRAM out of the KV pool, for the desktop.
set "VRAM_RESERVE=1024"
rem The BF16 token embedding stays in system RAM (about 2 GiB: 262,144 rows x
rem 3,840 x 2 bytes) plus the engine's host buffers.
set "RAM_RESERVE=8192"
rem Speculation: EMPTY means the pack's own default - Google's assistant
rem drafter drafts its own count plus the anchor, which is what the published
rem 259 tok/s (explanation) / 223 (essay) numbers were measured with. A number
rem here caps that verify window instead, and "0" or "1" turns drafting off.
set "SPEC="
rem Default temperature for requests that leave the field out. A request's own
rem "temperature" always wins over this.
set "TEMPERATURE=1"
rem Thinking is on by default in this pack (a <|think|> system turn, the reply
rem in a thought channel). "none" keeps the answer in message.content, the same
rem way the llama Gemma starter files run with reasoning off. Empty = leave the
rem template's default (thinking on).
set "REASONING=none"
set "ALIAS=gemma-4-12b-basalt-f8"
rem Refuse to start when the machine cannot hold the pack's RAM side plus
rem buffers (the embedding and host buffers - the weights sit on the card).
set "NEED_FREE_MIB=6144"

set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-gemma4-12b-f8.json"

set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% & pause & exit /b 2 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      The download is not finished yet ^(or the file has another name^).
    echo      Folder: D:\AI\ZZ_models\Basalt_gemma4_12b\
    echo      Source: https://huggingface.co/jesdga/Gemma-4-Basalt/tree/main
    pause
    exit /b 2
)

set "GOT_BYTES=0"
for %%f in ("%PACK%") do set "GOT_BYTES=%%~zf"
if not "%GOT_BYTES%"=="%PACK_BYTES%" (
    echo  [warn] %PACK%
    echo         is %GOT_BYTES% bytes, the release pack is %PACK_BYTES% ^(%PACK_GIB% GiB^).
    echo         Different or partial file - starting anyway.
)

rem ---- CUDA 13 runtime DLLs must resolve on PATH ----------------------------
where cudart64_13.dll >nul 2>nul
if errorlevel 1 (
    echo  [x] cudart64_13.dll not found on PATH. Basalt needs CUDA 13.
    echo      Add C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.0\bin\x64 to PATH.
    pause
    exit /b 2
)

rem ---- the run config (paths inside it are relative to the config file) -----
rem The model path here is absolute, which the server accepts: a relative path
rem would be resolved against cli\ and cannot reach another drive.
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
if defined VISION >> "%CFG%" echo     "vision": "%VISION%",
>> "%CFG%" echo     "fit-max-tokens": true,
>> "%CFG%" echo     "max-running": %MAX_RUNNING%,
if defined REASONING >> "%CFG%" echo     "reasoning-effort": "%REASONING%",
>> "%CFG%" echo     "temperature": %TEMPERATURE%
>> "%CFG%" echo   }],
>> "%CFG%" echo   "engine": {
>> "%CFG%" echo     "vram-reserve-mib": %VRAM_RESERVE%,
>> "%CFG%" echo     "ram-reserve-mib": %RAM_RESERVE%
if defined SPEC >> "%CFG%" echo     , "spec": %SPEC%
>> "%CFG%" echo   },
>> "%CFG%" echo   "server": { "host": "%HOST%", "port": %PORT% }
>> "%CFG%" echo }

"%PY%" -c "import json,sys; json.load(open(sys.argv[1], encoding='utf-8-sig')); print('[OK] run config valid JSON:', sys.argv[1])" "%CFG%" 2>nul
if errorlevel 1 (
    echo  [x] The run config written to %CFG% is not valid JSON - fix it before starting.
    pause
    exit /b 4
)

rem ---- enough free RAM for the pack's RAM side? ------------------------------
set "FREE_MIB="
for /f "tokens=1 delims=" %%a in ('powershell -NoProfile -Command "[int]((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024)"') do set "FREE_MIB=%%a"
if defined FREE_MIB if %FREE_MIB% LSS %NEED_FREE_MIB% (
    echo  [x] Only %FREE_MIB% MiB of RAM free - this endpoint wants ~%NEED_FREE_MIB% MiB.
    echo      Close the other model servers ^(llama on 8081, the Basalt CLIs^) first, then run again.
    pause
    exit /b 6
)

rem ---- is the port free? ----------------------------------------------------
for /f "tokens=5" %%a in ('netstat -ano ^| findstr LISTENING ^| findstr ":%PORT%"') do (
    echo  [x] Port %PORT% is already taken by PID %%a - a llama.cpp server or another Basalt CLI.
    echo      Stop it first, then start this one:
    echo        taskkill /PID %%a /F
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
echo   pack       %PACK%   (%PACK_GIB% GiB, FP8, text only)
echo   cards      %GPU%   mode %GPU_MODE%   context %MAX_CONTEXT%   max-running %MAX_RUNNING%
echo   kv %KV%   spec %SPEC%   vision %VISION%   reasoning %REASONING%
echo   reserves   vram %VRAM_RESERVE% MiB   ram %RAM_RESERVE% MiB
echo   api key    %BASALT_API_KEY%
echo   listening  http://%HOST%:%PORT%   local network: http://%LANIP%:%PORT%
echo   OpenAI     http://%LANIP%:%PORT%/v1   (also Anthropic API)
echo   config     %CFG%
echo   note       port %PORT% is shared with the llama.cpp starter files - run one model
echo   speed      ~259 tok/s explanation / ~223 essay (published: RTX 5090 400 W,
echo              fp8 KV, drafter on, 262,144 ctx) - not measured on this box
echo   engine log %USERPROFILE%\.cache\basalt\ (per-model hash folder)\engine.log
echo  ============================================================
echo.

if /i "%MODE%"=="check" (
    echo  [check] config written and validated - engine probe:
    "%EXE%" --gpu-plan --model "%PACK%" --max-context %MAX_CONTEXT% --kv %KV% --ram-reserve-mib %RAM_RESERVE%
    echo  [check] done - nothing started.
    exit /b 0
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

echo.
echo  Basalt server exited (code %ERRORLEVEL%).
pause
endlocal
