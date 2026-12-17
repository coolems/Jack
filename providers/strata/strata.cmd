@echo off
setlocal EnableExtensions
chcp 65001 >nul

rem ===========================================================================
rem  strata.cmd - the entry point of the Strata provider in this folder.
rem
rem  The terminal distribution in control\ is self-contained (it carries its own
rem  Python) but it looks for models, components and run configs in the per-user
rem  Strata folders by default. This wrapper keeps everything inside the provider:
rem    STRATA_COMPONENTS_DIR = <here>\components   the engine it uses
rem    STRATA_DATA_DIR       = <here>\data         run configs, presets, evidence
rem  so this folder never touches %LOCALAPPDATA%\Strata (the desktop app's).
rem
rem  Everything control\ offers works through it:
rem    strata.cmd --help
rem    strata.cmd components engine          which engine this folder would start
rem    strata.cmd components engines         what is installed here
rem    strata.cmd launch --model-path models --plan
rem    strata.cmd serve --profile data\... --port 8081
rem ===========================================================================

set "HERE=%~dp0"
if not exist "%HERE%control\strata.py" (
    echo  strata: "%HERE%control\strata.py" is missing - this is not a Strata provider folder. 1>&2
    exit /b 2
)

rem the private runtime must not read the user's site-packages or PYTHONHOME
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONHOME="
set "PYTHONPATH="
if not exist "%HERE%components" mkdir "%HERE%components" >nul 2>nul
if not exist "%HERE%data"       mkdir "%HERE%data" >nul 2>nul
set "STRATA_COMPONENTS_DIR=%HERE%components"
set "STRATA_DATA_DIR=%HERE%data"
set "STRATA_INSTALL_DIR=%HERE%control"

call "%HERE%control\bin\strata.cmd" %*
exit /b %errorlevel%
