@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt CLI - Qwen3.8-Flash-Next UD-Q4_K_XL (port 8082)

rem  ZZZ_BASALT_CLI_QWEN38_FLASH_NEXT_Q4_K_XL.bat - Basalt serve for Qwen3.8-FN-UD-Q4_K_XL.basalt.
rem  Usage:  <this file>          write config, start the server
rem          <this file> check    write config, print the GPU plan, exit
rem  Env:    BASALT_ROOT=<dir>   run another checkout   BASALT_API_KEY=<key>   Bearer key on /v1/*
rem  Pack:   F:\MODELS\Basalt_qwen3.8-flash-next-q4\Qwen3.8-FN-UD-Q4_K_XL.basalt (.basalt v2, 107.39 GiB)
rem  Docs:   docs\models\qwen38-flash-next.md, docs\configuration\index.md,
rem          docs\configuration\sampling.md, docs\configuration\gpus.md
rem  Port 8082 is shared with ZZZ_BASALT_CLI_QWEN4_MXFP8.bat: one at a time (the
rem  preflight refuses while the other one listens).

set "ROOT=%~dp0"
if defined BASALT_ROOT ( set "ROOT=%BASALT_ROOT%" & if not "!ROOT:~-1!"=="\" set "ROOT=!ROOT!\%" )
set "MODE=%~1"

rem ---- pack ----------------------------------------------------------------
set "PACKJSON=F:/MODELS/Basalt_qwen3.8-flash-next-q4/Qwen3.8-FN-UD-Q4_K_XL.basalt"
set "PACK=F:\MODELS\Basalt_qwen3.8-flash-next-q4\Qwen3.8-FN-UD-Q4_K_XL.basalt"
set "PACK_BYTES=115307561176"
set "PACK_GIB=107.39"

rem ---- knobs ---------------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
set "ALIAS=qwen3.8-flash-next-ud-q4-k-xl"
set "MAX_RUNNING=1"
rem 262,144 native ceiling; past it needs --rope-scaling yarn (not set here).
set "MAX_CONTEXT=262144"
set "KV=int8"
set "GPU=0"
set "GPU_MODE="
set "VISION=dynamic"
set "VRAM_RESERVE=512"
set "RAM_RESERVE=8192"
set "SPEC=8"
set "TEMPERATURE=1"
rem answer-room: auto (engine default) keeps a quarter of the request's output cap
rem for the answer and cuts thinking early; 0 = no reserve, N = fixed reserve.
set "ANSWER_ROOM=0"
rem GiB of experts page-locked in RAM, hottest first. Without it --gpu-plan says
rem no ("the experts need 71 GiB of RAM, 56 GiB is available"); 21 gives verdict ram.
set "RESIDENT_BUDGET_GIB=21"
rem = budget 21504 + host.pinned 644 + 2048 host memory after start + RAM_RESERVE
rem 8192, rounded up. The plan's host.total ignores resident-budget-gib.
set "NEED_FREE_MIB=32768"
rem PREWARM=0 = engine only.
set "PREWARM=1"
set "PREWARM_BLOCK_MIB=8"
set "PREWARM_THREADS=8"
set "PREWARM_AHEAD_MIB=768"
set "PREWARM_MIN_FREE_MIB=12288"
set "PREWARM_MAX_MINUTES=30"

set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CLI=%ROOT%cli"
set "CFG=%CLI%\basalt-cli-qwen3.8-flash-next-ud-q4-k-xl.json"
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
    echo      Download: https://huggingface.co/jesdga/Qwen3.8-Flash-Next-Basalt/tree/main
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
>> "%CFG%" echo     "answer-room": %ANSWER_ROOM_JSON%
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
if errorlevel 1 ( echo  [x] The run config written to %CFG% is not valid JSON - fix it before starting. & pause & exit /b 4 )

rem ---- enough free RAM for the pack's RAM side? -----------------------------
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
echo   kv %KV%  spec %SPEC%  vision %VISION%
echo   sampling temp %TEMPERATURE%  answer-room %ANSWER_ROOM%
echo   reserves vram %VRAM_RESERVE% MiB  ram %RAM_RESERVE% MiB  experts in ram %RESIDENT_BUDGET_GIB% GiB  need free %NEED_FREE_MIB% MiB
if /i "%PREWARM%"=="0" ( echo   prewarm  off ) else ( echo   prewarm  %PREWARM_BLOCK_MIB% MiB x%PREWARM_THREADS% streams, %PREWARM_AHEAD_MIB% MiB ahead, log cli\prewarm.log )
echo   api key  %BASALT_API_KEY%
echo   listen   http://%HOST%:%PORT%   LAN http://%LANIP%:%PORT%   ^(OpenAI + Anthropic^)
echo   config   %CFG%   log %USERPROFILE%\.cache\basalt\^<id^>\engine.log
echo.

if /i "%MODE%"=="check" (
    set "PLAN_ARGS=--gpu-plan --model "%PACK%" --gpu %GPU% --max-context %MAX_CONTEXT% --kv %KV% --vram-reserve-mib %VRAM_RESERVE% --ram-reserve-mib %RAM_RESERVE% --resident-budget-gib %RESIDENT_BUDGET_GIB%"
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
echo.
echo  Basalt server exited (code %ERRORLEVEL%).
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
