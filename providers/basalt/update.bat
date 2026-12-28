@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Basalt update - check GitHub for a newer release

rem ===========================================================================
rem  update.bat - keeps this Basalt install (a release-archive tree) current,
rem  and installs the newest release from scratch when bin\basalt.exe is missing.
rem
rem  This folder is what basalt-vX.Y.Z-windows-x64.zip unpacks to, so the
rem  update comes from the GitHub release archives, not from git.
rem
rem  What it does
rem    1. reads the version installed here: .basalt_version, else the newest
rem       docs\changelog\x.y.z.md  (nothing installed yet = fresh install of
rem       the newest release: no backup and no local version needed)
rem    2. asks github.com/jesdga95/basalt for its releases
rem    3. lists every release newer than this install and prints what changed
rem       (release notes, markdown stripped, paged with `more`)
rem    4. asks first; on yes it copies bin\ serve\ tools\ data\ docs\ to
rem       _backup\, downloads the release archive, checks its size and sha256,
rem       unpacks it and mirrors those five folders in, then re-syncs .venv
rem       from uv.lock with `uv sync --frozen` (pip and requirements.txt when uv
rem       is missing), and verifies the result against uv.lock. A missing .venv
rem       is created with Python 3.12+.
rem       pyproject.toml and uv.lock are copied in too: `basalt serve` checks
rem       the packages .venv holds against uv.lock and refuses a tree without it.
rem
rem  Never touched by an update: models\ (the packs), .venv\, cli\ (run
rem  configs), basalt_config.json and these .bat files.
rem
rem  Usage
rem    update.bat            check, show the changes, offer to update
rem    update.bat check      check and show the changes only, change nothing
rem    update.bat yes        no question asked (still refuses while basalt.exe
rem                          is running)
rem  With no bin\basalt.exe next to this file the newest release is installed
rem  here from scratch: archive, folders and .venv.
rem  Set GITHUB_TOKEN before running to escape the 60 requests/hour limit.
rem ===========================================================================

rem ---- paths ---------------------------------------------------------------
set "ROOT=%~dp0"
rem Optional override: run this file from anywhere and still use another root.
if defined BASALT_ROOT set "ROOT=%BASALT_ROOT%\"
set "MODE=%~1"
set "REPO=jesdga95/basalt"
set "WORK=%ROOT%.temp\update"
set "PS=powershell -NoProfile -ExecutionPolicy Bypass -Command"
set "TLS=[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12"

rem No bin\basalt.exe here means no Basalt yet: install the newest release.
set "FRESH="
if not exist "%ROOT%bin\basalt.exe" set "FRESH=1"
if not exist "%WORK%" mkdir "%WORK%"

rem ---- delete results of a previous run ------------------------------------
del /f /q "%WORK%\lv.txt" "%WORK%\status.txt" "%WORK%\newer.txt" "%WORK%\notes.txt" "%WORK%\releases.json" 2>nul

rem ---- 1. the version installed here ---------------------------------------
echo  [1/6] reading the version installed here ...
if defined FRESH goto :fresh_detect
%PS% "$ProgressPreference='SilentlyContinue'; %TLS%; $root='%ROOT%'; $lv=''; $s=Join-Path $root '.basalt_version'; if(Test-Path $s){ $lv=((Get-Content $s -TotalCount 1) -replace '\s','') }; if($lv -notmatch '^\d+\.\d+\.\d+$'){ $lv=''; $c=@(Get-ChildItem (Join-Path $root 'docs\changelog') -Filter '*.md' -ErrorAction SilentlyContinue | Where-Object { $_.BaseName -match '^\d+\.\d+\.\d+$' }); if($c.Count -gt 0){ $lv=($c | ForEach-Object { [version]$_.BaseName } | Sort-Object | Select-Object -Last 1).ToString() } }; if($lv){ Set-Content -LiteralPath (Join-Path $root '.temp\update\lv.txt') -Value $lv -Encoding ASCII } else { exit 3 }" >"%WORK%\detect.log" 2>&1
if errorlevel 1 goto :no_version
set "LOCALV="
set /p LOCALV=<"%WORK%\lv.txt"
if not defined LOCALV goto :no_version
rem Remember it, so the next run needs no changelog scan.
if not exist "%ROOT%.basalt_version" >"%ROOT%.basalt_version" echo %LOCALV%
echo         installed: %LOCALV%
set "ILOC=%LOCALV%"
goto :ver_done
:fresh_detect
echo         no install here yet - fresh install of the newest release
set "ILOC=fresh install"
:ver_done

