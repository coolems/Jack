@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen3.8-Flash-Next NVFP4-DQ6_K endpoint (port 8081)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_QWEN38_FN_NVFP4_DQ6K.bat - one Basalt CLI call
rem  (basalt serve) for the jesdga Qwen3.8-Flash-Next NVFP4-DQ6_K pack,
rem  nothing else.
rem
rem  This file lives in the providers\basalt root (the folder holding bin\,
rem  serve\, cli\, .venv). Paths under this folder are built from "%~dp0";
rem  the pack itself is on E: and is named absolutely at PACK / PACKJSON below.
rem
rem  - port 8081 bound to 0.0.0.0  -> broadcast on the local network
rem    (8081 Strata, 8082 the 27B CLI, 8083 the looped node, 8084 Flash-Next
rem     IQ3 256k, 8085 the EDUPEX teacher, 8086 Qwen4 Uncensored NVFP4, 8087
rem     the Inkling Q8_K_XL CLI, 8088 the Qwen4 NVFP4 CLI - 8081 is this one)
rem  - no API key by default. Set BASALT_API_KEY before calling to require one.
rem  - writes its own run config per start:
rem      cli\basalt-cli-qwen3.8-flash-next-nvfp4-dq6-k.json
rem
rem  Usage:
rem    ZZZ_BASALT_CLI_QWEN38_FN_NVFP4_DQ6K.bat          write the config,
rem                                                     validate it, start the
rem                                                     endpoint
rem    ZZZ_BASALT_CLI_QWEN38_FN_NVFP4_DQ6K.bat check    write + validate the
rem                                                     config, print the GPU
rem                                                     plan, exit
rem
rem  Pack (jesdga/Qwen3.8-Flash-Next-Basalt on Hugging Face, .basalt format v2):
rem  Qwen3.8-FN-NVFP4-DQ6_K.basalt, 131,681,979,197 bytes (122.64 GiB), the
rem  default pack of the line: NVFP4 routed experts, Q6_K dense projections.
rem  Downloaded to E:\AI\Models\
rem  PACK_BYTES below is the FINAL byte count of the released pack (it matches
rem  the HF release size in the pack's .state.json). The size check in the
rem  preflight is advisory only: a mismatch prints a warning and the endpoint
rem  starts anyway, so a finished download is never blocked by a stale number
rem  in this file.
rem
rem  Model notes that shape the knobs below (docs\models\qwen38-flash-next.md):
rem  - 262,144-token native context (past it with YaRN, off here).
rem  - KV cache grows with --max-context; int8 halves fp16's VRAM.
rem  - The MTP drafter is on by default (--spec 8 is the engine default).
rem  - Images and video are handled with --vision dynamic (frames decode on the
rem    GPU with NVDEC).
rem  - No PLE / n-gram table knob: only the IQ4_NL packs carry one, so there is
rem    no --ple-io setting to pass for this pack.
rem  - 122.64 GiB pack: most of the experts live in the RAM copy and stream;
rem    the card holds the hot ones (adaptive tier).
rem
rem  Jack side: add it as an OpenAI endpoint http://<this PC's LAN IP>:8081/v1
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
rem Absolute, on E:. PACKJSON is the same path with forward slashes for the
rem config JSON (no escaping); PACK is the Windows form for the exists checks.
set "PACKJSON=E:/AI/Models/Qwen3.8-FN-NVFP4-DQ6_K.basalt"
set "PACK=E:\AI\Models\Qwen3.8-FN-NVFP4-DQ6_K.basalt"
rem Byte count of the released pack (jesdga HF repo: Qwen3.8-FN-NVFP4-DQ6_K.basalt).
set "PACK_BYTES=131681979197"
set "PACK_GIB=122.64"

rem ---- serving knobs --------------------------------------------------------
set "PORT=8081"
set "HOST=0.0.0.0"
rem Basalt 0.7.x makes as many slots as fit beside one conversation of the
rem whole MAX_CONTEXT, up to this cap, and the start log says how many it made.
rem "max-running" only caps how many requests run at once (1..64).
set "MAX_RUNNING=4"
rem The model's native ceiling: 262,144. The KV cache grows with it; int8 keeps
rem it affordable on one card. Past it needs --rope-scaling yarn, which changes
rem every position's rotation - left off here.
set "MAX_CONTEXT=262144"
rem fp16 | int8 | q4_0 | k8v4 | k8v5 | nvfp4. int8 halves fp16's VRAM and is
rem the setting the sibling Flash-Next CLI runs with.
set "KV=int8"
rem One card (this machine has one). Two cards: "0,1" with GPU_MODE=peer.
set "GPU=0"
set "GPU_MODE="
rem dynamic keeps no card memory when no picture is in the request; the encoder
rem borrows its region from the experts for the turn and gives it back.
set "VISION=dynamic"
rem Basalt keeps this much VRAM out of the KV pool, for the desktop and the
rem dynamic vision tower. Raise it if the desktop flickers, lower it if the
rem engine plans fewer cells than MAX_CONTEXT.
set "VRAM_RESERVE=512"
rem RAM left free for the rest of the system. The engine holds the page-locked
rem prompt buffers (largest chunk, hand-offs) above this. With a 122.64 GiB
rem pack most experts live in the RAM copy above the reserve - if the start
rem prints "RAM floor X GiB of N GiB free" and refuses, close the other
rem servers before raising this.
set "RAM_RESERVE=8192"
rem 8 = the engine's own default for this model (its MTP drafter).
set "SPEC=8"
rem Default temperature for requests that leave the field out (the pack's own
rem default is 1.0). A request's own "temperature" always wins over this.
set "TEMPERATURE=1"
set "ALIAS=qwen3.8-flash-next-nvfp4-dq6-k"
rem Refuse to start when the machine cannot hold the pack's RAM side plus
rem buffers (the experts that do not fit the card, the page-locked prompt
rem buffers, host buffers). The 122.64 GiB pack keeps more of itself in RAM
rem than the IQ3 sibling, so the guard matches that file.
set "NEED_FREE_MIB=16384"

set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-qwen3.8-flash-next-nvfp4-dq6-k.json"

set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% & pause & exit /b 2 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      The download is not finished yet ^(or the file has another name^).
    echo      Folder: E:\AI\Models\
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
