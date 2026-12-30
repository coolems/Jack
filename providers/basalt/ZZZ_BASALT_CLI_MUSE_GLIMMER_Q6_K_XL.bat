@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Muse Glimmer 1.5 30B UD-Q6_K_XL (port 8084)

rem  ZZZ_BASALT_CLI_MUSE_GLIMMER_Q6_K_XL.bat - Basalt serve for
rem  Muse-Glimmer-1.5-30B-UD-Q6_K_XL.basalt (Tanju42's re-quant of Meta's Muse Glimmer 1.5 30B,
rem  Unsloth UD-Q6_K_XL imatrix allocation: 265 Q8_0 + 153 Q6_K text tensors, vision tower and
rem  DFlash 2 drafter byte-identical to Meta's NVFP4 release). Recommended single-card pack:
rem  KLD 0.00236 / top-1 98.55%% vs BF16, ~125 tok/s with the drafter.
rem  *** ENGINE - PARKED *** This pack is a mixed Q8_0/Q6_K (ggml) pack. Stock upstream
rem  Basalt (0.12.0 and earlier) has NO Q6_K support for museglimmer: it refuses the
rem  pack with "output.weight is not NVFP4_PLANES [202112][6656]" (it only accepts
rem  NVFP4_PLANES). It runs only on Tanju42's fork (github.com/Tanju42/basalt, branch
rem  museglimmer-gguf-q6, tip fcb5e78b1: Q6_K engine 22441db, dynamic-KV 1aca098,
rem  embedding host-RAM 368ac2e), which ships no prebuilt binary yet. Building it
rem  locally needs Visual Studio 2022 + CMake + CUDA - parked until a prebuilt
rem  binary is published. The preflight below refuses a stock engine, so running
rem  this file now exits with that message instead of failing mid-load. When a
rem  Q6_K engine is available, point BASALT_ROOT at its tree and run this file.
rem  Downloaded alongside: ...-UD-Q6_K_XL-q6head.basalt (Q6_K head, 0.30 GiB smaller, more context
rem  headroom) and ...-Q8_0.basalt (reference quality, needs two GPUs - not served by this file).
rem  Usage:  <this file>          write config, start the server
rem          <this file> check    write config, print the GPU plan, exit
rem          <this file> verify   hash-check the downloaded pack against the published SHA-256
rem  Env:    BASALT_ROOT=<dir>   run another checkout   BASALT_API_KEY=<key>   Bearer key on /v1/*
rem  Pack:   F:\MODELS\Basalt_MuseGlimmer_Tanju42\Muse-Glimmer-1.5-30B-UD-Q6_K_XL.basalt (.basalt v2, 28.15 GiB)
rem          https://huggingface.co/Tanju42/Muse-Glimmer-1.5-30B-Basalt
rem  Docs:   upstream docs\models\museglimmer.md (github.com/jesdga95/basalt), docs\configuration\index.md
rem  Port 8084 keeps this endpoint clear of 8082 (NVFP4 / Qwen) and 8083 (uncensored MXFP8).

set "ROOT=%~dp0"
if defined BASALT_ROOT ( set "ROOT=%BASALT_ROOT%" & if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\%" )
set "MODE=%~1"

rem ---- pack ----------------------------------------------------------------
set "PACKJSON=F:/MODELS/Basalt_MuseGlimmer_Tanju42/Muse-Glimmer-1.5-30B-UD-Q6_K_XL.basalt"
set "PACK=F:\MODELS\Basalt_MuseGlimmer_Tanju42\Muse-Glimmer-1.5-30B-UD-Q6_K_XL.basalt"
set "PACK_BYTES=30229622879"
set "PACK_GIB=28.15"
set "PACK_SHA=5b3754798d9732d57f0d9a5beefaefc5820edc0e4e2987b96abfc669d4a18254"

rem ---- knobs ---------------------------------------------------------------
set "PORT=8084"
set "HOST=0.0.0.0"
set "ALIAS=muse-glimmer-1.5-30b-ud-q6-k-xl"
set "MAX_RUNNING=1"
rem One card: weights ~26.5 GiB + DFlash 2 drafter 1.74 GiB + int8 KV fit the 32 GB
rem card. MAX_CONTEXT is a ceiling: with fit-max-tokens the engine fits the largest
rem multiple of 1,024 whose KV fits the free VRAM (Tanju42 card: 176 128 tokens at
rem 1 slot on the P6 build, up to 536 576 with the reclamation patches - this tree
rem is 0.12.0, so 262 144 is a safe ceiling and the engine reports the fitted value).
set "MAX_CONTEXT=262144"
rem int8 KV: 6.9 KiB per position (13 global layers). fp16 = 13 KiB per position,
rem nvfp4 = 3.7 KiB - switch KV to nvfp4 if you want more context.
set "KV=int8"
set "GPU=0"
set "GPU_MODE="
rem vision dynamic stages the 1.61 GiB tower in pinned host RAM and loads it only when an
rem image arrives (0 GiB idle VRAM); --vision off saves that ~1.61 GiB of RAM instead.
set "VISION=dynamic"
set "VRAM_RESERVE=512"
set "RAM_RESERVE=8192"
set "SPEC=16"
rem heartbeat timeout: a big prompt chunk can run past the 60 s default.
set "STALL_SECONDS=180"
set "TEMPERATURE=1"
rem Muse Glimmer thinks by default; reasoning-effort low/medium/high/xhigh picks thinking budget.
set "REASONING_EFFORT=xhigh"
rem answer-room: auto (engine default) keeps a quarter of the request's output cap
rem for the answer and cuts thinking early; 0 = no reserve, N = fixed reserve.
set "ANSWER_ROOM=auto"
rem idle-park: a conversation with no turn for this long leaves VRAM (cells back to the KV pool); 0 = never.
set "IDLE_SECONDS=900"
rem Dense pack: nothing is pinned into RAM except the 1.61 GiB vision tower (--vision dynamic);
rem the engine reserves RAM_RESERVE 8192 itself, so 12 GiB free is a sane floor.
set "NEED_FREE_MIB=12288"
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
set "CFG=%CLI%\basalt-cli-muse-glimmer-1.5-30b-ud-q6-k-xl.json"
set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
rem This pack is mixed Q8_0/Q6_K, which only Tanju42's fork (branch museglimmer-gguf-q6)
rem loads. Detect the stock engine by its loader error string: the fork's
rem src/models/museglimmer/model.cpp reports "is not NVFP4_PLANES, Q8_0 or Q6_K"
rem (commit 22441db), stock 0.12.0 reports only "is not NVFP4_PLANES". findstr
rem scans the binary (rc 0 = found). Refuse early instead of dying mid-load
rem after the prewarm, and before check/serve touch the GPU.
findstr /c:"is not NVFP4_PLANES, Q8_0 or Q6_K" "%EXE%" >nul 2>nul
if errorlevel 1 (
    echo  [x] %EXE% is a stock Basalt engine with no Q6_K support for museglimmer.
    echo      It would fail with: museglimmer: output.weight is not NVFP4_PLANES [202112][6656]
    echo      PARKED: this pack needs Tanju42's Q6_K fork engine, which has no
    echo      prebuilt binary yet. Revisit when one is published, then point
    echo      BASALT_ROOT at that tree and run this file again.
    echo      The Q6_K engine reports: "is not NVFP4_PLANES, Q8_0 or Q6_K".
    pause
    exit /b 3
)
if not exist "%PY%" call :make_venv
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% and it could not be created - see above. & pause & exit /b 2 )
rem An update can move uv.lock past the packages this .venv holds, and `basalt serve`
rem refuses such a tree before it loads anything. Repair it here instead of failing.
call :check_env "%ROOT%"
if errorlevel 1 ( echo  [x] The .venv does not match uv.lock and could not be repaired - see above. & pause & exit /b 8 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      Download: https://huggingface.co/Tanju42/Muse-Glimmer-1.5-30B-Basalt/tree/main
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

rem ---- verify mode: hash the pack against the model card's SHA-256 ----------
if /i "%MODE%"=="verify" (
    echo  hashing %PACK% ^(this reads all %PACK_GIB% GiB, a minute or two^)...
    for /f "delims=" %%h in ('powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 -LiteralPath '%PACK%').Hash.ToLower()"') do set "GOT_SHA=%%h"
    if "!GOT_SHA!"=="%PACK_SHA%" (
        echo  [OK] SHA-256 matches the published value: !GOT_SHA!
    ) else (
        echo  [x] SHA-256 MISMATCH.
        echo      expected: %PACK_SHA%
        echo      got:      !GOT_SHA!
        echo      The file is corrupt or still downloading - re-download before serving.
    )
    pause
    exit /b 0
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
>> "%CFG%" echo     "reasoning-effort": "%REASONING_EFFORT%",
>> "%CFG%" echo     "conversation-idle-seconds": %IDLE_SECONDS%,
>> "%CFG%" echo     "answer-room": %ANSWER_ROOM_JSON%
>> "%CFG%" echo   }],
>> "%CFG%" echo   "engine": {
>> "%CFG%" echo     "vram-reserve-mib": %VRAM_RESERVE%,
>> "%CFG%" echo     "ram-reserve-mib": %RAM_RESERVE%,
>> "%CFG%" echo     "spec": %SPEC%,
>> "%CFG%" echo     "stall-seconds": %STALL_SECONDS%
>> "%CFG%" echo   },
>> "%CFG%" echo   "server": { "host": "%HOST%", "port": %PORT% }
>> "%CFG%" echo }
"%PY%" -c "import json,sys; json.load(open(sys.argv[1], encoding='utf-8-sig')); print('[OK] run config valid JSON:', sys.argv[1])" "%CFG%" 2>nul
if errorlevel 1 ( echo  [x] The run config written to %CFG% is not valid JSON - fix it before starting. & pause & exit /b 4 )

rem ---- enough free RAM? -----------------------------------------------------
set "FREE_MIB="
for /f "tokens=1 delims=" %%a in ('powershell -NoProfile -Command "[int]((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024)"') do set "FREE_MIB=%%a"
if defined FREE_MIB if %FREE_MIB% LSS %NEED_FREE_MIB% (
    echo  [x] Only %FREE_MIB% MiB of RAM free - this endpoint wants ~%NEED_FREE_MIB% MiB.
    echo      Close the other model servers ^(other Basalt CLIs, Strata^) first, or lower MAX_CONTEXT/RAM_RESERVE.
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
echo   kv %KV%  spec %SPEC%  vision %VISION%  stall %STALL_SECONDS%s
echo   sampling temp %TEMPERATURE%  effort %REASONING_EFFORT%  answer-room %ANSWER_ROOM%  idle-park %IDLE_SECONDS%s
echo   reserves vram %VRAM_RESERVE% MiB  ram %RAM_RESERVE% MiB  need free %NEED_FREE_MIB% MiB
if /i "%PREWARM%"=="0" ( echo   prewarm  off ) else ( echo   prewarm  %PREWARM_BLOCK_MIB% MiB x%PREWARM_THREADS% streams, %PREWARM_AHEAD_MIB% MiB ahead, log cli\prewarm-muse-q6kxl.log )
echo   api key  %BASALT_API_KEY%
echo   listen   http://%HOST%:%PORT%   LAN http://%LANIP%:%PORT%   ^(OpenAI + Anthropic^)
echo   config   %CFG%   log %USERPROFILE%\.cache\basalt\^<id^>\engine.log
echo.

if /i "%MODE%"=="check" (
    set "PLAN_ARGS=--gpu-plan --model "%PACK%" --gpu %GPU% --max-context %MAX_CONTEXT% --kv %KV% --spec %SPEC% --vram-reserve-mib %VRAM_RESERVE% --ram-reserve-mib %RAM_RESERVE%"
    if defined GPU_MODE set "PLAN_ARGS=!PLAN_ARGS! --gpu-mode %GPU_MODE%"
    echo  [check] config written and validated - engine probe:
    "%EXE%" !PLAN_ARGS!
    if errorlevel 1 ( echo  [x] gpu-plan probe failed ^(exit !ERRORLEVEL!^) - see the message above. & pause & exit /b 7 )
    echo  [check] done - nothing started.
    exit /b 0
)

rem ---- big-block prewarm in front of the engine's small reads ---------------
if /i not "%PREWARM%"=="0" (
    if exist "%CLI%\prewarm-muse-q6kxl.log" del "%CLI%\prewarm-muse-q6kxl.log"
    start "basalt-prewarm-muse-q6kxl" /b /low "%PY%" "%ROOT%pack_prewarm.py" --pack "%PACK%" --engine basalt.exe --block-mib %PREWARM_BLOCK_MIB% --threads %PREWARM_THREADS% --ahead-mib %PREWARM_AHEAD_MIB% --min-free-mib %PREWARM_MIN_FREE_MIB% --max-minutes %PREWARM_MAX_MINUTES% --log "%CLI%\prewarm-muse-q6kxl.log"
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
exit /b 0

rem ---- helpers ------------------------------------------------------------
:make_venv
rem Creates %ROOT%.venv when it is missing: `uv sync --frozen` from uv.lock when uv is
rem installed, else python -m venv with Python 3.12+ + pip install -r requirements.txt.
echo.
echo  creating .venv in %ROOT% ...
if not exist "%ROOT%uv.lock" goto :make_venv_pip
where uv >nul 2>nul
if errorlevel 1 goto :make_venv_pip
set "VIRTUAL_ENV="
pushd "%ROOT%"
uv sync --frozen
popd
if exist "%ROOT%.venv\Scripts\python.exe" (
    echo         .venv created with uv sync.
    goto :eof
)
echo  [warn] uv sync failed - falling back to python -m venv + pip.
:make_venv_pip
set "PYC="
py -3.12 --version >nul 2>nul
if not errorlevel 1 set "PYC=py -3.12"
if defined PYC goto :make_venv_pip_run
python -c "import sys; sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>nul
if not errorlevel 1 set "PYC=python"
:make_venv_pip_run
if not defined PYC (
    echo  [x] No uv and no Python 3.12+ found - install Python 3.12+ ^(or uv^) and run this file again.
    goto :eof
)
%PYC% -m venv "%ROOT%.venv"
if errorlevel 1 (
    echo  [x] python -m venv failed.
    goto :eof
)
"%ROOT%.venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet -r "%ROOT%requirements.txt"
if errorlevel 1 (
    echo  [x] pip install -r requirements.txt failed - the .venv is incomplete.
    goto :eof
)
echo         .venv created with %PYC% and requirements.txt.
goto :eof

:check_env
rem %* = the Basalt tree to check (%ROOT%, or the DAWNC fork's folder). Sets ERRORLEVEL 0
rem when %PY% holds exactly what that tree's uv.lock pins, 1 when it does not and could
rem not be repaired. Asks the engine's own check (serve\doctor.py) so the answer is the
rem one `basalt serve` gives, then repairs with `uv sync --frozen` - which installs from
rem that same uv.lock - and asks once more.
set "ENV_TREE=%~1"
if not defined ENV_TREE set "ENV_TREE=%ROOT%"
set "ENV_PROB="
for /f "usebackq delims=" %%p in (`"%PY%" "%ROOT%tools\env_check.py" "%ENV_TREE%" 2^>nul`) do if not defined ENV_PROB set "ENV_PROB=%%p"
if not defined ENV_PROB exit /b 0
echo  [warn] the .venv does not match %ENV_TREE%\uv.lock:
echo         !ENV_PROB!
echo         repairing with uv sync ...
where uv >nul 2>nul
if errorlevel 1 goto :check_env_pip
set "VIRTUAL_ENV="
pushd "%ENV_TREE%"
uv sync --frozen
popd
for /f "usebackq delims=" %%p in (`"%PY%" "%ROOT%tools\env_check.py" "%ENV_TREE%" 2^>nul`) do set "ENV_PROB=%%p"
if not defined ENV_PROB (
    echo         .venv now matches %ENV_TREE%\uv.lock.
    exit /b 0
)
echo  [warn] still off after uv sync: !ENV_PROB!
exit /b 1
:check_env_pip
echo  [warn] uv is not installed - falling back to pip and requirements.txt.
"%PY%" -m pip install --disable-pip-version-check --quiet -r "%ROOT%requirements.txt"
for /f "usebackq delims=" %%p in (`"%PY%" "%ROOT%tools\env_check.py" "%ENV_TREE%" 2^>nul`) do set "ENV_PROB=%%p"
if not defined ENV_PROB (
    echo         .venv now matches %ENV_TREE%\uv.lock.
    exit /b 0
)
echo  [x] still off after pip: !ENV_PROB!
exit /b 1
