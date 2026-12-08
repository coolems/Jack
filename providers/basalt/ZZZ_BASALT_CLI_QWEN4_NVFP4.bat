@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen4-35B-A3B Basalt NVFP4 endpoint (port 8088)

rem ===========================================================================
rem  ZZZ_BASALT_CLI_QWEN4_NVFP4.bat - one Basalt CLI call (basalt serve) for the
rem  jesdga Qwen4-35B-A3B-Basalt NVFP4 pack, nothing else.
rem
rem  This file lives in the providers\basalt root (the folder holding code\,
rem  cli\, .venv and models\). The RUNTIME is code\: code\bin\basalt.exe with
rem  its serve\, data\, tools\ and .venv beside it - this file cds into code\
rem  before the engine starts, so nothing reaches for the erased flat folders.
rem  Paths under the root are built from "%~dp0". The pack is looked up on D:
rem  first, then in providers\basalt\models\ (where init downloads it).
rem
rem  - port 8088 bound to 0.0.0.0  -> broadcast on the local network
rem    (8081 Strata, 8082 the 27B CLI, 8083 the looped node, 8084 Flash-Next
rem     256k, 8085 the EDUPEX teacher, 8086 Qwen4 Uncensored NVFP4, 8087 the
rem     Q8_K_XL CLI - 8088 is this one)
rem  - no API key by default. Set BASALT_API_KEY before calling to require one.
rem  - writes its own run config per start:
rem      cli\basalt-cli-qwen4-35b-a3b-basalt-nvfp4.json
rem
rem  Usage:
rem    ZZZ_BASALT_CLI_QWEN4_NVFP4.bat          write the config, validate it,
rem                                            start the endpoint
rem    ZZZ_BASALT_CLI_QWEN4_NVFP4.bat check    write + validate the config,
rem                                            print the GPU plan, exit
rem
rem  Pack (jesdga/Qwen4-35B-A3B-Basalt on Hugging Face, .basalt format v2):
rem  NVFP4 experts, downloaded to
rem      D:\AI\ZZ_models\Basalt070_qwen4_nvfp4\Qwen4-35B-A3B-NVFP4.basalt
rem  PACK_BYTES below is the FINAL byte count of the released pack. The size
rem  check in the preflight is advisory only: a mismatch prints a warning and
rem  the endpoint starts anyway, so a finished download is never blocked by a
rem  stale number in this file.
rem
rem  Jack side: add it as an OpenAI endpoint http://<this PC's LAN IP>:8088/v1
rem  (Basalt also speaks the Anthropic API on the same port).
rem ===========================================================================

set "ROOT=%~dp0"
rem Optional override: run this file from anywhere and still use another root.
rem The trailing backslash matters: the engine paths are built as "%ENGINE%bin\..."
if defined BASALT_ROOT (
    set "ROOT=%BASALT_ROOT%"
    if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\"
)
set "MODE=%~1"

rem ---- the one pack this file starts ----------------------------------------
rem Absolute, on D:. PACKJSON is the same path with forward slashes for the
rem config JSON (no escaping); PACK is the Windows form for the exists checks.
set "PACKJSON=D:/AI/ZZ_models/Basalt070_qwen4_nvfp4/Qwen4-35B-A3B-NVFP4.basalt"
set "PACK=D:\AI\ZZ_models\Basalt070_qwen4_nvfp4\Qwen4-35B-A3B-NVFP4.basalt"
rem The pack can also live in providers\basalt\models\ (the init download target).
rem D: wins when both are there: this machine's finished copy is the reference.
if not exist "%PACK%" set "PACK=%ROOT%models\Qwen4-35B-A3B-NVFP4.basalt"
rem The config file wants the same path with forward slashes (no JSON escaping).
set "PACKJSON=!PACK:\=/!"

rem Byte count of the released pack (jesdga HF repo: Qwen4-35B-A3B-NVFP4.basalt).
set "PACK_BYTES=34384266479"
set "PACK_GIB=32.02"

