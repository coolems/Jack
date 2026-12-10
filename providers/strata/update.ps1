# update.ps1 - keeps the Strata provider in THIS folder current.
#
# Two components, two mechanisms, because Strata itself treats them differently:
#   engine    -> handed to `strata update` (signed feed, per-file signature check,
#                test start before switching, previous engine kept for rollback).
#   control   -> the terminal distribution: downloaded from the same signed feed,
#                sha256-checked here, unpacked beside the old one and swapped.
#                It is not handed to `strata update` because that path installs
#                Control into the per-user app, not into this provider folder.
#
# Usage:  update.ps1 [-Mode check|yes|control|engine|all] [-Root <folder>]
# Exit:   0 current / 1 updated / 2 not a Strata provider / 3 download or hash failed
#         4 nothing done / 5 strata is running / 6 control install failed / 7 engine install failed

param(
    [string]$Mode = 'check',
    [string]$Root = ''
)

$ErrorActionPreference = 'Stop'
$here = if ($Root) { (Resolve-Path $Root).Path } else { $PSScriptRoot }
. (Join-Path $here '_strata_common.ps1')

$Mode = $Mode.ToLowerInvariant()
if ($Mode -eq 'check' -or $Mode -eq 'yes' -or $Mode -eq 'all') { $what = 'all' }
elseif ($Mode -eq 'control') { $what = 'control' }
elseif ($Mode -eq 'engine')  { $what = 'engine' }
else {
    Write-Host ("  [X] Unknown mode '{0}'" -f $Mode)
    Write-Host  '      check | yes | control | engine'
    exit 4
}

if (-not (Test-StrataProvider)) { exit 2 }
[void](New-Item -ItemType Directory -Force -Path $TempDir)

Write-Host ''
Write-Host ' ============================================================'
Write-Host '  Strata provider - update'
Write-Host ('  folder     : {0}' -f $Root)
Write-Host ('  control    : {0}' -f $Control)
Write-Host ('  components : {0}' -f $Components)
Write-Host ' ============================================================'

$running = Test-StrataRunning
if ($running.Count -gt 0 -and $Mode -ne 'check') {
    Write-Host ('  [X] {0} is running. Stop it first: its files are open.' -f ($running -join ', '))
    Write-StrataLog 'FAIL' ('running: ' + ($running -join ','))
    exit 5
}

# ---- what does the signed feed say? -----------------------------------------
Write-Host ' [1/4] reading the signed feed'
$chk = Get-StrataCheck
if (-not $chk.Ok) {
    Write-Host ('  [X] {0} update --check failed (code {1})' -f $StrataPy, $chk.Code)
    if ($chk.Err) { Write-Host ('      ' + $chk.Err.Trim()) }
    Write-StrataLog 'FAIL' ('update --check code ' + $chk.Code)
    exit 3
}
$feed = $chk.Data
$ctlInst = [string]$feed.control.installed
$ctlOff  = [string]$feed.control.offered
$engInst = [string]$feed.engine.installed.version
$engOff  = [string]$feed.engine.offered.version
$engStat = [string]$feed.engine.status
$ctlStat = [string]$feed.control.status
$seq     = $feed.feed.sequence

Write-Host ('       feed sequence {0}   channel {1}   hardware {2}/{3}' -f $seq, $feed.feed.channel, $feed.hardware.platform, $feed.hardware.backend)

Write-Host ' [2/4] installed vs published'
Write-Host ' ============================================================'
Write-Host '  component    installed        published        status'
Write-Host ('  control      {0,-16} {1,-16} {2}' -f $ctlInst, $ctlOff, $ctlStat)
Write-Host ('  engine       {0,-16} {1,-16} {2}' -f $engInst, $engOff, $engStat)
Write-Host ' ============================================================'

$saved = Save-InstalledVersions
Write-StrataLog 'INFO' ('check: control {0}->{1} engine {2}->{3} seq {4}' -f $ctlInst, $ctlOff, $engInst, $engOff, $seq)

$ctlWanted = ($ctlStat -ne 'current') -and ($what -ne 'engine')
$engWanted = ($engStat -ne 'current') -and ($what -ne 'control')

if (-not $ctlWanted -and -not $engWanted) {
    Write-Host '  nothing to do - this folder already matches the feed.'
    exit 0
}
if ($Mode -eq 'check') {
    if ($ctlWanted) { Write-Host ('  would update control {0} -> {1}   {2} MB' -f $ctlInst, $ctlOff, [math]::Round($feed.control.download_bytes / 1MB, 1)) }
    if ($engWanted) { Write-Host ('  would update engine  {0} -> {1}   {2} MB' -f $engInst, $engOff, [math]::Round($feed.engine.download_bytes / 1MB, 1)) }
    Write-Host '  check only - nothing was changed.'
    exit 1
}

$updated = $false

