@echo off
setlocal EnableExtensions
title Basalt CLI - qwen3.8-27b-quasar-nvfp4 (port 8082, minimal)

rem bare-minimal launcher, Qwen3.8-27B QUASAR NVFP4: vars -> config -> basalt.exe serve
rem full documented twin: ZZZ_BASALT_CLI_QWEN38_27B_QUASAR_NVFP4.bat (port 8090)
set "ROOT=%~dp0"
set "EXE=%ROOT%bin\basalt.exe"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "CFG=%ROOT%cli\basalt-cli-qwen3.8-27b-quasar-nvfp4-min.json"
set "PACK=C:\Transfer\Models\Basalt_qwen3.8-27b\Qwen3.8-27B-QUASAR-NVFP4.basalt"
set "PACKJSON=C:/Transfer/Models/Basalt_qwen3.8-27b/Qwen3.8-27B-QUASAR-NVFP4.basalt"
set "PORT=8082"
set "ALIAS=qwen3.8-27b-quasar-nvfp4"

if not exist "%PACK%" ( echo  [x] Model pack missing: %PACK% ^(download unfinished?^) & pause & exit /b 2 )
if not exist "%ROOT%cli" mkdir "%ROOT%cli"

> "%CFG%" echo {"version":2,"models":[{"model":"%PACKJSON%","alias":"%ALIAS%","gpu":"0","kv":"int8","max-context":262144,"vision":"dynamic","fit-max-tokens":true,"max-running":1,"temperature":1}],"engine":{"vram-reserve-mib":0,"ram-reserve-mib":8192,"spec":16},"server":{"host":"0.0.0.0","port":%PORT%}}

set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONHOME="
set "PYTHONPATH="
cd /d "%ROOT%"
"%EXE%" serve --config "%CFG%" --python "%PY%"
echo  Basalt exited ^(code %ERRORLEVEL%^).
pause
