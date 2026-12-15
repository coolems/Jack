@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen3.8-27B QUASAR NVFP4 endpoint (port 8082)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_QWEN38_27B_QUASAR_NVFP4.bat - one Basalt CLI call
rem  (basalt serve) for the jesdga Qwen3.8-27B QUASAR NVFP4 pack, nothing else.
rem
rem  This file lives in the providers\basalt root (the folder holding bin\,
rem  serve\, cli\, .venv). Paths under this folder are built from "%~dp0";
rem  the pack itself is on C: and is named absolutely at PACK / PACKJSON below.
rem
rem  - port 8082 bound to 0.0.0.0  -> broadcast on the local network
rem    (8081 the Flash-Next NVFP4-DQ6_K CLI, 8082 the Flash-Next Q4_K_XL CLI and
rem     the Qwen4 MXFP8 CLI, 8084 the Flash-Next IQ3_XXS CLI, 8087 the Inkling 2
rem     Mini CLI, 8088 the Qwen4 NVFP4 CLI, 8089 the Flash-Next IQ4_XS CLI -
rem     8082 is this one)
rem  - no API key by default. Set BASALT_API_KEY before calling to require one.
rem  - writes its own run config per start:
rem      cli\basalt-cli-qwen3.8-27b-quasar-nvfp4.json
rem  - speeds up the load itself: PREWARM=1 (the default) starts
rem    pack_prewarm.py beside the engine, which streams this pack in 8 MiB blocks
rem    from 8 streams and keeps the OS file cache a fixed lead in front of the
rem    engine's own small reads (its progress goes to cli\prewarm.log).
rem    PREWARM=0 = engine only, the start-up behaviour before this file grew the
rem    prewarm.
rem
rem  Usage:
rem    ZZZ_BASALT_CLI_QWEN38_27B_QUASAR_NVFP4.bat          write the config,
rem                                                        validate it,
rem                                                        start the endpoint
rem    ZZZ_BASALT_CLI_QWEN38_27B_QUASAR_NVFP4.bat check    write + validate the
rem                                                        config, print the
rem                                                        GPU plan, exit
rem
rem  Pack (jesdga/Qwen3.8-27B-Basalt on Hugging Face, .basalt format v2):
rem  Qwen3.8-27B-QUASAR-NVFP4.basalt, 21,149,505,930 bytes (19.70 GiB). Built
rem  from QUASAR-QAT/Qwen3.8-27B-QUASAR-NVFP4 (Apache-2.0) with the z-lab
rem  DFlash 2 block drafter: NVFP4 GDN/attention/MLP projections, FP8 output
rem  head, BF16 embedding and vision tower, Q8_0 MTP layer and drafter.
rem  Downloaded to
rem      C:\Transfer\Models\Basalt_qwen3.8-27b\
rem  PACK_BYTES below is the FINAL byte count of the released pack; the file on
rem  C: measures exactly this. While the download ran, the file was named
rem  Qwen3.8-27B-QUASAR-NVFP4.basalt.part - the preflight checks only the final
rem  name, so a half-downloaded file is never started (it exits 2 with "download
rem  is not finished yet"). The size check is advisory only: a mismatch prints
rem  a warning and the endpoint starts anyway.
rem
rem  Model notes that shape the knobs below (docs\models\qwen38-27b.md):
rem  - DENSE model (qwen35 architecture: 64 layers, 3 gated delta-net layers to
rem    1 gated attention layer, a dense SwiGLU FFN in each). There are no
rem    routed experts: nothing streams from RAM or the SSD while it serves, the
rem    whole model sits on the one card - hence no RESIDENT_BUDGET_GIB here.
rem  - Needs Basalt 0.4.0 or later; the engine here is 0.7.x.
rem  - 16.0 GiB on the card with the block drafter (14.0 GiB without); the BF16
rem    token embedding (2.4 GiB) stays in page-locked RAM.
rem  - 262,144-token native context. KV is allocated at start for every slot:
rem    int8 is 33 KiB per position over the 16 attention layers, so the full
rem    262,144 fits one 32 GB card (fp16 is 64 KiB and holds only ~190K there).
rem    One conversation also needs 410 MiB of slot buffers: 410 + 262,144 x
rem    33 KiB = 8858 MiB. That is why VRAM_RESERVE stays 0 (model default):
rem    a 4096 reserve shrank the pool to 6743 MiB and the start was refused.
rem    Past 262,144 needs --rope-scaling yarn, which also changes short prompts
rem    - left off here.
rem  - The DFlash 2 block drafter is on by default: --spec 16 is its default
rem    window and the maximum (8-row blocks, wider after all-accepted windows);
rem    --spec 0 turns drafting off. Output is exactly plain decoding's.
rem  - Images and video: --vision dynamic. The encoder's weights wait in
rem    page-locked RAM and go to the card for each request; video frames decode
rem    on the CPU.
rem  - No PLE / n-gram table (not an IQ4_NL / Qwen4 pack) and no RAM expert
rem    tier: no ple-io, no resident-budget-gib setting is passed.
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
set "PACKJSON=C:/Transfer/Models/Basalt_qwen3.8-27b/Qwen3.8-27B-QUASAR-NVFP4.basalt"
set "PACK=C:\Transfer\Models\Basalt_qwen3.8-27b\Qwen3.8-27B-QUASAR-NVFP4.basalt"
rem Byte count of the released pack (jesdga HF repo: Qwen3.8-27B-QUASAR-NVFP4.basalt).
set "PACK_BYTES=21149505930"
set "PACK_GIB=19.70"

rem ---- serving knobs --------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
rem One request runs at a time unless this asks for more (up to 64). Slots come
rem from the KV pool on their own; a slot keeps a conversation's cells and
rem recurrent state, beside one conversation of the whole context. More slots
rem share the card's room with nothing here (the model is dense and cached
rem once), so raise this only when the callers benefit from parallel turns.
set "MAX_RUNNING=1"
rem The model's native ceiling: 262,144. At kv int8 the whole context fits the
rem card (see below); past 262,144 needs --rope-scaling yarn, left off here.
set "MAX_CONTEXT=262144"
rem fp16 | int8 | nvfp4 | k8v5 (experimental) for this model. int8 is 33 KiB a
rem position over the 16 attention layers -> full 262,144 on one 32 GB card;
rem fp16 is 64 KiB and holds ~190K there; nvfp4 is 18 KiB but refuses a second
rem card and kv-resident, and adds an int8 copy for prompt chunks.
set "KV=int8"
rem One card (this machine has one). Two cards: "0,1" with GPU_MODE=peer or
rem split. tensor is refused by this model.
set "GPU=0"
set "GPU_MODE="
rem dynamic keeps no card memory when no picture is in the request: the
rem encoder's weights wait in page-locked RAM and go to the card per request.
set "VISION=dynamic"
rem VRAM kept free on the main card for graphs, scratch and the head. 0 = the
rem model's own default (engine log: "VRAM reserve: 0 MiB (the model's
rem default)"). Keep it 0 here: with 4096 the engine planned a 6743 MiB KV
rem pool and refused a 262,144 context, because one conversation needs
rem 8858 MiB (410 MiB slot buffers + 262,144 x 33 KiB). The dense weights
rem (16.0 GiB, 2.4 GiB embedding in RAM) plus the 262,144 int8 pool fit the
rem 32 GB card on the default; the engine loaded it with ~12 GiB still free.
set "VRAM_RESERVE=0"
rem RAM left free for the rest of the system. The engine page-locks the BF16
rem embedding (2.4 GiB) and the dynamic vision tower's weights in RAM above
rem this, and its serve RAM guard stops a request whenever free RAM sits under
rem it. There is no expert RAM tier to fill RAM down to the floor here.
set "RAM_RESERVE=8192"
rem 16 = this model's own default (its DFlash 2 block drafter) and the maximum
rem window for it.
set "SPEC=16"
rem Default temperature for requests that leave the field out (the pack's own
rem default is 1.0). A request's own "temperature" always wins over this.
set "TEMPERATURE=1"
set "ALIAS=qwen3.8-27b-quasar-nvfp4"
rem Refuse to start when the machine cannot hold the model's RAM side plus
rem buffers: the 2.4 GiB page-locked embedding, the vision tower's pinned
rem weights and the host buffers, on top of the 8192 MiB serve guard. Far less
rem RAM than the MoE packs need - the weights live in VRAM.
set "NEED_FREE_MIB=16384"

