@echo off
setlocal EnableExtensions EnableDelayedExpansion
title llama.cpp updater

rem ===========================================================================
rem  update.bat - puts a newer llama.cpp build into this folder.
rem     1  read the build installed here
rem     2  ask github.com/ggml-org/llama.cpp for its newest build
rem     3  tell you: nothing newer = stop, newer = ask
rem     4  download the release zip, curl shows its own progress bar
rem     5  unpack it to .temp\update\extract and check it holds llama-server.exe
rem     6  delete everything here except this updater, models\, the .md notes,
rem        .llama_build and cublas*/cudart* (those are NOT in the zip), then
rem        copy the new files in
rem     7  run the new llama-server.exe and report success
rem
rem  Usage:  update.bat            check, ask, install
rem          update.bat check      steps 1-3 only, change nothing
rem          update.bat yes        no question
rem          update.bat nightly    newest nightly build instead of the build the
rem                                newest numbered release (vX.Y.Z) points at
rem ===========================================================================
set "ROOT=%~dp0"
set "SELF=%ROOT:~0,-1%"
set "WORK=%ROOT%.temp\update"
set "PS=powershell -NoProfile -ExecutionPolicy Bypass -Command"
set "GH=https://api.github.com/repos/ggml-org/llama.cpp"
set "AUTO="
set "CHECKONLY="
set "FLAVOUR=release"
:args
if "%~1"=="" goto :args_done
if /i "%~1"=="check" set "CHECKONLY=1"
if /i "%~1"=="yes" set "AUTO=1"
if /i "%~1"=="nightly" set "FLAVOUR=nightly"
shift
goto :args
:args_done

if not exist "%ROOT%llama-server.exe" (
    echo  [X] No llama-server.exe in "%SELF%" - not a llama.cpp folder.
    pause
    exit /b 2
)
if not exist "%WORK%" mkdir "%WORK%"
del /f /q "%WORK%\list.txt" "%WORK%\rel.txt" "%WORK%\tgt.txt" 2>nul

set "CUDAV=cuda-12.4"
if exist "%ROOT%cublas64_13.dll" set "CUDAV=cuda-13.5"
if not exist "%ROOT%ggml-cuda.dll" set "CUDAV=cpu"

rem ---- 1  the build installed here -----------------------------------------
echo  [1/7] build installed here ...
%PS% "$o=(& '%ROOT%llama-server.exe' --version 2>&1 | Out-String); $b=''; $v=''; if($o -match 'build\s+(\d+)'){ $b=$Matches[1] }; if($o -match 'version:\s*(\S+)'){ $v=$Matches[1] }; if(-not $b -and (Test-Path '%ROOT%.llama_build')){ if((Get-Content '%ROOT%.llama_build' -TotalCount 1) -match '(\d+)'){ $b=$Matches[1] } }; Set-Content -LiteralPath '%WORK%\local.txt' -Value @(('LBUILD='+$b),('LVERSION='+$v)) -Encoding ASCII" >"%WORK%\detect.log" 2>&1
call :getval local.txt LBUILD
set "LBUILD=%RET%"
call :getval local.txt LVERSION
set "LVERSION=%RET%"
if not defined LBUILD (
    echo  [X] Could not read the build number from llama-server.exe --version
    echo      Detail: %WORK%\detect.log
    pause
    exit /b 3
)
echo         b%LBUILD%   (%LVERSION%)

rem ---- 2  what GitHub has ------------------------------------------------
echo  [2/7] checking github.com/ggml-org/llama.cpp ...
%PS% "$ProgressPreference='SilentlyContinue'; $h=@{'User-Agent'='llama-update'}; $r=Invoke-RestMethod -Uri '%GH%/releases?per_page=100' -Headers $h; foreach($x in $r){ if($x.tag_name -match '^b\d+$'){ $x.tag_name+' '+([datetime]$x.published_at).ToString('yyyy-MM-dd') } }" >"%WORK%\list.txt" 2>"%WORK%\list.err"
if not exist "%WORK%\list.txt" goto :no_fetch
set "MAXB=0"
set "MAXD="
for /f "usebackq tokens=1,2" %%a in ("%WORK%\list.txt") do (
    set "T=%%a"
    set "N=!T:b=!"
    if !N! GTR !MAXB! (
        set "MAXB=!N!"
        set "MAXD=%%b"
    )
)
if "%MAXB%"=="0" goto :no_fetch
%PS% "$ProgressPreference='SilentlyContinue'; $h=@{'User-Agent'='llama-update'}; $s=Invoke-RestMethod -Uri '%GH%/releases/latest' -Headers $h; 'SVER='+$s.tag_name+'  '+([datetime]$s.published_at).ToString('yyyy-MM-dd'); $a=$s.assets | Where-Object { $_.name -eq 'nightly-tag.txt' } | Select-Object -First 1; $b=''; if($a){ $t=(Invoke-WebRequest -Uri $a.browser_download_url -UseBasicParsing).Content; if($t -is [byte[]]){ $t=[System.Text.Encoding]::ASCII.GetString($t) }; $b=([regex]::Match([string]$t,'b(\d+)').Groups[1].Value) }; 'SVERBUILD='+$b" >"%WORK%\rel.txt" 2>"%WORK%\rel.err"
if not exist "%WORK%\rel.txt" goto :no_fetch
call :getval rel.txt SVER
set "SVER=%RET%"
call :getval rel.txt SVERBUILD
set "SVERBUILD=%RET%"

