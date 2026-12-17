# _strata_common.ps1 - shared state for the Strata provider that lives in this folder.
#
# Dot-sourced by update.ps1 and version_update_notifier.ps1. It only reads: paths,
# the installed control/engine versions, the signed feed and the log line. Nothing
# here changes a file.
#
# Layout this file assumes (all relative to the folder holding it):
#   control\      the Strata terminal distribution - strata.py, its own python\, serve\
#   components\   Strata's own component store: engine\<version>-<platform>-<backend>-<variant>\
#   models\       where the GGUF / .strata files go
#   data\         Strata's run configs, presets and tuning evidence

$script:Root        = $PSScriptRoot
$script:Control     = Join-Path $Root 'control'
$script:Components  = Join-Path $Root 'components'
$script:ModelsDir   = Join-Path $Root 'models'
$script:DataDir     = Join-Path $Root 'data'
$script:PythonExe   = Join-Path $Control 'python\python.exe'
$script:StrataPy    = Join-Path $Control 'strata.py'
$script:CtlVersion  = Join-Path $Control 'VERSION'
$script:StateJson   = Join-Path $Components '.updates\state.json'
$script:VersionFile = Join-Path $Root '.strata_version'
$script:TempDir     = Join-Path $Root '.temp'
$script:DownDir     = Join-Path $TempDir 'download'
$script:LogFile     = Join-Path $TempDir 'strata.log'
$script:BackupDir   = Join-Path $Root '_backup'
$script:FeedUrl     = 'https://github.com/Niko1221/Strata/releases/latest/download/strata-feed.json'

function Write-StrataLog {
    param([string]$Level, [string]$Text)
    if (-not (Test-Path $TempDir)) { [void](New-Item -ItemType Directory -Force -Path $TempDir) }
    $stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    Add-Content -LiteralPath $LogFile -Value ("{0}  {1,-5}  {2}" -f $stamp, $Level, $Text) -Encoding UTF8
}

function Test-StrataProvider {
    # A Strata provider folder needs the control code and its own interpreter.
    # components\ is not required: the CLI creates it, and update.ps1 installs the engine into it.
    $missing = @()
    if (-not (Test-Path $StrataPy))   { $missing += 'control\strata.py' }
    if (-not (Test-Path $PythonExe))  { $missing += 'control\python\python.exe' }
    if ($missing.Count -gt 0) {
        Write-Host ("  [X] Not a Strata provider folder: " + ($missing -join ', ') + ' is missing')
        Write-Host ("      Looked in: {0}" -f $Root)
        Write-Host  '      Reinstall the provider, or pass -Root at another copy.'
        return $false
    }
    return $true
}

function Initialize-StrataEnv {
    # strconv: the bundled runtime must not pick up the user's site-packages, and the
    # component store + data folder must stay inside this provider folder, never in
    # %LOCALAPPDATA%\Strata (that is the desktop app's).
    $env:PYTHONUTF8      = '1'
    $env:PYTHONNOUSERSITE = '1'
    $env:PYTHONHOME      = ''
    $env:PYTHONPATH      = ''
    $env:STRATA_COMPONENTS_DIR = $Components
    $env:STRATA_DATA_DIR       = $DataDir
    $env:STRATA_INSTALL_DIR    = $Control
}

function Get-InstalledControl {
    if (Test-Path $CtlVersion) { return (Get-Content -LiteralPath $CtlVersion -Raw).Trim() }
    return $null
}

function Get-ActiveEngineFolder {
    if (-not (Test-Path $StateJson)) { return $null }
    try {
        $state = Get-Content -LiteralPath $StateJson -Raw | ConvertFrom-Json
        if ($state.engine -and $state.engine.active) { return [string]$state.engine.active }
    } catch {
        Write-StrataLog 'WARN' ("state.json unreadable: " + $_.Exception.Message)
    }
    return $null
}

function Get-EngineVersion {
    param([string]$Folder)
    if (-not $Folder) { return $null }
    # 0.1.73-windows-x86_64-cuda-cuda13 -> 0.1.73
    if ($Folder -match '^(\d+\.\d+\.\d+)') { return $Matches[1] }
    return $Folder
}