rem ---- serving knobs --------------------------------------------------------
set "PORT=8088"
set "HOST=0.0.0.0"
rem Basalt 0.7.0 removed the config key "parallel" (and --batch/--slots): a
rem config that still carries "parallel" stops at start with "--parallel is not
rem an engine flag". Slots now come from the model's KV pool on their own;
rem "max-running" only caps how many requests run at once (1..64), the rest
rem queue - at 1 it does exactly what "parallel": 1 did before.
set "MAX_RUNNING=2"
rem ~350k cells (native ceiling is 1,048,576). kv int8 keeps the KV small
rem enough that the experts get the room; if the engine plans fewer cells than
rem MAX_CONTEXT, raise VRAM_RESERVE or drop back down.
set "MAX_CONTEXT=360448"
set "KV=int8"
rem One card (this machine has one). Two cards: "0,1" with GPU_MODE=peer.
set "GPU=0"
set "GPU_MODE="
rem NVFP4 experts on a 32 GB card: keep the dynamic vision tower available when
rem the pack carries one (same convention as the Uncensored NVFP4 pack).
set "VISION=dynamic"
rem Basalt keeps this much VRAM out of the KV pool, for the desktop and the
rem dynamic vision tower. Raise it if the desktop flickers, lower it if the
rem engine plans fewer cells than MAX_CONTEXT.
set "VRAM_RESERVE=1024"
rem The engine page-locks whatever experts do not fit the card in RAM plus its
rem host buffers. NVFP4 is the small pack of the Qwen4 line, so the guard stays
rem modest - raise it if you run other model servers on the same box.
set "RAM_RESERVE=8192"
rem 8 = the engine's own default for this model (its MTP drafter).
set "SPEC=8"
rem Default temperature for requests that leave the field out (the pack's own
rem default is 1.0). A request's own "temperature" always wins over this.
set "TEMPERATURE=0.6"
rem The IQ4_NL n-gram (PLE) table is most of the pack and is read from the SSD
rem by default (--ple-io direct). "ram" locks it in page-locked RAM instead:
rem no more per-prompt reads from D:, faster row reads, ~12 GiB more RAM used.
set "PLE_IO=ram"
set "ALIAS=qwen4-35b-a3b-basalt-nvfp4"
rem Refuse to start when the machine cannot hold the pack's RAM side plus
rem buffers (NVFP4 keeps most of the pack on the card; this is the safety net).
set "NEED_FREE_MIB=16384"

rem ---- runtime root: code\ (bin\ serve\ data\ tools\ .venv inside it) --------
set "ENGINE=%ROOT%code\"
set "EXE=%ENGINE%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-qwen4-35b-a3b-basalt-nvfp4.json"

set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" (
    echo  [x] Engine missing: %EXE%
    echo      Run ZZZ_BASALT_UPDATE.bat to mirror the release into providers\basalt\code\.
    pause
    exit /b 2
)
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% & pause & exit /b 2 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      The download is not finished yet ^(or the file has another name^).
    echo      Looked in: D:\AI\ZZ_models\Basalt070_qwen4_nvfp4\
    echo                 %ROOT%models\
    echo      Source: https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt/tree/main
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
>> "%CFG%" echo     "temperature": %TEMPERATURE%,
>> "%CFG%" echo     "repetition-penalty": 1.1,
>> "%CFG%" echo     "penalty-last-n": 512
>> "%CFG%" echo   }],
>> "%CFG%" echo   "engine": {
>> "%CFG%" echo     "vram-reserve-mib": %VRAM_RESERVE%,
>> "%CFG%" echo     "ram-reserve-mib": %RAM_RESERVE%,
>> "%CFG%" echo     "spec": %SPEC%,
>> "%CFG%" echo     "stall-seconds": 180,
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
echo   code root  %ENGINE%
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
cd /d "%ENGINE%"

if defined BASALT_API_KEY (
    "%EXE%" serve --config "%CFG%" --python "%PY%" --api-key "%BASALT_API_KEY%"
) else (
    "%EXE%" serve --config "%CFG%" --python "%PY%"
)

echo.
echo  Basalt server exited (code %ERRORLEVEL%).
pause
endlocal