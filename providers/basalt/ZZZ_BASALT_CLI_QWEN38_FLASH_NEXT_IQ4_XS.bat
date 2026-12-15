@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen3.8-Flash-Next UD-IQ4_XS endpoint (port 8083)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_QWEN38_FLASH_NEXT_IQ4_XS.bat - one Basalt CLI call
rem  (basalt serve) for the jesdga Qwen3.8-Flash-Next UD-IQ4_XS pack,
rem  nothing else.
rem
rem  This file lives in the providers\basalt root (the folder holding bin\,
rem  serve\, cli\, .venv). Paths under this folder are built from "%~dp0";
rem  the pack itself is on C: and is named absolutely at PACK / PACKJSON below.
rem
rem  - port 8083 bound to 0.0.0.0  -> broadcast on the local network
rem    (8081 the Flash-Next NVFP4-DQ6_K CLI, 8082 the Flash-Next Q4_K_XL CLI and
rem     the Qwen4 MXFP8 CLI, 8084 the Flash-Next IQ3_XXS CLI, 8087 the Inkling 2
rem     Mini CLI, 8088 the Qwen4 NVFP4 CLI, 8090 the Qwen3.8-27B QUASAR NVFP4
rem     CLI - 8083 is this one)
rem  - no API key by default. Set BASALT_API_KEY before calling to require one.
rem  - writes its own run config per start:
rem      cli\basalt-cli-qwen3.8-flash-next-ud-iq4-xs.json
rem  - speeds up the load itself: PREWARM=1 (the default) starts
rem    pack_prewarm.py beside the engine, which streams this pack in 8 MiB blocks
rem    from 8 streams and keeps the OS file cache a fixed lead in front of the
rem    engine's own small reads (its progress goes to cli\prewarm.log).
rem    PREWARM=0 = engine only, the start-up behaviour before this file grew the
rem    prewarm.
rem
rem  Usage:
rem    ZZZ_BASALT_CLI_QWEN38_FLASH_NEXT_IQ4_XS.bat          write the config,
rem                                                         validate it,
rem                                                         start the endpoint
rem    ZZZ_BASALT_CLI_QWEN38_FLASH_NEXT_IQ4_XS.bat check    write + validate
rem                                                         the config, print
rem                                                         the GPU plan, exit
rem
rem  Pack (jesdga/Qwen3.8-Flash-Next-Basalt on Hugging Face, .basalt format v2):
rem  Qwen3.8-FN-UD-IQ4_XS.basalt, 97,645,345,884 bytes (90.94 GiB), the Unsloth
rem  UD 4-bit pack, downloaded to
rem      C:\Transfer\Models\Basalt_qwen3.8-fn-iq4\
rem  PACK_BYTES below is the FINAL byte count of the released pack; the file on
rem  C: measures exactly this. The size check in the preflight is advisory only:
rem  a mismatch prints a warning and the endpoint starts anyway, so a finished
rem  download is never blocked by a stale number in this file.
rem
rem  Model notes that shape the knobs below (docs\models\qwen38-flash-next.md):
rem  - 262,144-token native context (past it with YaRN, off here).
rem  - KV cache grows with --max-context; int8 halves fp16's VRAM.
rem  - The MTP drafter is on by default (--spec 8 is the engine default); this
rem    UD pack carries the self-distilled MTP layer for higher draft acceptance.
rem  - Images and video are handled with --vision dynamic (frames decode on the
rem    GPU with NVDEC).
rem  - No PLE / n-gram table knob: this pack has no n-gram table (it is not an
rem    IQ4_NL / Qwen4 pack), so there is no --ple-io setting to pass.
rem  - 56.2 GiB of routed experts in a 90.94 GiB pack on a 32 GB RTX 5090: the
rem    card holds the hot experts, the RAM tier the next ones, the rest streams
rem    from the pack - the explicit RESIDENT_BUDGET_GIB below keeps the RAM side
rem    off the serve RAM guard. Closer to BF16 than IQ3_XXS (KLD 0.0818 against
rem    0.1188 on the release's quality table) and slower per token.
rem  - This pack is NOT NTFS-compressed, so the drive reads it at its real link
rem    speed - no "compact /u" step needed.
rem
rem  Jack side: add it as an OpenAI endpoint http://<this PC's LAN IP>:8083/v1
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
set "PACKJSON=C:/Transfer/Models/Basalt_qwen3.8-fn-iq4/Qwen3.8-FN-UD-IQ4_XS.basalt"
set "PACK=C:\Transfer\Models\Basalt_qwen3.8-fn-iq4\Qwen3.8-FN-UD-IQ4_XS.basalt"
rem Byte count of the released pack (jesdga HF repo: Qwen3.8-FN-UD-IQ4_XS.basalt).
set "PACK_BYTES=97645345884"
set "PACK_GIB=90.94"

rem ---- serving knobs --------------------------------------------------------
set "PORT=8083"
set "HOST=0.0.0.0"
rem Basalt 0.7.x makes as many slots as fit beside one conversation of the
rem whole MAX_CONTEXT, up to this cap, and the start log says how many it made.
rem "max-running" only caps how many requests run at once (1..64).
set "MAX_RUNNING=1"
rem The model's native ceiling: 262,144. The KV cache grows with it; int8 keeps
rem it affordable on one card. Past it needs --rope-scaling yarn, which changes
rem every position's rotation - left off here.
set "MAX_CONTEXT=262144"
rem fp16 | int8 | q4_0 | k8v4 | k8v5 | nvfp4. int8 halves fp16's VRAM and is
rem the setting the sibling Flash-Next CLIs run with.
set "KV=int8"
rem One card (this machine has one). Two cards: "0,1" with GPU_MODE=peer.
set "GPU=0"
set "GPU_MODE="
rem dynamic keeps no card memory when no picture is in the request; the encoder
rem borrows its region from the experts for the turn and gives it back.
set "VISION=dynamic"
rem Basalt keeps this much VRAM out of the KV pool, for the desktop and the
rem dynamic vision tower. Raise it if the desktop flickers, lower it if the
rem engine plans fewer cells than MAX_CONTEXT. 4096: the value the tuned
rem Flash-Next IQ3_XXS and Qwen4 MXFP8 starters in this folder run with.
set "VRAM_RESERVE=4096"
rem RAM left free for the rest of the system. The engine holds the page-locked
rem prompt buffers (largest chunk, hand-offs) above this, and its serve RAM guard
rem stops a request whenever free RAM falls under it.
set "RAM_RESERVE=8192"
rem RAM copy of the experts (the tier beside the VRAM cache), in GiB. Left to
rem auto the engine fills RAM down to its own floor, which on this 64 GiB box
rem measured about 1 GiB above the guard; the checkpoint pool, parked
rem conversations, the prewarm's page cache and the desktop then take that
rem 1 GiB, and the serve loop stops requests again ("RAM low ... 0 generated
rem (cancelled)") for as long as the pressure lasts.
rem An explicit budget keeps the headroom: 21 GiB of experts in RAM leaves ~15 GiB
rem free at start. The experts that leave RAM are the cold ones, read from the
rem pack on a swap like any other file miss - this pack is 90.94 GiB, so most
rem of it streams anyway. Tune it against the start log's "RAM x GiB free" line:
rem keep that above RAM_RESERVE + 6144.
set "RESIDENT_BUDGET_GIB=21"
rem 8 = the engine's own default for this model (its MTP drafter).
set "SPEC=8"
rem Default temperature for requests that leave the field out (the pack's own
rem default is 1.0). A request's own "temperature" always wins over this.
set "TEMPERATURE=1"
set "ALIAS=qwen3.8-flash-next-ud-iq4-xs"
rem Refuse to start when the machine cannot hold the pack's RAM side plus
rem buffers (the experts that do not fit the card, the page-locked prompt
rem buffers, host buffers). Checked before the load, i.e. against the RAM the
rem box has free right now.
set "NEED_FREE_MIB=16384"

rem ---- big-block prewarm of the pack ----------------------------------------
rem The engine's own loader (basalt.exe 0.7.x) has no flag for its read size and
rem reads the pack in small requests: a pack on this C: NVMe measures ~200-350
rem MB/s as one stream of small blocks and 0.8-3.0 GB/s as multi-MiB blocks from
rem several streams (run "pack_prewarm.py --bench" to re-measure it). PREWARM=1
rem starts pack_prewarm.py beside the engine: it streams the pack that way,
rem stays only PREWARM_AHEAD_MIB in front of the engine's own read counter, and
rem the engine's small reads then come out of the OS file cache, not the drive.
rem It stops on its own (pack passed, engine gone, engine idle, max minutes) and
rem logs to cli\prewarm.log. PREWARM=0 starts the engine as before.
set "PREWARM=1"
set "PREWARM_BLOCK_MIB=8"
rem 8 streams: on this NVMe depth beats block size. Fewer streams only if the
rem engine needs the cores.
set "PREWARM_THREADS=8"
rem Lead over the engine. Kept to 768 MiB on purpose: this pack is 90.94 GiB and
rem the machine has 64 GiB of RAM, so the primed pages compete with the experts
rem the engine page-locks.
set "PREWARM_AHEAD_MIB=768"
rem The prewarm pauses while free RAM is under this, so it never pushes the
rem engine's page-locked expert copy into the pagefile, and never fills the page
rem cache down into the RAM_RESERVE guard.
set "PREWARM_MIN_FREE_MIB=12288"
set "PREWARM_MAX_MINUTES=30"

set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-qwen3.8-flash-next-ud-iq4-xs.json"

set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% & pause & exit /b 2 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      The download is not finished yet ^(or the file has another name^).
    echo      Folder: C:\Transfer\Models\Basalt_qwen3.8-fn-iq4\
    echo      Source: https://huggingface.co/jesdga/Qwen3.8-Flash-Next-Basalt/tree/main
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
>> "%CFG%" echo     "resident-budget-gib": %RESIDENT_BUDGET_GIB%,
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
echo   cards      %GPU%   mode %GPU_MODE%   context %MAX_CONTEXT%   max-running %MAX_RUNNING%
echo   kv %KV%   spec %SPEC%   vision %VISION%
echo   reserves   vram %VRAM_RESERVE% MiB   ram %RAM_RESERVE% MiB   experts in ram %RESIDENT_BUDGET_GIB% GiB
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
    "%EXE%" --gpu-plan --model "%PACK%" --max-context %MAX_CONTEXT% --kv %KV% --ram-reserve-mib %RAM_RESERVE% --resident-budget-gib %RESIDENT_BUDGET_GIB%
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