rem pick the target build
set "TB="
set "TRACK=release"
set "NOTE="
if /i "%FLAVOUR%"=="nightly" (
    set "TB=%MAXB%"
    set "TRACK=nightly"
    goto :have_target
)
if defined SVERBUILD (
    set "TB=%SVERBUILD%"
) else (
    set "TB=%MAXB%"
    set "TRACK=nightly"
    set "NOTE=the newest numbered release names no build - using the newest nightly"
)
:have_target
if %TB% LEQ %LBUILD% (
    set "NEED=0"
) else (
    set "NEED=1"
)
if "%NEED%"=="0" goto :ask_block
%PS% "$ProgressPreference='SilentlyContinue'; $h=@{'User-Agent'='llama-update'}; $r=Invoke-RestMethod -Uri '%GH%/releases/tags/b%TB%' -Headers $h; 'TTAG='+$r.tag_name; 'TDATE='+([datetime]$r.published_at).ToString('yyyy-MM-dd'); 'TURL='+$r.html_url; $a=$r.assets | Where-Object { $_.name -like 'llama-*-win-%CUDAV%-x64.zip' } | Select-Object -First 1; if($a){ 'ASSET='+$a.name; 'SIZE='+$a.size; 'DIGEST='+$a.digest; 'AURL='+$a.browser_download_url }" >"%WORK%\tgt.txt" 2>"%WORK%\tgt.err"
call :getval tgt.txt ASSET
set "ASSET=%RET%"
call :getval tgt.txt SIZE
set "SIZE=%RET%"
call :getval tgt.txt DIGEST
set "DIGEST=%RET%"
call :getval tgt.txt AURL
set "AURL=%RET%"
call :getval tgt.txt TDATE
set "TDATE=%RET%"
if not defined AURL (
    set "NEED=0"
    set "ASSET="
)

:ask_block
rem ---- 3  tell you -------------------------------------------------------
echo.
echo  ==================================================================
echo    installed         b%LBUILD%
if defined SVER echo    newest release    %SVER%
echo    newest nightly    b%MAXB%   %MAXD%
if defined NOTE echo    note              %NOTE%
if "%NEED%"=="1" (
    echo    would install     b%TB%   [%TRACK%]
    echo    %ASSET%
)
echo  ==================================================================
if "%NEED%"=="0" goto :up_to_date
echo.
echo    newer build found:  b%LBUILD%  --^>  b%TB%
echo.
if defined CHECKONLY (
    echo    [check] nothing changed. Run update.bat without "check" to install it.
    pause
    exit /b 0
)
if defined AUTO goto :confirmed
choice /c yn /n /m "    Install b%TB% here, replacing b%LBUILD%?  [Y]es / [N]o "
if errorlevel 2 goto :declined
:confirmed
%PS% "try{ $f=[System.IO.File]::Open('%ROOT%llama.dll','Open','ReadWrite','None'); $f.Close(); exit 0 }catch{ exit 1 }" >nul 2>&1
if errorlevel 1 goto :engine_running

rem ---- 4  download -------------------------------------------------------
echo.
echo  [4/7] downloading %ASSET%   (%SIZE% bytes)
set "ZIP=%WORK%\%ASSET%"
call :zip_ok
if not errorlevel 1 (
    echo         already downloaded and verified - reusing it.
    goto :have_zip
)
echo         curl  -C -  resumes a partial file, the bar below is live
curl.exe -L --fail -C - --retry 5 --retry-delay 3 -o "%ZIP%" "%AURL%"
if not exist "%ZIP%" goto :download_failed
echo.
call :zip_ok
if errorlevel 1 goto :bad_download
echo         size and sha256 fit the release.
:have_zip

rem ---- 5  unpack and check -----------------------------------------------
echo.
echo  [5/7] unpacking to .temp\update\extract and checking it
set "EX=%WORK%\extract"
if exist "%EX%" rmdir /s /q "%EX%"
mkdir "%EX%"
tar.exe -xf "%ZIP%" -C "%EX%"
if errorlevel 1 goto :bad_archive
set "SRC=%EX%"
if not exist "%SRC%\llama-server.exe" (
    set "SRC="
    for /d %%d in ("%EX%\*") do if exist "%%d\llama-server.exe" set "SRC=%%d"
)
if not defined SRC goto :bad_archive
echo         it carries llama-server.exe - safe to replace the old build

