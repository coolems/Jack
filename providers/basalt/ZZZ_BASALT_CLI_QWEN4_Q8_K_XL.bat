@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen4-35B-A3B UD-Q8_K_XL endpoint (port 8087)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_QWEN4_Q8_K_XL.bat - one Basalt CLI call (basalt serve) for the
rem  samurai-hps Qwen4-35B-A3B Unsloth UD-Q8_K_XL pack, nothing else.
rem
rem  This file lives in the providers\basalt root (the folder holding bin\,
rem  serve\, cli\, .venv). Paths under this folder are built from "%~dp0";
rem  the pack itself is on D: and is named absolutely at PACK / PACKJSON below.
rem
rem  - port 8087 bound to 0.0.0.0  -> broadcast on the local network
rem    (8081 Strata, 8082 the 27B CLI, 8083 the looped node, 8084 Flash-Next
rem     256k, 8085 the EDUPEX teacher, 8086 Qwen4 Uncensored NVFP4 - 8087 is
rem     this one)
rem  - no API key by default. Set BASALT_API_KEY before calling to require one.
rem  - writes its own run config per start:
rem      cli\basalt-cli-qwen4-35b-a3b-q8-k-xl.json
rem
rem  Usage:
rem    ZZZ_BASALT_CLI_QWEN4_Q8_K_XL.bat          write the config, validate it,
rem                                              start the endpoint
rem    ZZZ_BASALT_CLI_QWEN4_Q8_K_XL.bat check    write + validate the config,
rem                                              print the GPU plan, exit
rem
rem  Pack (56.6 GiB, format v2): routed experts Q8_0 straight from Unsloth's
rem  UD-Q8_K_XL GGUF, projections Q8_0, router/hyper-connections BF16, Qwen's
rem  own MTP draft head. NO vision tower - hence vision off below.
rem
rem  VRAM: the Q8_0 experts alone are 31.9 GiB, so they do NOT fit one 32 GB
rem  card. On this machine (one RTX 5090) the engine keeps what fits in VRAM and
rem  places the coldest experts in system RAM - that needs RAM (63.8 GiB here)
rem  and is the slower path by design. With a second card, set
rem  GPU / GPU_MODE below to "0,1" / "peer" (the pack's own tested pairing).
rem    set "GPU=0,1"
rem    set "GPU_MODE=peer"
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
set "PACKJSON=D:/AI/ZZ_models/qwen4-35b-a3b-q8-k-xl/Qwen4-35B-A3B-UD-Q8_K_XL.basalt"
set "PACK=D:\AI\ZZ_models\qwen4-35b-a3b-q8-k-xl\Qwen4-35B-A3B-UD-Q8_K_XL.basalt"
set "PACK_BYTES=60766868660"
set "PACK_GIB=56.60"

rem ---- serving knobs --------------------------------------------------------
set "PORT=8087"
set "HOST=0.0.0.0"
set "PARALLEL=1"
rem 256k cells, the context the pack was measured at. kv int8 keeps the KV
rem small enough that the experts get the room.
set "MAX_CONTEXT=262144"
set "KV=int8"
rem One card (this machine has one). Two cards: "0,1" with GPU_MODE=peer.
set "GPU=0"
set "GPU_MODE="
rem No vision tower in this pack: the encoder cannot run, so it is off.
set "VISION=off"
rem Basalt keeps this much VRAM out of the KV pool. The Q8 experts leave little
rem to spare, so this stays low and RAM_RESERVE does the guarding instead.
set "VRAM_RESERVE=512"
set "RAM_RESERVE=4096"
rem 8 = the engine's own default for this model (its MTP drafter).
set "SPEC=8"
set "ALIAS=qwen4-35b-a3b-q8-k-xl"
rem The experts that do not fit the card live in RAM: refuse to start when the
rem machine cannot hold them (roughly the 31.9 GiB of experts plus buffers).
set "NEED_FREE_MIB=38912"

set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-qwen4-35b-a3b-q8-k-xl.json"

set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% & pause & exit /b 2 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      Download or resume it first:  BASALT_DL_QWEN4_Q8_K_XL.bat
    pause
    exit /b 2
)

set "GOT_BYTES=0"
for %%f in ("%PACK%") do set "GOT_BYTES=%%~zf"
if not "%GOT_BYTES%"=="%PACK_BYTES%" (
    echo  [x] %PACK%
    echo      is %GOT_BYTES% bytes, the release pack is %PACK_BYTES% ^(%PACK_GIB% GiB^).
    echo      That is a partial or different file. Check the download:
    echo        BASALT_DL_QWEN4_Q8_K_XL.bat status
    pause
    exit /b 2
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
>> "%CFG%" echo     "parallel": %PARALLEL%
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

rem ---- enough free RAM for the experts the card cannot hold? ---------------
set "FREE_MIB="
for /f "tokens=1 delims=" %%a in ('powershell -NoProfile -Command "[int]((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024)"') do set "FREE_MIB=%%a"
if defined FREE_MIB if %FREE_MIB% LSS %NEED_FREE_MIB% (
    echo  [x] Only %FREE_MIB% MiB of RAM free - the Q8 experts that miss the card
    echo      need about %NEED_FREE_MIB% MiB in RAM.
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
echo   cards      %GPU%   mode %GPU_MODE%   context %MAX_CONTEXT%   slots %PARALLEL%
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
    "%EXE%" --gpu-plan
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
