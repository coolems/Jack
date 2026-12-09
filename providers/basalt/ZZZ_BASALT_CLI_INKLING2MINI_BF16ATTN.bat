@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Inkling-2-Mini NVFP4-MX8 BF16-ATTN endpoint (port 8087)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_INKLING2MINI_BF16ATTN.bat - one Basalt CLI call (basalt
rem  serve) for the harshav Inkling-2-Mini NVFP4-MX8-BF16-ATTN pack.
rem
rem  This file lives in the providers\basalt root (the folder holding bin\,
rem  serve\, cli\, .venv). Paths under this folder are built from "%~dp0";
rem  the pack itself is on D: and is named absolutely at PACK / PACKJSON below.
rem
rem  - port 8087 bound to 0.0.0.0  -> broadcast on the local network
rem    (8087 and 8088 are the two Qwen4 CLIs already in this folder; the other
rem     ports named in those headers are 8081 Strata, 8082 the 27B CLI, 8083 the
rem     looped node, 8084 Flash-Next 256k, 8085 the EDUPEX teacher - 8087 is
rem     this one)
rem  - no API key by default. Set BASALT_API_KEY before calling to require one.
rem  - writes its own run config per start:
rem      cli\basalt-cli-inkling-2-mini-bf16attn.json
rem
rem  Usage:
rem    ZZZ_BASALT_CLI_INKLING2MINI_BF16ATTN.bat        write the config,
rem                                                   validate it, start it
rem    ZZZ_BASALT_CLI_INKLING2MINI_BF16ATTN.bat check  write + validate the
rem                                                   config, print the GPU
rem                                                   plan, exit
rem
rem  Pack: https://huggingface.co/harshav/Inkling-2-Mini-Basalt
rem        Inkling-2-Mini-NVFP4-MX8-BF16-ATTN.basalt, about 18.82 GiB.
rem  It is the official Inkling 2 Mini release repacked: routed experts of
rem  layers 0-19 as the release's NVFP4 codes and of layers 20-23 as its MXFP8
rem  codes, but its attention, gate, short-convolution and output projections
rem  are BF16 instead of the jesdga pack's Q8_0 (hence the larger file).
rem
rem  IMPORTANT - engine support: stock Basalt 0.7.1 documents only the Q8_0
rem  trunk form of this model (docs\models\inkling2.md). The BF16 attention
rem  projections of this pack need an engine build that accepts them; if the
rem  engine refuses the pack at load, that is why, and the fix is the patched
rem  build - not a flag in this file.
rem
rem  PACK_BYTES is 0 = unknown: the size check is skipped until the exact byte
rem  count of the finished download is filled in here. It is advisory anyway -
rem  a mismatch warns and the endpoint starts regardless.
rem
rem  Model notes that shape the knobs below (docs\models\inkling2.md):
rem  - 24 layers, 2,304 wide, the core layer block run three times (48 visits a
rem    token), 128 experts per layer top 8, 1M context ceiling.
rem  - No n-gram (PLE) table anywhere in the model, so this file sets no
rem    ple-io / ple-row-cache / ple-inflight - those are Qwen4/DeepSeek/Hy4.
rem  - Per position: 32 KiB at --kv fp16, 18 KiB int8, 16 KiB fp8, 10 KiB nvfp4.
rem    fp8 at 1M context is the setting Basalt measured on an RTX 5090 (28.4 GB
rem    awake with images on the card), so that is what this file uses.
rem  - The pack carries the vision encoder and the DSpark drafter: the engine
rem    drafts on its own (--spec caps the window, 8 is its default for this
rem    model) and pictures are handled with vision dynamic.
rem  - The token embedding stays in page-locked RAM on purpose.
rem
rem  Jack side: add it as an OpenAI endpoint http://<this PC's LAN IP>:8087/v1
rem  (Basalt also speaks the Anthropic API on the same port).
rem ===========================================================================

set "ROOT=%~dp0"
rem Optional override: run this file from anywhere and still use another root.
rem The trailing backslash matters: every path below is built as "%ROOT%bin\..."
if defined BASALT_ROOT (
    set "ROOT=%BASALT_ROOT%"
    if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\"
)
set "MODE=%~1"

rem ---- the one pack this file starts ----------------------------------------
rem Absolute, on D:. PACKJSON is the same path with forward slashes for the
rem config JSON (no escaping); PACK is the Windows form for the exists checks.
set "PACKJSON=D:/AI/ZZ_models/Basalt_inkling2mini/Inkling-2-Mini-NVFP4-MX8-BF16-ATTN.basalt"
set "PACK=D:\AI\ZZ_models\Basalt_inkling2mini\Inkling-2-Mini-NVFP4-MX8-BF16-ATTN.basalt"
rem 0 = exact byte count not known yet (download still running): no size check.
set "PACK_BYTES=0"
set "PACK_GIB=18.82"

