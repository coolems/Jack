@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Muse Glimmer 1.5 30B Uncensored MXFP8 (port 8083)

rem  ZZZ_BASALT_CLI_MUSE_GLIMMER_UNCENSORED_MXFP8.bat - Basalt serve for
rem  Muse-Glimmer-1.5-30B-Uncensored-MXFP8.basalt (Le-Labs abliterated Muse Glimmer 1.5 30B,
rem  text in MXFP8 (type 46) + Meta's vision tower + DFlash 2 drafter).
rem  Documented: mean KLD 0.0084 vs BF16, top-1 agreement 97.19% (same MXFP8 rounding as
rem  Meta's BF16 model); 340 answered / 6 refused of 357 harmful prompts (LeLabs card).
rem  Needs engine 0.11.0+ (this tree is 0.12.0).
rem  Usage:  <this file>          write config, start the server
rem          <this file> check    write config, print the GPU plan, exit
rem          <this file> verify   hash-check the downloaded pack against the published SHA-256
rem  Env:    BASALT_ROOT=<dir>   run another checkout   BASALT_API_KEY=<key>   Bearer key on /v1/*
rem  Pack:   F:\MODELS\Basalt_MuseGlimmer_MXFP8_uncensored\Muse-Glimmer-1.5-30B-Uncensored-MXFP8.basalt (.basalt v2, 30.14 GiB)
rem          https://huggingface.co/Le-Labs/Muse-Glimmer-1.5-30B-Uncensored-Basalt-MXFP8
rem  Docs:   upstream docs\models\museglimmer.md (github.com/jesdga95/basalt), docs\configuration\index.md
rem  Port 8082 keeps this endpoint clear of 8081 (NVQ6), 8082 (Qwen).

set "ROOT=%~dp0"
if defined BASALT_ROOT ( set "ROOT=%BASALT_ROOT%" & if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\%" )
set "MODE=%~1"

rem ---- pack ----------------------------------------------------------------
set "PACKJSON=F:/MODELS/Basalt_MuseGlimmer_MXFP8_uncensored/Muse-Glimmer-1.5-30B-Uncensored-MXFP8.basalt"
set "PACK=F:\MODELS\Basalt_MuseGlimmer_MXFP8_uncensored\Muse-Glimmer-1.5-30B-Uncensored-MXFP8.basalt"
set "PACK_BYTES=32362396251"
set "PACK_GIB=30.14"
set "PACK_SHA=7ee0dea341a69006cad6c9c771828134235fc7e13e7bf4df054640b73142c2e7"

rem ---- knobs ---------------------------------------------------------------
set "PORT=8083"
set "HOST=0.0.0.0"
set "ALIAS=muse-glimmer-1.5-30b-uncensored-mxfp8"
set "MAX_RUNNING=1"
rem MXFP8 pack on one 32 GB card: text weights 26.8 GiB + DFlash 2 drafter 1.74 GiB
rem + int8 KV at 131072 (~0.86 GiB, 13 global layers). At load the engine reported
rem 131072/int8 needs 2657 MiB (502 MiB of it the 512 MiB reserve) with only 2507 MiB
rem available after weights - 150 MiB short. VRAM_RESERVE is cut to 128 MiB below
rem (saves ~384 MiB), so the same 130K/int8 fits with ~230 MiB to spare. Keep the card
rem otherwise idle at load; switch KV to nvfp4 (~476 MiB at 131072) if another
rem process holds VRAM.
set "MAX_CONTEXT=131072"
rem int8 KV: 6.9 KiB per position (13 global layers). fp16 = 13 KiB per position,
rem nvfp4 = 3.7 KiB - switch KV to nvfp4 if you want more context.
set "KV=int8"
set "GPU=0"
set "GPU_MODE="
rem vision dynamic stages the 1.61 GiB tower in pinned host RAM and loads it only when an
rem image arrives (0 GiB idle VRAM); --vision off saves that ~1.61 GiB of RAM instead.
set "VISION=dynamic"
set "VRAM_RESERVE=128"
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
set "CFG=%CLI%\basalt-cli-muse-glimmer-1.5-30b-uncensored-mxfp8.json"
set "ENGINEV=?"
if exist "%ROOT%.basalt_version" for /f "usebackq delims=" %%v in ("%ROOT%.basalt_version") do set "ENGINEV=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" ( echo  [x] Engine missing: %EXE% & pause & exit /b 2 )
if not exist "%PY%" call :make_venv
if not exist "%PY%"  ( echo  [x] Python venv missing: %PY% and it could not be created - see above. & pause & exit /b 2 )
rem An update can move uv.lock past the packages this .venv holds, and `basalt serve`
rem refuses such a tree before it loads anything. Repair it here instead of failing.
call :check_env "%ROOT%"
if errorlevel 1 ( echo  [x] The .venv does not match uv.lock and could not be repaired - see above. & pause & exit /b 8 )
if not exist "%PACK%" (
    echo  [x] Model pack missing: %PACK%
    echo      Download: https://huggingface.co/Le-Labs/Muse-Glimmer-1.5-30B-Uncensored-Basalt-MXFP8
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
if /i "%PREWARM%"=="0" ( echo   prewarm  off ) else ( echo   prewarm  %PREWARM_BLOCK_MIB% MiB x%PREWARM_THREADS% streams, %PREWARM_AHEAD_MIB% MiB ahead, log cli\prewarm-muse-uncensored.log )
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
    if exist "%CLI%\prewarm-muse-uncensored.log" del "%CLI%\prewarm-muse-uncensored.log"
    start "basalt-prewarm-muse-uncensored" /b /low "%PY%" "%ROOT%pack_prewarm.py" --pack "%PACK%" --engine basalt.exe --block-mib %PREWARM_BLOCK_MIB% --threads %PREWARM_THREADS% --ahead-mib %PREWARM_AHEAD_MIB% --min-free-mib %PREWARM_MIN_FREE_MIB% --max-minutes %PREWARM_MAX_MINUTES% --log "%CLI%\prewarm-muse-uncensored.log"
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