rem ---- 2. what GitHub has -------------------------------------------------
echo  [2/6] asking github.com/%REPO% for its releases ...
%PS% "$ProgressPreference='SilentlyContinue'; %TLS%; $w='%WORK%'; $lp=Join-Path $w 'lv.txt'; $lv=''; if(Test-Path $lp){ $lv=(Get-Content $lp -TotalCount 1).Trim() }; $h=@{'User-Agent'='basalt-update-bat';'Accept'='application/vnd.github+json'}; if($env:GITHUB_TOKEN){ $h['Authorization']='Bearer '+$env:GITHUB_TOKEN }; $r=Invoke-RestMethod -Uri 'https://api.github.com/repos/jesdga95/basalt/releases?per_page=60' -Headers $h; $r | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $w 'releases.json') -Encoding UTF8; $st=@($r | Where-Object { -not $_.draft -and -not $_.prerelease -and $_.tag_name -match '^v?\d+\.\d+\.\d+$' }); if($st.Count -eq 0){ exit 4 }; $lt=$st | Sort-Object { [version]($_.tag_name.TrimStart('v')) } | Select-Object -Last 1; if($lv){ $new=@($st | Where-Object { [version]($_.tag_name.TrimStart('v')) -gt [version]$lv } | Sort-Object { [version]($_.tag_name.TrimStart('v')) }) } else { $new=@($lt) }; $a=$lt.assets | Where-Object { $_.name -like '*windows-x64.zip' } | Select-Object -First 1; $o=@(('LVER='+$lv),('LTAG='+$lt.tag_name),('LNAME='+$lt.name),('LDATE='+(([datetime]$lt.published_at).ToString('yyyy-MM-dd'))),('LURL='+$lt.html_url),('COUNT='+$new.Count),('ASSET='+$a.name),('SIZE='+$a.size),('DIGEST='+$a.digest),('AURL='+$a.browser_download_url)); Set-Content -LiteralPath (Join-Path $w 'status.txt') -Value $o -Encoding ASCII" >"%WORK%\fetch.log" 2>&1
if errorlevel 1 goto :no_fetch

call :getval status.txt LTAG
set "LTAG=%RET%"
call :getval status.txt LNAME
set "LNAME=%RET%"
call :getval status.txt LDATE
set "LDATE=%RET%"
call :getval status.txt LURL
set "LURL=%RET%"
call :getval status.txt COUNT
set "COUNT=%RET%"
call :getval status.txt ASSET
set "ASSET=%RET%"
call :getval status.txt SIZE
set "SIZE=%RET%"
call :getval status.txt DIGEST
set "DIGEST=%RET%"
call :getval status.txt AURL
set "AURL=%RET%"

echo.
echo  ============================================================
echo   installed here   %ILOC%
echo   newest release   %LTAG%   %LNAME%   %LDATE%
echo   %LURL%
echo  ============================================================

if "%COUNT%"=="0" goto :up_to_date