rem ---- serving knobs --------------------------------------------------------
set "PORT=8087"
set "HOST=0.0.0.0"
rem Basalt 0.7.1 makes as many slots as fit beside one conversation of the whole
rem MAX_CONTEXT, up to this cap, and the start log says how many it made.
rem "max-running" only caps how many requests run at once (1..64).
set "MAX_RUNNING=4"
rem The model's native ceiling: 1,024 to 1,048,576. At kv fp8 this is the
rem setting Basalt measured on an RTX 5090 (28.4 GB awake, needles found at
rem 131K and 400K). The BF16 attention forms in this pack add about 0.55 GiB to
rem the dense side, so if the load refuses the context it names the largest one
rem that fits - drop to 524288 here and rerun.
set "MAX_CONTEXT=1048576"
rem fp16 | int8 | fp8 | nvfp4. fp8 keeps the 1M pool affordable on one card;
rem nvfp4 is smaller again (10 KiB a position) at a measured quality cost.
set "KV=fp8"
rem One card (this machine has one). Two cards: "0,1" with GPU_MODE=peer.
set "GPU=0"
set "GPU_MODE="
rem dynamic keeps no card memory when no picture is in the request; the encoder
rem borrows its region from the experts for the turn and gives it back.
set "VISION=dynamic"
rem Basalt keeps this much VRAM out of the KV pool, for the desktop and the
rem encoder. Raise it if the desktop flickers, lower it if the engine plans
rem fewer cells than MAX_CONTEXT.
set "VRAM_RESERVE=1024"
rem RAM left free for the rest of the system. Above it the engine holds the
rem page-locked embedding, its host buffers and, when the caches grow, the
rem experts that have to leave the card.
set "RAM_RESERVE=8192"
rem 8 = the engine's own default for this model (its DSpark drafter).
set "SPEC=8"
rem Default temperature for requests that leave the field out (the pack's own
rem default is 1.0). A request's own "temperature" always wins over this.
set "TEMPERATURE=0.6"
set "ALIAS=inkling-2-mini-basalt-bf16attn"
rem Refuse to start when the machine cannot hold the RAM side plus buffers
rem (embedding, host buffers, the CPU expert pool's workers).
set "NEED_FREE_MIB=12288"

set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-inkling-2-mini-bf16attn.json"
set "PROF=%ROOT%data\profiles\inkling2-24x128.prof"

set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% & pause & exit /b 2 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      The download is not finished yet ^(or the file has another name^).
    echo      Folder: D:\AI\ZZ_models\Basalt_inkling2mini\
    echo      Source: https://huggingface.co/harshav/Inkling-2-Mini-Basalt/tree/main
    pause
    exit /b 2
)
if not exist "%PROF%" (
    echo  [warn] Spill profile missing: %PROF%
    echo         Experts that leave the card would have no shipped order to follow.
)

set "GOT_BYTES=0"
for %%f in ("%PACK%") do set "GOT_BYTES=%%~zf"
echo  [i] pack on disk: !GOT_BYTES! bytes  ^(!PACK_GIB! GiB when complete^)
if not "%PACK_BYTES%"=="0" if not "!GOT_BYTES!"=="%PACK_BYTES%" (
    echo  [warn] %PACK%
    echo         is !GOT_BYTES! bytes, the recorded pack is %PACK_BYTES% ^(%PACK_GIB% GiB^).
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
>> "%CFG%" echo     "vision": "%VISION%",
>> "%CFG%" echo     "fit-max-tokens": true,
>> "%CFG%" echo     "max-running": %MAX_RUNNING%,
>> "%CFG%" echo     "temperature": %TEMPERATURE%
>> "%CFG%" echo   }],
>> "%CFG%" echo   "engine": {
>> "%CFG%" echo     "vram-reserve-mib": %VRAM_RESERVE%,
>> "%CFG%" echo     "ram-reserve-mib": %RAM_RESERVE%,
>> "%CFG%" echo     "spec": %SPEC%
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
    echo      Close the other model servers ^(Strata CLI, Basalt CLIs^) first, then run again.
    pause
    exit /b 6
)

rem ---- is the port free? ----------------------------------------------------
for /f "tokens=5" %%a in ('netstat -ano ^| findstr LISTENING ^| findstr ":%PORT%"') do (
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
echo   pack       %PACK%   (%PACK_GIB% GiB)
echo   pack note  BF16 attention - needs an engine build with BF16-ATTN support
echo   cards      %GPU%   mode %GPU_MODE%   context %MAX_CONTEXT%   max-running %MAX_RUNNING%
echo   kv %KV%   spec %SPEC%   vision %VISION%
echo   reserves   vram %VRAM_RESERVE% MiB   ram %RAM_RESERVE% MiB
echo   api key    %BASALT_API_KEY%
echo   listening  http://%HOST%:%PORT%   local network: http://%LANIP%:%PORT%
echo   OpenAI     http://%LANIP%:%PORT%/v1   (also Anthropic API)
echo   config     %CFG%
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