function Save-InstalledVersions {
    $ctl = Get-InstalledControl
    $eng = Get-ActiveEngineFolder
    $lines = @(
        '# written by update.ps1 - what is installed in this provider folder right now',
        ('control=' + $ctl),
        ('engine=' + $eng)
    )
    Set-Content -LiteralPath $VersionFile -Value $lines -Encoding ASCII
    return [pscustomobject]@{ Control = $ctl; Engine = $eng }
}

function Get-SavedVersions {
    $out = [pscustomobject]@{ Control = $null; Engine = $null }
    if (-not (Test-Path $VersionFile)) { return $out }
    foreach ($line in Get-Content -LiteralPath $VersionFile) {
        if ($line -match '^control=(.*)$') { $out.Control = $Matches[1].Trim() }
        if ($line -match '^engine=(.*)$')  { $out.Engine  = $Matches[1].Trim() }
    }
    return $out
}

function Invoke-Strata {
    # Runs the CLI with the bundled interpreter and returns its exit code plus both streams.
    param([string[]]$StrataArgs)
    Initialize-StrataEnv
    $outFile = Join-Path $TempDir ('out_{0}.txt' -f ([guid]::NewGuid().ToString('N').Substring(0, 8)))
    $errFile = Join-Path $TempDir ('err_{0}.txt' -f ([guid]::NewGuid().ToString('N').Substring(0, 8)))
    if (-not (Test-Path $TempDir)) { [void](New-Item -ItemType Directory -Force -Path $TempDir) }
    $p = Start-Process -FilePath $PythonExe -ArgumentList (@($StrataPy) + $StrataArgs) `
                       -NoNewWindow -Wait -PassThru -RedirectStandardOutput $outFile -RedirectStandardError $errFile
    $out = if (Test-Path $outFile) { Get-Content -LiteralPath $outFile -Raw } else { '' }
    $err = if (Test-Path $errFile) { Get-Content -LiteralPath $errFile -Raw } else { '' }
    Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    return [pscustomobject]@{ Code = $p.ExitCode; Out = [string]$out; Err = [string]$err }
}

function Get-StrataCheck {
    # The CLI's own signed-feed comparison: what is installed vs what is published,
    # already filtered down to this PC's platform and GPU.
    $r = Invoke-Strata @('update', '--check', '--output', 'json')
    if ($r.Code -ne 0) {
        return [pscustomobject]@{ Ok = $false; Code = $r.Code; Err = $r.Err; Data = $null }
    }
    try {
        $data = $r.Out | ConvertFrom-Json
    } catch {
        return [pscustomobject]@{ Ok = $false; Code = -1; Err = ('unparsable JSON: ' + $_.Exception.Message); Data = $null }
    }
    return [pscustomobject]@{ Ok = $true; Code = 0; Err = ''; Data = $data }
}

function Get-StrataFeed {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    return Invoke-RestMethod -Uri $FeedUrl -UseBasicParsing -TimeoutSec 60
}

function Select-ControlPackage {
    param($Feed)
    if (-not $Feed.control -or -not $Feed.control.packages) { return $null }
    foreach ($pkg in $Feed.control.packages) {
        if ($pkg.platform -eq 'windows-x86_64') { return $pkg }
    }
    return $null
}

function Test-FileHash {
    param([string]$Path, [string]$Want)
    if (-not (Test-Path $Path)) { return $false }
    $got = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    return ($got -eq $Want.ToLowerInvariant())
}

function Compare-StrataVersion {
    # 1 when A is newer than B, -1 when older, 0 when equal.
    param([string]$A, [string]$B)
    if (-not $A) { return -1 }
    if (-not $B) { return 1 }
    $pa = $A.Split('.'); $pb = $B.Split('.')
    $n = [Math]::Max($pa.Count, $pb.Count)
    for ($i = 0; $i -lt $n; $i++) {
        $x = 0; $y = 0
        if ($i -lt $pa.Count) { [void][int]::TryParse($pa[$i], [ref]$x) }
        if ($i -lt $pb.Count) { [void][int]::TryParse($pb[$i], [ref]$y) }
        if ($x -gt $y) { return 1 }
        if ($x -lt $y) { return -1 }
    }
    return 0
}

function Test-StrataRunning {
    $live = @()
    foreach ($name in @('strata', 'strata-desktop', 'strata-vision')) {
        $procs = Get-Process -Name $name -ErrorAction SilentlyContinue
        if ($procs) { $live += $name }
    }
    return $live
}