rem ---- 3. what changed ----------------------------------------------------
echo.
if defined FRESH (
    echo  [3/6] what the newest release brings:
) else (
    echo  [3/6] %COUNT% release^(s^) newer than %LOCALV%. What they change:
)
echo.
%PS% "$w='%WORK%'; $lp=Join-Path $w 'lv.txt'; $lv=''; if(Test-Path $lp){ $lv=(Get-Content $lp -TotalCount 1).Trim() }; $r=Get-Content (Join-Path $w 'releases.json') -Raw | ConvertFrom-Json; $st=@($r | Where-Object { -not $_.draft -and -not $_.prerelease -and $_.tag_name -match '^v?\d+\.\d+\.\d+$' }); if($lv){ $new=@($st | Where-Object { [version]($_.tag_name.TrimStart('v')) -gt [version]$lv } | Sort-Object { [version]($_.tag_name.TrimStart('v')) }) } else { $new=@($st | Sort-Object { [version]($_.tag_name.TrimStart('v')) } | Select-Object -Last 1) }; $list=@(); $sb=New-Object System.Text.StringBuilder; foreach($x in $new){ $d=([datetime]$x.published_at).ToString('yyyy-MM-dd'); $list+=('  '+$x.tag_name.PadRight(9)+$d+'   '+$x.name); $b=$x.body; $b=$b -replace '\[([^\]]+)\]\([^)]*\)','$1'; $b=$b -replace '(?m)^\s*#{1,6}\s*',''; $b=$b -replace '\*\*',''; $b=$b -replace '(?m)^\s*[-*]\s+','  - '; $b=$b -replace '\x60',''; [void]$sb.AppendLine(('=' * 78)); [void]$sb.AppendLine($x.name+'   ('+$x.tag_name+', '+$d+')'); [void]$sb.AppendLine($x.html_url); [void]$sb.AppendLine(('=' * 78)); [void]$sb.AppendLine($b.Trim()); [void]$sb.AppendLine('') }; [System.IO.File]::WriteAllText((Join-Path $w 'notes.txt'), $sb.ToString(), (New-Object System.Text.UTF8Encoding($false))); [System.IO.File]::WriteAllText((Join-Path $w 'newer.txt'), (($list -join [Environment]::NewLine)+[Environment]::NewLine), (New-Object System.Text.UTF8Encoding($false)))" >"%WORK%\notes.log" 2>&1
if errorlevel 1 goto :no_notes
type "%WORK%\newer.txt"
echo.
rem Paged only in a real console: `more` garbles a redirected run.
set "ISCONSOLE="
for /f "usebackq delims=" %%c in (`%PS% "if([Console]::IsOutputRedirected){'no'}else{'yes'}"`) do set "ISCONSOLE=%%c"
if /i not "%ISCONSOLE%"=="yes" goto :notes_plain
type "%WORK%\notes.txt" | more
goto :notes_done
:notes_plain
type "%WORK%\notes.txt"
:notes_done
echo.
echo  (the same text is in %WORK%\notes.txt)

if /i "%MODE%"=="check" (
    echo.
    echo  [check] nothing was changed. Run update.bat without "check" to install %LTAG%.
    echo.
    pause
    exit /b 0
)

rem ---- 4. ask -------------------------------------------------------------
echo.
if /i "%MODE%"=="yes" goto :confirmed
set "ASK=Install %LTAG% here, replacing %LOCALV%?"
if defined FRESH set "ASK=Fresh install: download and set up Basalt %LTAG% here?"
choice /c yn /n /m "  %ASK%  [Y]es / [N]o "
if errorlevel 2 goto :declined
:confirmed
if "%ASSET%"=="" goto :no_asset
if "%AURL%"=="" goto :no_asset

rem ---- 5. install ---------------------------------------------------------
rem A running engine holds bin\basalt.exe and serve\*.py open.
tasklist /nh /fo csv 2>nul | findstr /i /c:"basalt.exe" >nul
if not errorlevel 1 goto :engine_running

set "STAMP="
for /f "usebackq delims=" %%t in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmm"`) do set "STAMP=%%t"
if not defined STAMP set "STAMP=backup"
set "BK=%ROOT%_backup\basalt-%LOCALV%-%STAMP%"

echo.
if defined FRESH goto :backup_skip
echo  [4/6] backing up bin\ serve\ tools\ data\ docs\ to %BK%
for %%d in (bin serve tools data docs) do (
    if exist "%ROOT%%%d\" (
        robocopy "%ROOT%%%d" "%BK%\%%d" /E /NFL /NDL /NJH /NJS /R:1 /W:1 >nul
        if errorlevel 8 goto :backup_failed
    )
)
copy /y "%ROOT%requirements.txt" "%BK%\" >nul 2>nul
copy /y "%ROOT%pyproject.toml" "%BK%\" >nul 2>nul
copy /y "%ROOT%uv.lock" "%BK%\" >nul 2>nul
echo         backup done.
goto :backup_done
:backup_skip
echo  [4/6] no previous install to back up
:backup_done

echo.
echo  [5/6] downloading %ASSET% (%SIZE% bytes)
set "ZIP=%WORK%\%ASSET%"
if exist "%ZIP%" del /f /q "%ZIP%"
where curl.exe >nul 2>nul
if not errorlevel 1 (
    curl.exe -L --fail --retry 3 --retry-delay 2 -o "%ZIP%" "%AURL%"
) else (
    %PS% "$ProgressPreference='SilentlyContinue'; %TLS%; Invoke-WebRequest -Uri '%AURL%' -OutFile '%ZIP%'"
)
if not exist "%ZIP%" goto :download_failed
set "GOT="
for %%f in ("%ZIP%") do set "GOT=%%~zf"
if not "%GOT%"=="%SIZE%" (
    echo  [X] Size mismatch: got %GOT% bytes, the release says %SIZE%.
    goto :size_mismatch
)
set "WANT=%DIGEST:sha256:=%"
if not defined WANT goto :hash_skip
set "HASH="
for /f "skip=1 delims=" %%h in ('certutil -hashfile "%ZIP%" SHA256') do if not defined HASH set "HASH=%%h"
set "HASH=%HASH: =%"
if /i not "%HASH%"=="%WANT%" (
    echo  [X] sha256 mismatch.
    echo      got  %HASH%
    echo      want %WANT%
    goto :size_mismatch
)
echo         size and sha256 verified.
:hash_skip

