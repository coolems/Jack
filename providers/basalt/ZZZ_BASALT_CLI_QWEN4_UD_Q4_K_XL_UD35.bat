@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen4-35B-A3B UD-Q4_K_XL UD3.5 (port 8082)

rem  ZZZ_BASALT_CLI_QWEN4_UD_Q4_K_XL_UD35.bat - Basalt serve for
rem  Qwen4-35B-A3B-UD-Q4_K_XL-UD3.5.basalt (Unsloth UD-Q4_K_XL, UD3.5 imatrix).
rem  Usage:  <this file>          write config, start the server
rem          <this file> check    write config, print the GPU plan, exit
rem  Env:    BASALT_ROOT=<dir>   run another checkout   BASALT_API_KEY=<key>   Bearer key on /v1/*
rem  Pack:   F:\MODELS\Basalt_qwen4_u3.5dynamic\Qwen4-35B-A3B-UD-Q4_K_XL-UD3.5.basalt (.basalt v2, 36.03 GiB)
rem  Docs:   docs\models\qwen4-35b-a3b.md, docs\configuration\index.md,
rem          docs\configuration\sampling.md, docs\configuration\gpus.md
rem  Port 8082 is this endpoint's port (shared with the other Basalt CLIs:
rem  one Basalt server at a time; the preflight refuses a taken 8082).
rem  Knobs below are the engine's own --gpu-plan for this pack on a 32 GB
rem  card: quality_flags --spec 5 --adapt-swaps 0 --peer-adapt-swaps 0
rem  --resident-experts. At 262144 context int8 holds 2704 of 10240 experts
rem  (~5.65 GiB) on the card; the rest stay in RAM. 524288 would drop that
rem  to 1191 experts; this file runs 524288 context.

set "ROOT=%~dp0"
if defined BASALT_ROOT ( set "ROOT=%BASALT_ROOT%" & if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\" )
set "MODE=%~1"

rem ---- pack ----------------------------------------------------------------
set "PACKJSON=F:/MODELS/Basalt_qwen4_u3.5dynamic/Qwen4-35B-A3B-UD-Q4_K_XL-UD3.5.basalt"
set "PACK=F:\MODELS\Basalt_qwen4_u3.5dynamic\Qwen4-35B-A3B-UD-Q4_K_XL-UD3.5.basalt"
set "PACK_BYTES=38692280007"
set "PACK_GIB=36.03"

rem ---- knobs ---------------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
set "ALIAS=qwen4-35b-a3b-ud-q4k-xl-ud3.5"
set "MAX_RUNNING=1"
rem 262144 keeps 2704 of 10240 experts on the 32 GB card (gpu-plan probe);
rem 524288 would keep only 1191 - more experts stay in RAM at 512K context.
set "MAX_CONTEXT=524288"
rem int8 KV: 12,097 bytes per position over the 10 QSA layers, ~6.05 GiB at 524288.
set "KV=int8"
set "GPU=0"
set "GPU_MODE="
rem vision dynamic stages the tower in pinned host RAM and loads it only when an
rem image arrives (0 GiB idle VRAM); --vision off saves that RAM instead.
set "VISION=dynamic"
rem gpu-plan reserve for Qwen4-35B-A3B on Windows (engine default 700).
set "VRAM_RESERVE=700"
set "RAM_RESERVE=4096"
rem --spec 5: the engine's quality_flags for this pack (spec 8 is the
rem generic default; gpu-plan reports the quality set with 5).
set "SPEC=5"
rem ple-io direct streams the n-gram table from SSD so it takes no RAM (engine default).
set "PLE_IO=direct"
rem heartbeat timeout: an SSD expert read can run past the 60 s default.
set "STALL_SECONDS=180"
rem quality_flags for this pack: keep the experts the GPU does not hold in
rem page-locked RAM and freeze the adaptive tier (spilled experts are
rem read-only from RAM here, so swaps only churn the card tier).
set "RESIDENT_EXPERTS=1"
set "ADAPT_SWAPS=0"
set "PEER_ADAPT_SWAPS=0"
set "TEMPERATURE=1"
rem reasoning-effort: xhigh is the template default (overthinking); low cuts thinking tokens by half.
set "REASONING_EFFORT=low"
rem presence 1.5 over a 600-token window is the value measured here to break this
rem pack's phrase loops (the model file's own window is 64).
set "PRESENCE=1.5"
set "PENALTY_LAST_N=600"
rem answer-room: auto (engine default) keeps a quarter of the request's output cap
rem for the answer and cuts thinking early; 0 = no reserve, N = fixed reserve.
set "ANSWER_ROOM=auto"
rem idle-park: a conversation with no turn for this long leaves VRAM (cells back to the KV pool and expert cache); 0 = never.
set "IDLE_SECONDS=900"
rem free-RAM gate: host total for this pack is 22,185,574,400 bytes (~21.2 GiB)
rem of experts in RAM above RAM_RESERVE; 36 GiB free is a sane floor for the
rem resident-experts arena on a 64 GiB box. If this still refuses, lower
rem MAX_CONTEXT (shrinks the int8 KV cache) or RAM_RESERVE.
set "NEED_FREE_MIB=36864"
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
set "CFG=%CLI%\basalt-cli-qwen4-35b-a3b-ud-q4k-xl-ud3.5.json"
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
    echo      Rebuild with convert.py --gguf from Unsloth's Qwen4-35B-A3B UD-Q4_K_XL GGUF.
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
>> "%CFG%" echo     "presence-penalty": %PRESENCE%,
>> "%CFG%" echo     "penalty-last-n": %PENALTY_LAST_N%,
>> "%CFG%" echo     "conversation-idle-seconds": %IDLE_SECONDS%,
>> "%CFG%" echo     "answer-room": %ANSWER_ROOM_JSON%
>> "%CFG%" echo   }],
>> "%CFG%" echo   "engine": {
>> "%CFG%" echo     "vram-reserve-mib": %VRAM_RESERVE%,
>> "%CFG%" echo     "ram-reserve-mib": %RAM_RESERVE%,
>> "%CFG%" echo     "spec": %SPEC%,
>> "%CFG%" echo     "stall-seconds": %STALL_SECONDS%,
>> "%CFG%" echo     "ple-io": "%PLE_IO%",
if /i "%RESIDENT_EXPERTS%"=="1" >> "%CFG%" echo     "resident-experts": true,
>> "%CFG%" echo     "adapt-swaps": %ADAPT_SWAPS%,
>> "%CFG%" echo     "peer-adapt-swaps": %PEER_ADAPT_SWAPS%
>> "%CFG%" echo   },
>> "%CFG%" echo   "server": { "host": "%HOST%", "port": %PORT% }
>> "%CFG%" echo }
"%PY%" -c "import json,sys; json.load(open(sys.argv[1], encoding='utf-8-sig')); print('[OK] run config valid JSON:', sys.argv[1])" "%CFG%" 2>nul
if errorlevel 1 ( echo  [x] The run config written to %CFG% is not valid JSON - fix it before starting. & pause & exit /b 4 )

rem ---- enough free RAM for the experts that spill out of VRAM? --------------
set "FREE_MIB="
for /f "tokens=1 delims=" %%a in ('powershell -NoProfile -Command "[int]((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024)"') do set "FREE_MIB=%%a"
if defined FREE_MIB if %FREE_MIB% LSS %NEED_FREE_MIB% (
    echo  [x] Only %FREE_MIB% MiB of RAM free - this endpoint wants ~%NEED_FREE_MIB% MiB.
    echo      Close the other model servers ^(other Basalt CLIs, Strata^) first.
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
echo   kv %KV%  spec %SPEC%  vision %VISION%  ple-io %PLE_IO%  stall %STALL_SECONDS%s
echo   sampling temp %TEMPERATURE%  effort %REASONING_EFFORT%  presence %PRESENCE%  last-n %PENALTY_LAST_N%  answer-room %ANSWER_ROOM%  idle-park %IDLE_SECONDS%s
echo   reserves vram %VRAM_RESERVE% MiB  ram %RAM_RESERVE% MiB  need free %NEED_FREE_MIB% MiB
if /i "%PREWARM%"=="0" ( echo   prewarm  off ) else ( echo   prewarm  %PREWARM_BLOCK_MIB% MiB x%PREWARM_THREADS% streams, %PREWARM_AHEAD_MIB% MiB ahead, log cli\prewarm.log )
echo   api key  %BASALT_API_KEY%
echo   listen   http://%HOST%:%PORT%   LAN http://%LANIP%:%PORT%   ^(OpenAI + Anthropic^)
echo   config   %CFG%   log %USERPROFILE%\.cache\basalt\^<id^>\engine.log
echo.

if /i "%MODE%"=="check" (
    set "PLAN_ARGS=--gpu-plan --model "%PACK%" --gpu %GPU% --max-context %MAX_CONTEXT% --kv %KV% --ple-io %PLE_IO% --spec %SPEC% --adapt-swaps %ADAPT_SWAPS% --peer-adapt-swaps %PEER_ADAPT_SWAPS% --vram-reserve-mib %VRAM_RESERVE% --ram-reserve-mib %RAM_RESERVE%"
    if /i "%RESIDENT_EXPERTS%"=="1" set "PLAN_ARGS=!PLAN_ARGS! --resident-experts"
    if defined GPU_MODE set "PLAN_ARGS=!PLAN_ARGS! --gpu-mode %GPU_MODE%"
    echo  [check] config written and validated - engine probe:
    "%EXE%" !PLAN_ARGS!
    if errorlevel 1 ( echo  [x] gpu-plan probe failed ^(exit !ERRORLEVEL!^) - see the message above. & pause & exit /b 7 )
    echo  [check] done - nothing started.
    exit /b 0
)

rem ---- big-block prewarm in front of the engine's small reads ---------------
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
