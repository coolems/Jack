@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen4-35B-A3B Basalt MXFP8 endpoint (port 8082)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_QWEN4_MXFP8.bat - one Basalt CLI call (basalt serve) for the
rem  jesdga Qwen4-35B-A3B-Basalt MXFP8 (8-bit) pack, nothing else.
rem
rem  This file lives in the providers\basalt root (the folder holding bin\,
rem  serve\, cli\, .venv). Paths under this folder are built from "%~dp0";
rem  the pack itself is on C: and is named absolutely at PACK / PACKJSON below.
rem
rem  - port 8082 bound to 0.0.0.0  -> broadcast on the local network
rem    (8081 the Qwen3.8-Flash-Next NVFP4-DQ6_K CLI, 8082 this one, 8084 the
rem     Flash-Next IQ3 256k CLI, 8086 the Qwen4 Uncensored NVFP4 CLI, 8087 the
rem     Inkling 2 Mini CLI, 8088 the Qwen4 NVFP4 CLI)
rem  - no API key by default. Set BASALT_API_KEY before calling to require one.
rem  - writes its own run config per start:
rem      cli\basalt-cli-qwen4-35b-a3b-basalt-mxfp8.json
rem  - speeds up the load itself: PREWARM=1 (the default) starts
rem    pack_prewarm.py beside the engine, which streams this pack in 8 MiB blocks
rem    and keeps the OS file cache a fixed lead in front of the engine's own small
rem    reads (its progress goes to cli\prewarm.log). PREWARM=0 = engine only, the
rem    start-up behaviour before this file grew the prewarm.
rem
rem  Usage:
rem    ZZZ_BASALT_CLI_QWEN4_MXFP8.bat          write the config, validate it,
rem                                            start the endpoint
rem    ZZZ_BASALT_CLI_QWEN4_MXFP8.bat check    write + validate the config,
rem                                            print the GPU plan, exit
rem
rem  Pack (jesdga/Qwen4-35B-A3B-Basalt on Hugging Face, .basalt format v2):
rem  the 8-bit sibling of the NVFP4 pack - MXFP8 routed experts (E4M3 codes,
rem  a UE8M0 scale per 32 values), Q8_0 attention/GDN/shared-expert
rem  projections, int8 hyper-connections and output head, a Q8_0 n-gram table.
rem  Downloaded to
rem      C:\Transfer\Models\Basalt_qwen4_big\Qwen4-35B-A3B-MXFP8.basalt
rem  PACK_BYTES below is the byte count the download finished at.
rem  The size check in the preflight is advisory only: a mismatch prints a
rem  warning and the endpoint starts anyway, so a finished download is never
rem  blocked by a stale number in this file.
rem
rem  Model notes that shape the knobs below (docs\models\qwen4-35b-a3b.md,
rem  docs\model-file\qwen4-35b-a3b.md, docs\precision\qwen4-35b-a3b.md):
rem  - Same architecture as the NVFP4 pack: 40 layers, 256 routed experts
rem    (top-8), native context 1,048,576, MTP and DFlash 2 drafters, vision.
rem  - The experts are 33.2 GB here against NVFP4's 16.88 GiB, so a 32 GB card
rem    holds only part of them: the rest stay in the RAM tier and stream over
rem    PCIe. MAX_CONTEXT is 512k here (the NVFP4 file's size).
rem  - Closer to BF16 than NVFP4 (KLD 0.0390 against 0.0711 on quality suite
rem    v2) and slower per token: this pack is the quality choice, the NVFP4
rem    file (8088) is the speed choice.
rem  - Decode runs MXFP8 layers on the tensor-core tiles with 16-bit
rem    activations, the prompt path on the FP8 block-scaled tensor cores,
rem    which needs a Blackwell card.
rem  - The n-gram table is Q8_0 here (~20.3 GiB), not the NVFP4 pack's 10.7 GiB
rem    IQ4_NL one. "direct" keeps it on the SSD and takes no RAM of its own;
rem    "ram" would lock all 20.3 GiB (only with that much RAM to spare).
rem  - VISION is dynamic: the pack carries the vision tower (vision/mmproj,
rem    861 MiB), so the endpoint sees images and video. Image input stages the
rem    in-engine encoder, the step that failed once here ("cannot allocate the
rem    image position table") - if it fails again, set VISION=off to go back to
rem    text only, or cpu / a GPU number to run the encoder as a sidecar.
rem
rem  Jack side: add it as an OpenAI endpoint http://<this PC's LAN IP>:8082/v1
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
rem Absolute, on C:. PACKJSON is the same path with forward slashes for the
rem config JSON (no escaping); PACK is the Windows form for the exists checks.
set "PACKJSON=C:/Transfer/Models/Basalt_qwen4_big/Qwen4-35B-A3B-MXFP8.basalt"
set "PACK=C:\Transfer\Models\Basalt_qwen4_big\Qwen4-35B-A3B-MXFP8.basalt"
rem Byte count this file was written from (finished download, 57.62 GiB).
set "PACK_BYTES=61871688510"
set "PACK_GIB=57.62"

rem ---- serving knobs --------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
rem Basalt 0.7.x removed the config key "parallel" (and --batch/--slots): slots
rem come from the model's KV pool on their own, "max-running" only caps how many
rem requests run at once (1..64), the rest queue. Two at a time: the experts
rem that spill to RAM make every extra slot cost more than on the NVFP4 pack.
set "MAX_RUNNING=1"
rem 512k cells (native ceiling is 1,048,576). Two thirds of the experts have to
rem share the card with this KV, so this is large: watch the start log to make
rem sure every cell is still planned and the resident experts stay resident.
set "MAX_CONTEXT=524288"
rem fp16 | int8 | q4_0 | k8v4 | k8v5 | nvfp4. int8 is the recommendation for
rem this model (11.8 kB a token); nvfp4 saves ~40% of it for a small KLD cost.
set "KV=int8"
rem One card (this machine has one). MXFP8 runs on a peer card too (0.7.3+),
rem but the server's pool mode still needs room for the whole model per card.
set "GPU=0"
set "GPU_MODE="
rem dynamic: the in-engine encoder borrows expert-cache slots while it reads an
rem image, so it holds no standing VRAM. The pack carries the vision tower
rem (vision/mmproj), so this endpoint sees images and video. Other modes: off
rem (text only, the encoder never stages - the way back if the in-engine encode
rem fails), cpu (no VRAM, slow), or a GPU number (an encoder sidecar on that
rem card).
set "VISION=dynamic"
rem Basalt keeps this much VRAM out of the KV pool, for the desktop and the
rem dynamic vision tower. Raise it if the desktop flickers, lower it if the
rem engine plans fewer cells than MAX_CONTEXT.
set "VRAM_RESERVE=4096"
rem RAM left free for the rest of the system. The engine page-locks the experts
rem that do not fit the card plus its host buffers above this, and its serve RAM
rem guard stops a request whenever free RAM sits under it: on Windows for 10 s
rem straight, and the request then ends with no tokens, so the caller reads an
rem empty answer ("RAM low ... request stopped; 0 generated (cancelled)").
rem Measured on this box with this pack (64 GiB): RAM floor 11.1 GiB of 50.2 GiB
rem free at the load, 19.7 GiB free once ready - 11.5 GiB above this guard, no
rem RAM-low line. That headroom is why this file needs no explicit
rem "resident-budget-gib", unlike the Flash-Next IQ3 pack: only ~7.7 GiB of the
rem 31 GiB of experts miss the card, so the auto RAM tier is bounded by the pack
rem and cannot fill RAM down to the floor. Keep this file's start-log line
rem "RAM x GiB free" above RAM_RESERVE + 6144; when it is not, the auto tier is
rem too large for the box and wants a "resident-budget-gib" below it.
set "RAM_RESERVE=8192"
set "SPEC=8"
rem Default temperature for requests that leave the field out (the pack's own
rem default is 1.0). A request's own "temperature" always wins over this.
set "TEMPERATURE=1"
rem Flat penalty on a token once it sits in the penalty window (penalty-last-n
rem below), however often it appeared there. This pack loops - it
rem settles into a phrase or a token cycle and keeps re-drawing it, and
rem temperature 1.0 alone does not break that. presence-penalty 1.5 is the value
rem measured here to stop the loop, so it is the default for every request that
rem leaves the field out; a request's own "presence_penalty" still wins over
rem this. 0 is off (the model file's own default). repetition-penalty is the
rem multiplicative sibling and stays untouched.
set "PRESENCE=0"
rem How many trailing tokens the penalty fields look at, counted back from the
rem last token before the one being drawn. The model file defaults to 64 - too
rem short here: a presence penalty on such a window only covers about a phrase,
rem so the pack starts the same sentence again just past it and the loop
rem survives. 600 reaches back over a whole answer so a repeated block is still
rem being penalised when it wants to come round a second time. Range is
rem 0..4096 (0 = the model file's own default). A request's own
rem "penalty_last_n" still wins over this.
set "PENALTY_LAST_N=60"
rem The n-gram table is Q8_0 (~20.3 GiB) in this pack. "direct" reads its rows
rem from the SSD as they are needed and takes no RAM of its own - the right
rem choice while the spilled experts already own a slice of RAM.
rem "ram" locks all 20.3 GiB page-locked: faster row reads, only if the box can
rem spare it.
set "PLE_IO=direct"
set "ALIAS=qwen4-35b-a3b-basalt-mxfp8"
rem Refuse to start when the machine cannot hold the experts that spill out of
rem VRAM plus buffers. A 32 GB card keeps roughly 24 GiB of the 33.2 GB of
rem experts, so the RAM side is a few GiB of experts on top of the page-locked
rem prompt buffers - the guard is the NVFP4 file's 16 GiB plus room for that.
set "NEED_FREE_MIB=24576"

rem ---- big-block prewarm of the pack ----------------------------------------
rem The engine's own loader (basalt.exe 0.7.3) has no flag for its read size and
rem reads the pack in small requests, which on this C: drive tops out around
rem 300-350 MB/s. The same file read here as 8 MiB blocks from 4 streams measures
rem 0.8-3.0 GB/s (run "pack_prewarm.py --bench" to re-measure it), so PREWARM=1
rem starts pack_prewarm.py beside the engine: it streams the pack that way and
rem stays only PREWARM_AHEAD_MIB in front of the engine's own read counter, and
rem the engine's small reads then come out of the OS file cache, not the drive.
rem It stops on its own (pack passed, engine gone, engine idle, max minutes) and
rem logs to cli\prewarm.log. PREWARM=0 starts the engine exactly as before.
set "PREWARM=1"
set "PREWARM_BLOCK_MIB=8"
set "PREWARM_THREADS=4"
rem Lead over the engine. Bigger absorbs the engine's slower stretches, but the
rem primed pages live in the same 64 GiB as the experts the engine page-locks.
set "PREWARM_AHEAD_MIB=1024"
rem The prewarm pauses while free RAM is under this, so it never pushes the
rem engine's page-locked expert copy into the pagefile, and never fills the page
rem cache down into the RAM_RESERVE guard. 4096 used to: that is 4 GiB BELOW the
rem 8192 guard, and a warm-up that keeps streaming past the load (the pack is
rem 57.62 GiB against 64 GiB of RAM, so it always has more to read) would then
rem starve the serve loop into the "RAM low ... request stopped; 0 generated"
rem lock-out for as long as the pressure lasts. Kept above the guard: 12288.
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
    echo      The download is not finished yet ^(or the file has another name^).
    echo      Folder: C:\Transfer\Models\Basalt_qwen4_big\
    echo      Source: https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt/tree/main
    pause
    exit /b 2
)

set "GOT_BYTES=0"
for %%f in ("%PACK%") do set "GOT_BYTES=%%~zf"
if not "%GOT_BYTES%"=="%PACK_BYTES%" (
    echo  [warn] %PACK%
    echo         is %GOT_BYTES% bytes, this file was written for %PACK_BYTES% ^(%PACK_GIB% GiB^).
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
>> "%CFG%" echo     "temperature": %TEMPERATURE%,
>> "%CFG%" echo     "presence-penalty": %PRESENCE%,
>> "%CFG%" echo     "penalty-last-n": %PENALTY_LAST_N%
>> "%CFG%" echo   }],
>> "%CFG%" echo   "engine": {
>> "%CFG%" echo     "vram-reserve-mib": %VRAM_RESERVE%,
>> "%CFG%" echo     "ram-reserve-mib": %RAM_RESERVE%,
>> "%CFG%" echo     "spec": %SPEC%,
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
echo   cards      %GPU%   mode %GPU_MODE%   context %MAX_CONTEXT%   max-running %MAX_RUNNING%
echo   kv %KV%   spec %SPEC%   vision %VISION%   ple-io %PLE_IO%
echo   sampling   temp %TEMPERATURE%   presence-penalty %PRESENCE%   penalty-last-n %PENALTY_LAST_N%
echo   reserves   vram %VRAM_RESERVE% MiB   ram %RAM_RESERVE% MiB
if /i not "%PREWARM%"=="0" echo   prewarm    %PREWARM_BLOCK_MIB% MiB x%PREWARM_THREADS% streams, %PREWARM_AHEAD_MIB% MiB ahead of the engine, log cli\prewarm.log
if /i "%PREWARM%"=="0" echo   prewarm    off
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

rem ---- big-block prewarm, in front of the engine's own small reads ----------
rem Started here (after the port and RAM checks, before the load) so it feeds the
rem cache from the first byte the engine asks for. "%CLI%" exists by now.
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

echo.
echo  Basalt server exited (code %ERRORLEVEL%).
pause
endlocal