rem ---- big-block prewarm of the pack ----------------------------------------
rem The engine's own loader (basalt.exe 0.7.x) has no flag for its read size and
rem reads the pack in small requests: a pack on this C: NVMe measures ~200-350
rem MB/s as one stream of small blocks and 0.8-3.0 GB/s as multi-MiB blocks from
rem several streams (run "pack_prewarm.py --bench" to re-measure it). PREWARM=1
rem starts pack_prewarm.py beside the engine: it streams the pack that way,
rem stays only PREWARM_AHEAD_MIB in front of the engine's own read counter, and
rem the engine's small reads then come out of the OS file cache, not the drive.
rem The whole 19.70 GiB pack is read once into VRAM at load, so the warm-up
rem paces that one pass. It stops on its own (pack passed, engine gone, engine
rem idle, max minutes) and logs to cli\prewarm.log. PREWARM=0 = engine only.
set "PREWARM=1"
set "PREWARM_BLOCK_MIB=8"
rem 8 streams: on this NVMe depth beats block size. Fewer streams only if the
rem engine needs the cores.
set "PREWARM_THREADS=8"
rem Lead over the engine. 768 MiB primes the cache well ahead of a sequential
rem load without parking much of the 19.70 GiB in RAM ahead of the card copy.
set "PREWARM_AHEAD_MIB=768"
rem The prewarm pauses while free RAM is under this, so it never pushes the
rem page-locked embedding and buffers into the pagefile, and never fills the
rem page cache down into the RAM_RESERVE guard.
set "PREWARM_MIN_FREE_MIB=12288"
set "PREWARM_MAX_MINUTES=30"

set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-qwen3.8-27b-quasar-nvfp4.json"

set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% & pause & exit /b 2 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      The download is not finished yet ^(only the final name is started,
    echo      never a .part file^) or the file has another name.
    echo      Folder: C:\Transfer\Models\Basalt_qwen3.8-27b\
    echo      Source: https://huggingface.co/jesdga/Qwen3.8-27B-Basalt/tree/main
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

rem ---- enough free RAM for the model's RAM side? -----------------------------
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
echo   kv %KV%   spec %SPEC%   vision %VISION%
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