# ---- control: download, verify, swap ----------------------------------------
if ($ctlWanted) {
    Write-Host (' [3/4] control {0} -> {1}' -f $ctlInst, $ctlOff)
    $pkg = Select-ControlPackage -Feed (Get-StrataFeed)
    if (-not $pkg) {
        Write-Host '  [X] the feed has no windows-x86_64 control package'
        Write-StrataLog 'FAIL' 'no windows control package in feed'
        exit 3
    }
    $url  = [string]$pkg.url
    if ($url -notmatch '^https?://') { $url = 'https://github.com/Niko1221/Strata/releases/latest/download/' + $url }
    $zip  = Join-Path $DownDir ([string]$pkg.url.Split('/')[-1])
    $newD = Join-Path $TempDir 'control.new'
    [void](New-Item -ItemType Directory -Force -Path $DownDir)

    if (-not (Test-Path $zip) -or (Get-Item $zip).Length -ne [int64]$pkg.size -or -not (Test-FileHash -Path $zip -Want $pkg.sha256)) {
        Write-Host ('       downloading {0} MB' -f [math]::Round($pkg.size / 1MB, 1))
        try {
            Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -TimeoutSec 3600
        } catch {
            Write-Host ('  [X] download failed: ' + $_.Exception.Message)
            Write-StrataLog 'FAIL' ('download ' + $url + ' : ' + $_.Exception.Message)
            exit 3
        }
    }
    $got = (Get-Item $zip).Length
    if ($got -ne [int64]$pkg.size) {
        Write-Host ('  [X] {0} is {1} bytes, the feed says {2}' -f $zip, $got, $pkg.size)
        Write-StrataLog 'FAIL' ('size ' + $got + ' != ' + $pkg.size)
        exit 3
    }
    if (-not (Test-FileHash -Path $zip -Want $pkg.sha256)) {
        Write-Host '  [X] sha256 does not match the feed - refusing to install'
        Write-StrataLog 'FAIL' 'control sha256 mismatch'
        exit 3
    }
    Write-Host '       size and sha256 match the feed'

    if (Test-Path $newD) { Remove-Item -LiteralPath $newD -Recurse -Force }
    Write-Host '       unpacking beside the old control'
    try {
        Expand-Archive -LiteralPath $zip -DestinationPath $newD -Force
    } catch {
        Write-Host ('  [X] unpack failed: ' + $_.Exception.Message)
        Write-StrataLog 'FAIL' ('expand ' + $_.Exception.Message)
        exit 6
    }
    if (-not (Test-Path (Join-Path $newD 'strata.py'))) {
        Write-Host '  [X] the archive does not contain strata.py'
        Write-StrataLog 'FAIL' 'archive without strata.py'
        exit 6
    }

    $stamp  = (Get-Date).ToString('yyyyMMdd_HHmmss')
    $bkDir  = Join-Path $BackupDir $stamp
    [void](New-Item -ItemType Directory -Force -Path $bkDir)
    $oldCtl = Join-Path $bkDir 'control'
    Write-Host ('       backup -> {0}' -f $oldCtl)
    Move-Item -LiteralPath $Control -Destination $oldCtl
    try {
        Move-Item -LiteralPath $newD -Destination $Control
        # a stale half-unpacked tree in .temp must not survive the swap
        Remove-Item -LiteralPath $newD -Recurse -Force -ErrorAction SilentlyContinue
    } catch {
        Write-Host ('  [X] swap failed: ' + $_.Exception.Message + ' - restoring the backup')
        if (-not (Test-Path $Control)) { Move-Item -LiteralPath $oldCtl -Destination $Control }
        Write-StrataLog 'FAIL' ('swap ' + $_.Exception.Message)
        exit 6
    }
    $ctlNow = Get-InstalledControl
    Write-Host ('       control is now {0}' -f $ctlNow)
    Write-StrataLog 'INFO' ('control {0} -> {1}' -f $ctlInst, $ctlNow)
    $updated = $true
} else {
    Write-Host ' [3/4] control - already current, skipped'
}

# ---- engine: Strata's own signed install ------------------------------------
if ($engWanted) {
    Write-Host (' [4/4] engine {0} -> {1}' -f $engInst, $engOff)
    $r = Invoke-Strata @('update', '--no-control', '--yes', '--components-dir', $Components, '--wait', '60')
    if ($r.Out) { $r.Out.TrimEnd() -split "`n" | ForEach-Object { Write-Host ('       ' + $_.TrimEnd()) } }
    if ($r.Code -ne 0) {
        if ($r.Err) { Write-Host ('  [X] ' + $r.Err.Trim()) }
        Write-StrataLog 'FAIL' ('engine update code ' + $r.Code)
        exit 7
    }
    $engNow = Get-ActiveEngineFolder
    Write-Host ('       engine is now {0}' -f $engNow)
    Write-StrataLog 'INFO' ('engine -> ' + $engNow)
    $updated = $true
} else {
    Write-Host ' [4/4] engine - already current, skipped'
}

[void](Save-InstalledVersions)
$after = Get-StrataCheck
if ($after.Ok) {
    Write-Host ''
    Write-Host ' after:'
    Write-Host ('  control   {0}   {1}' -f $after.Data.control.installed, $after.Data.control.status)
    Write-Host ('  engine    {0}   {1}' -f $after.Data.engine.installed.version, $after.Data.engine.status)
}
Write-Host ''
if ($updated) { Write-Host ' done - updated.'; exit 1 }
Write-Host ' done - nothing changed.'
exit 0
