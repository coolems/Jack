@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Strata provider - get a model file

rem ===========================================================================
rem  STRATA_GET_GGUF.bat - fetch ONE model file into models\ and nothing else.
rem
rem  Nothing here is downloaded on its own: you name the Hugging Face repository
rem  and the file inside it, this saves it as models\<file> with curl (resumable,
rem  so a broken download continues where it stopped).
rem
rem  Usage:
rem    STRATA_GET_GGUF.bat ^<repo^> ^<file-in-repo^>
rem    STRATA_GET_GGUF.bat ^<repo^> ^<file-in-repo^> -Check
rem
rem  Examples:
rem    STRATA_GET_GGUF.bat unsloth/Qwen4-35B-A3B-GGUF UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL.gguf
rem    STRATA_GET_GGUF.bat unsloth/Qwen3.6-35B-A3B-GGUF Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf
rem
rem  A split model (…-00001-of-00002.gguf) is several files: download every shard,
rem  then point ZZZ_STRATA_GGUF.bat at the folder that holds them.
rem  After the download:  ZZZ_STRATA_GGUF.bat check
rem ===========================================================================

set "ROOT=%~dp0"
set "MODELS=%ROOT%models"
set "REPO=%~1"
set "FILE=%~2"
set "CHECK=%~3"

if not exist "%ROOT%control\strata.py" (
    echo  [x] Not a Strata provider folder: "%ROOT%control\strata.py" is missing.
    pause
    exit /b 2
)
if "%REPO%"=="" goto usage
if "%FILE%"=="" goto usage

set "URL=https://huggingface.co/%REPO%/resolve/main/%FILE%?download=true"
for %%f in ("%FILE%") do set "NAME=%%~nxf"
set "DEST=%MODELS%\%NAME%"

if not exist "%MODELS%" mkdir "%MODELS%"

echo.
echo  repo   %REPO%
echo  file   %FILE%
echo  url    %URL%
echo  dest   %DEST%
echo.

if /i "%CHECK%"=="-Check" (
    echo  [check] head only, nothing is written:
    curl.exe -L -I --silent --show-error "%URL%"
    exit /b %errorlevel%
)

where curl.exe >nul 2>nul
if errorlevel 1 (
    echo  [x] curl.exe not found. Windows 10 1803+ ships it in System32;
    echo      otherwise download the file in a browser and drop it in %MODELS%
    pause
    exit /b 2
)

if exist "%DEST%" (
    echo  [i] %NAME% already exists - curl resumes it if it is short, skips it if it is whole.
)

curl.exe -L -C - --fail --retry 3 --retry-delay 5 -o "%DEST%" "%URL%"
set "RC=%ERRORLEVEL%"

echo.
if not "%RC%"=="0" (
    echo  [x] curl failed with %RC%. The partial file stays, so running this again resumes it.
    pause
    exit /b %RC%
)
for %%f in ("%DEST%") do echo  [ok] %%f  %%~zf bytes
echo  next:  ZZZ_STRATA_GGUF.bat check
endlocal & exit /b 0

:usage
echo  STRATA_GET_GGUF.bat ^<repo^> ^<file-in-repo^> [-Check]
echo.
echo  examples:
echo    STRATA_GET_GGUF.bat unsloth/Qwen4-35B-A3B-GGUF UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL.gguf
echo    STRATA_GET_GGUF.bat unsloth/Qwen3.6-35B-A3B-GGUF Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf
echo.
echo  Files land in %MODELS%
exit /b 4