rem ---- 6  replace -------------------------------------------------------
echo.
echo  [6/7] deleting the old build here, then copying the new one in
for /d %%d in ("%SELF%\*") do (
    if /i not "%%~nxd"=="models" if /i not "%%~nxd"==".temp" rmdir /s /q "%%d"
)
for %%f in ("%SELF%\*") do (
    set "FN=%%~nxf"
    set "KEEP="
    if /i "!FN!"=="update.bat" set "KEEP=1"
    if /i "!FN!"==".llama_build" set "KEEP=1"
    if /i "!FN:~-3!"==".md" set "KEEP=1"
    if /i "!FN:~0,6!"=="cublas" set "KEEP=1"
    if /i "!FN:~0,6!"=="cudart" set "KEEP=1"
    if not defined KEEP del /f /q "%%f" >nul 2>nul
)
echo         kept: update.bat  models\  *.md  .llama_build  cublas*/cudart*
robocopy "!SRC!" "%SELF%" /E /LEV:1 /NFL /NDL /NJH /NJS /R:1 /W:1 >nul
if errorlevel 8 goto :install_failed
echo         new files copied in

rem ---- 7  verify --------------------------------------------------------
echo.
echo  [7/7] checking the new llama-server.exe
set "NEWOK="
%PS% "$o=(& '%ROOT%llama-server.exe' --version 2>&1 | Out-String); $b=''; if($o -match 'build\s+(\d+)'){ $b=$Matches[1] }; Set-Content -LiteralPath '%WORK%\new.txt' -Value ('NEWOK='+$b) -Encoding ASCII" >nul 2>&1
call :getval new.txt NEWOK
set "NEWOK=%RET%"
if not defined NEWOK goto :installed_unverified
if not "%NEWOK%"=="%TB%" goto :version_mismatch
> "%ROOT%.llama_build" echo b%NEWOK%
>> "%ROOT%.llama_build" echo %DATE% %TIME%  from llama.cpp %TTAG%  win-%CUDAV%
rd /s /q "%EX%" 2>nul
echo.
echo  ==================================================================
echo    SUCCESS   b%LBUILD%  --^>  b%NEWOK%   (%TDATE%, win-%CUDAV%)
echo  ==================================================================
echo.
echo    Start ZZZ_SERVER.bat and try it.
echo.
if not defined AUTO pause
endlocal
exit /b 0

rem ---- outcomes ---------------------------------------------------------
:up_to_date
echo.
if /i "%FLAVOUR%"=="nightly" (
    echo    [OK] b%LBUILD% is already the newest nightly ^(b%MAXB%^).
) else (
    if "%LBUILD%"=="%TB%" (
        echo    [OK] b%LBUILD% is already the newest release build.
    ) else (
        echo    [OK] b%LBUILD% is already newer than the newest release build.
    )
    if "%LBUILD%" LSS "%MAXB%" echo         %MAXB% ^(nightly^) is newer - "update.bat nightly"
)
echo.
if not defined AUTO pause
endlocal
exit /b 0

:declined
echo.
echo    Not updated, still b%LBUILD%.
pause
endlocal
exit /b 0

:no_fetch
echo  [X] GitHub could not be read - network problem, or the 60 calls/hour limit.
echo      Set GITHUB_TOKEN or retry in a bit. Detail: %WORK%\list.err
pause
endlocal
exit /b 4

:engine_running
echo  [X] llama-server is running - stop the server first, its DLLs are locked.
pause
endlocal
exit /b 5

:download_failed
echo  [X] Download failed, nothing was changed.
echo      A partial file stays at %ZIP% - run update.bat again to resume it.
pause
endlocal
exit /b 6

:bad_download
echo  [X] The zip does not match the release ^(size or sha256^) - nothing was changed.
del /f /q "%ZIP%" 2>nul
pause
endlocal
exit /b 6

:bad_archive
echo  [X] The zip has no llama-server.exe - nothing was changed, see %EX%
pause
endlocal
exit /b 7

:install_failed
echo  [X] Copying the files failed - they are still unpacked in %EX%
pause
endlocal
exit /b 8

:installed_unverified
echo  [!] Files are in place but llama-server.exe does not answer --version.
echo      Check by hand:  llama-server.exe --version
pause
endlocal
exit /b 9

:version_mismatch
echo  [!] Files are in place but llama-server.exe reports b%NEWOK%, not b%TB%.
echo      Check by hand:  llama-server.exe --version
pause
endlocal
exit /b 9

rem ---- helpers ----------------------------------------------------------
:zip_ok
if not exist "%ZIP%" exit /b 1
set "ZSZ="
for %%f in ("%ZIP%") do set "ZSZ=%%~zf"
if not "%ZSZ%"=="%SIZE%" exit /b 1
set "ZW=%DIGEST:sha256:=%"
if not defined ZW exit /b 0
set "ZH="
for /f "skip=1 delims=" %%h in ('certutil -hashfile "%ZIP%" SHA256') do if not defined ZH set "ZH=%%h"
set "ZH=%ZH: =%"
if /i not "%ZH%"=="%ZW%" exit /b 1
exit /b 0

:getval
set "RET="
for /f "usebackq tokens=1,* delims==" %%a in ("%WORK%\%~1") do if /i "%%a"=="%~2" set "RET=%%b"
goto :eof