set "EX=%WORK%\extract"
if exist "%EX%" rmdir /s /q "%EX%"
mkdir "%EX%"
where tar.exe >nul 2>nul
if not errorlevel 1 (
    tar.exe -xf "%ZIP%" -C "%EX%"
) else (
    %PS% "$ProgressPreference='SilentlyContinue'; Expand-Archive -LiteralPath '%ZIP%' -DestinationPath '%EX%' -Force"
)
set "SRC=%EX%"
if not exist "%SRC%\bin\basalt.exe" (
    set "SRC="
    for /d %%d in ("%EX%\*") do if exist "%%d\bin\basalt.exe" set "SRC=%%d"
)
if not defined SRC goto :bad_archive
set "NEWVER=%LTAG:v=%"
if not exist "!SRC!\docs\changelog\%NEWVER%.md" (
    echo  [X] The archive does not carry docs\changelog\%NEWVER%.md - not the release it claims.
    goto :bad_archive
)

echo.
if defined FRESH (
    echo  [6/6] installing %NEWVER% here
) else (
    echo  [6/6] installing %NEWVER% over %LOCALV%
)
for %%d in (bin serve tools data docs) do (
    if exist "!SRC!\%%d\" (
        robocopy "!SRC!\%%d" "%ROOT%%%d" /MIR /NFL /NDL /NJH /NJS /R:1 /W:1 >nul
        if errorlevel 8 goto :install_failed
    )
)
for %%f in (requirements.txt pyproject.toml uv.lock LICENSE THIRD_PARTY_LICENSES README.md) do (
    if exist "!SRC!\%%f" copy /y "!SRC!\%%f" "%ROOT%%%f" >nul
)
for %%f in (pyproject.toml uv.lock) do (
    if not exist "%ROOT%%%f" echo  [X] %ASSET% carries no %%f - basalt serve refuses a tree without it
)
> "%ROOT%.basalt_version" echo %NEWVER%
echo         files in place.

