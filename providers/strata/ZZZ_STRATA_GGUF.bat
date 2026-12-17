@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Strata provider - GGUF starter

rem ===========================================================================
rem  ZZZ_STRATA_GGUF.bat - starter launcher for a model file that is not here yet.
rem
rem  It starts the Strata provider in this folder on a model you point it at: a
rem  folder of shards, one .gguf, or one .strata file. Nothing is downloaded and
rem  nothing is installed - if the file is missing it says so and stops.
rem
rem  Weights: %ROOT%models   (put the file there, or name another path below)
rem  Engine : %ROOT%components   (locked by update.bat, never by this file)
rem
rem  Usage:
rem    ZZZ_STRATA_GGUF.bat                     serve whatever is in models\
rem    ZZZ_STRATA_GGUF.bat D:\X\model.gguf     serve that file
rem    ZZZ_STRATA_GGUF.bat check               run the checks, print the plan, start nothing
rem    extra arguments are passed through:  ZZZ_STRATA_GGUF.bat --context 65536
rem ===========================================================================

set "ROOT=%~dp0"
set "MODE=%~1"
set "PZ=pause"
if /i "%MODE%"=="check" set "PZ="

rem ---- what this file starts -------------------------------------------------
rem One path: a folder, one .gguf or one .strata file. Empty = the models folder.
rem Default model: Qwen4-35B-A3B Q8_0 (shards downloaded into models\).
rem Point MODELPATH at the first shard - the engine loads -00002-of-00002 itself.
set "Q8MODEL=%ROOT%models\Qwen4-35B-A3B-Q8_0-00001-of-00002.gguf"
if exist "%Q8MODEL%" (set "MODELPATH=%Q8MODEL%") else (set "MODELPATH=%ROOT%models")
set "LABEL="

rem ---- serving knobs ---------------------------------------------------------
rem 8081 = config\config.py STRATA_SERVER_PORT, so Jack's strata backend finds it.
rem 4 slots = the 'concurrency' of the 127.0.0.1:8081 entry in config\strata_servers.json.
set "PORT=8081"
set "LISTEN=0.0.0.0"
set "PARALLEL=4"
set "CONTEXT="
set "KV="
set "NOAUTH=1"

if /i "%MODE%"=="check" goto args_done
if /i "%MODE%"=="help"  goto usage
if "%~1"=="" goto args_done
if not exist "%~1" goto bad_model_arg
set "MODELPATH=%~1"
shift
:args_done

set "STRATA=%ROOT%strata.cmd"
set "ENGINE="
for /d %%d in ("%ROOT%components\engine\*") do set "ENGINE=%%d"

rem ---- preflight ------------------------------------------------------------
if not exist "%ROOT%control\strata.py" (
    echo  [x] Not a Strata provider folder: "%ROOT%control\strata.py" is missing.
    echo      control\, components\ and models\ must sit next to this file.
%PZ%
    exit /b 2
)
if not defined ENGINE (
    echo  [x] No engine installed in "%ROOT%components\engine".
    echo      Get it first:  update.bat engine
%PZ%
    exit /b 2
)
if not exist "%MODELPATH%" (
    echo  [x] Model path does not exist: %MODELPATH%
    echo      Download a GGUF into models\ first:  STRATA_GET_GGUF.bat ^<repo^> ^<file^>
%PZ%
    exit /b 2
)
set "ISDIR=0"
if exist "%MODELPATH%\" set "ISDIR=1"
if "%ISDIR%"=="1" (
    set "FOUND="
    for %%f in ("%MODELPATH%\*.gguf") do set "FOUND=%%f"
    for %%f in ("%MODELPATH%\*.strata") do set "FOUND=%%f"
    if not defined FOUND (
        echo  [x] No model file in %MODELPATH%
        echo      *.gguf and *.strata are what Strata reads. Nothing is downloaded here;
        echo      put a file in that folder or run:  STRATA_GET_GGUF.bat ^<repo^> ^<file^>
%PZ%
        exit /b 2
    )
)

if not defined CONTEXT set "CONTEXTARGS="
if defined CONTEXT set "CONTEXTARGS=--context %CONTEXT%"
if not defined KV set "KVARGS="
if defined KV set "KVARGS=--kv %KV%"
if "%NOAUTH%"=="1" set "AUTHARGS=--no-api-key"

set "ARGS=launch --model-path "%MODELPATH%" --listen %LISTEN% --port %PORT% --parallel %PARALLEL% %CONTEXTARGS% %KVARGS% %AUTHARGS% --yes"
if defined LABEL set "ARGS=%ARGS% --custom-label "%LABEL%""

echo.
echo  ============================================================
echo   Strata provider - GGUF starter
echo   engine     %ENGINE%
echo   model      %MODELPATH%
echo   listening  %LISTEN%:%PORT%   slots %PARALLEL%
if defined CONTEXT echo   context    %CONTEXT%
if defined KV echo   kv         %KV%
echo   api        http://localhost:%PORT%/v1   OpenAI-compatible
echo  ============================================================
echo.

if /i "%MODE%"=="check" (
    echo  [check] plan only - nothing is started, nothing is downloaded:
    echo    strata.cmd %ARGS% --plan %2 %3 %4 %5
    "%STRATA%" %ARGS% --plan %2 %3 %4 %5
    exit /b %errorlevel%
)

rem ---- start (foreground: the launch screen, then the monitor) ---------------
cd /d "%ROOT%"
"%STRATA%" %ARGS% %1 %2 %3 %4 %5

echo.
echo  strata launch exited (code %ERRORLEVEL%).
%PZ%
endlocal & exit /b %errorlevel%

:bad_model_arg
echo  [x] Not a path: %~1
echo      Pass an existing folder, .gguf or .strata file, or use "check".
%PZ%
exit /b 2

:usage
echo  ZZZ_STRATA_GGUF.bat [path] [check] [extra strata launch flags]
echo    no path    serve what is in models\
echo    path       a folder of shards, one .gguf or one .strata file
echo    check      print the plan, start nothing
exit /b 0