set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" call :make_venv
if exist "%PY%" (
    echo.
    rem uv.lock is what `basalt serve` compares the .venv against, so sync from it
    rem first; requirements.txt can lag a release behind and leave a stale package.
    where uv >nul 2>nul
    if errorlevel 1 goto :resync_pip
    echo  syncing .venv from uv.lock ^(uv sync --frozen^) ...
    set "VIRTUAL_ENV="
    pushd "%ROOT%"
    call uv sync --frozen
    popd
    if errorlevel 1 goto :resync_pip
    goto :resync_done
:resync_pip
    echo  syncing .venv from requirements.txt ...
    "%PY%" -m pip install --disable-pip-version-check --quiet -r "%ROOT%requirements.txt"
    if errorlevel 1 (
        echo  [X] pip reported a problem. The files are updated; fix the venv with:
        echo      .venv\Scripts\pip install -r requirements.txt
    )
:resync_done
    echo  [OK] .venv checked against uv.lock:
    "%PY%" "%ROOT%tools\env_check.py" "%ROOT%"
    if errorlevel 1 (
        echo  [X] The .venv still does not match uv.lock - the starters will refuse to start.
        echo      Install uv ^(https://docs.astral.sh/uv/getting-started/installation/^) and run:
        echo      cd /d "%ROOT%" ^&^& uv sync --frozen
    ) else (
        echo         .venv is up to date.
    )
) else (
    echo  [X] No .venv here and no Python 3.12+ found - install Python 3.12+
    echo      then run: py -3.12 -m venv .venv
    echo                .venv\Scripts\python -m pip install -r requirements.txt
)

if defined FRESH (
    >> "%WORK%\history.log" echo %DATE% %TIME%  fresh install %NEWVER%
) else (
    >> "%WORK%\history.log" echo %DATE% %TIME%  updated %LOCALV% -^> %NEWVER%  backup: %BK%
)
rd /s /q "%EX%" 2>nul
del /f /q "%ZIP%" 2>nul

echo.
echo  ============================================================
if defined FRESH (
    echo   Basalt %NEWVER% installed here - done.
    echo   bin\, serve\, tools\, data\, docs\ and .venv\ are in place.
) else (
    echo   Basalt %LOCALV%  to  %NEWVER%   -   done.
    echo   backup of the old files   %BK%
    echo   models\, .venv\, cli\ and the .bat files were left as they were.
)
echo  ============================================================
echo.
echo  Restart any Basalt server and re-run the CLI .bat before using it.
echo  Read the "Upgrading" part of the notes: a release can ask for a new
echo  pack conversion or rename a config key.
echo.
if not defined MODE pause
endlocal
exit /b 0

rem ---- outcomes -----------------------------------------------------------
:up_to_date
echo.
echo  [OK] This install is already the newest release (%LOCALV%). Nothing to do.
echo.
if "%LTAG%"=="" echo  (GitHub lists no release this file understands.)
if not defined MODE pause
endlocal
exit /b 0

:declined
echo.
if defined FRESH (
    echo  Not installed. Nothing was downloaded.
) else (
    echo  Not updated. This install stays at %LOCALV%.
)
echo.
pause
endlocal
exit /b 0

:no_version
echo.
echo  [X] Could not tell which version is installed here:
echo      no .basalt_version and no "docs\changelog\[x.y.z].md" to read it from.
echo      Write the version you have into "%ROOT%.basalt_version" (for example 0.5.6)
echo      and run this again. Detail: %WORK%\detect.log
echo.
pause
endlocal
exit /b 3

:no_fetch
echo.
echo  [X] GitHub could not be read. Check the network, or set GITHUB_TOKEN
echo      (unauthenticated calls are limited to 60 an hour).
echo      Detail: %WORK%\fetch.log
echo.
pause
endlocal
exit /b 4

:no_notes
echo  [X] The release notes could not be prepared. Detail: %WORK%\notes.log
echo.
pause
endlocal
exit /b 4

:no_asset
echo  [X] The release %LTAG% carries no windows-x64 archive.
echo      Take it from %LURL% by hand.
echo.
pause
endlocal
exit /b 5

:engine_running
echo.
echo  [X] basalt.exe is running. Stop the server first: its files cannot be
echo      replaced and models\ is mapped by it.
echo.
pause
endlocal
exit /b 6

:backup_failed
echo.
echo  [X] The backup to %BK% failed - nothing was changed.
echo.
pause
endlocal
exit /b 7

:download_failed
echo.
echo  [X] The download failed. Nothing was changed.
echo      URL: %AURL%
echo.
pause
endlocal
exit /b 8

:size_mismatch
echo  [X] The download does not match the release - deleted, nothing changed.
del /f /q "%ZIP%" 2>nul
echo.
pause
endlocal
exit /b 8

:bad_archive
echo.
echo  [X] The archive does not unpack to a Basalt tree - nothing was changed.
echo      Left for inspection: %EX%
echo.
pause
endlocal
exit /b 9

:install_failed
echo.
echo  [X] Copying the new files failed. Restore them from the backup:
echo      robocopy "%BK%\bin" "%ROOT%bin" /MIR  (same for serve tools data docs)
echo  The archive is still unpacked at %EX%
echo.
pause
endlocal
exit /b 10

rem ---- helpers ------------------------------------------------------------
:make_venv
rem Creates %ROOT%.venv with the first Python 3.12+ found on this machine.
set "PYC="
py -3.12 --version >nul 2>nul
if not errorlevel 1 set "PYC=py -3.12"
if defined PYC goto :make_venv_run
python -c "import sys; sys.exit(0 if sys.version_info>=(3,12) else 1)" >nul 2>nul
if not errorlevel 1 set "PYC=python"
:make_venv_run
if not defined PYC goto :eof
echo.
echo  creating .venv with %PYC% ...
%PYC% -m venv "%ROOT%.venv"
if errorlevel 1 echo  [X] python -m venv failed.
goto :eof

:getval
rem %1 = file in %WORK%, %2 = key ; sets RET to the value after the first "="
set "RET="
for /f "usebackq tokens=1,* delims==" %%a in ("%WORK%\%~1") do if /i "%%a"=="%~2" set "RET=%%b"
goto :eof
