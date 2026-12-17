# version_update_notifier.ps1 - the version verifier for the Strata provider in this folder.
#
# It does not track a release page itself: it asks the provider's own CLI
# (`strata update --check --output json`), which reads Strata's signed feed and
# compares it with what is actually installed in control\ and components\. So the
# verdict here is the same one the engine would act on.
#
# Usage:
#   version_update_notifier.ps1            watch, default 60 s between checks
#   version_update_notifier.ps1 -Once      one check, one verdict, exit
#   version_update_notifier.ps1 -Interval 30
#   keys while watching:  c control update   a update everything   r re-check   q quit
#
# Exit: 0 current / 1 newer published / 2 not a Strata provider / 3 feed unreachable

param(
    [switch]$Once,
    [int]$Interval = 60,
    [string]$Root = ''
)

$ErrorActionPreference = 'Stop'
$here = if ($Root) { (Resolve-Path $Root).Path } else { $PSScriptRoot }
. (Join-Path $here '_strata_common.ps1')

if (-not (Test-StrataProvider)) { exit 2 }
if ($Interval -lt 10) { $Interval = 10 }
[void](New-Item -ItemType Directory -Force -Path $TempDir)

$script:last = $null

function Write-Line {
    param([string]$Text, [string]$Colour = 'Gray')
    Write-Host $Text -ForegroundColor $Colour
}

function Get-Verdict {
    # One check. Returns @{ Code; Control; Engine; CtlStatus; EngStatus; Seq }.
    $chk = Get-StrataCheck
    if (-not $chk.Ok) {
        Write-StrataLog 'WARN' ('notifier: check failed code ' + $chk.Code)
        return [pscustomobject]@{ Code = 3; Err = $chk.Err; Control = $null; Engine = $null }
    }
    $d = $chk.Data
    $newer = ($d.control.status -ne 'current') -or ($d.engine.status -ne 'current')
    return [pscustomobject]@{
        Code      = $(if ($newer) { 1 } else { 0 })
        Control   = [string]$d.control.installed
        ControlTo = [string]$d.control.offered
        CtlStatus = [string]$d.control.status
        Engine    = [string]$d.engine.installed.version
        EngineTo  = [string]$d.engine.offered.version
        EngStatus = [string]$d.engine.status
        Seq       = $d.feed.sequence
        Channel   = $d.feed.channel
        Err       = ''
    }
}

function Show-Verdict {
    param($V)
    $stamp = (Get-Date).ToString('HH:mm:ss')
    if ($V.Code -eq 3) {
        Write-Line ('{0}  feed unreachable  {1}' -f $stamp, $V.Err.Trim()) 'Red'
        return
    }
    if ($V.Code -eq 0) {
        Write-Line ('{0}  current      control {1}   engine {2}   feed {3}/{4}' -f $stamp, $V.Control, $V.Engine, $V.Seq, $V.Channel) 'Green'
        return
    }
    Write-Line ('{0}  NEWER        control {1} -> {2}   engine {3} -> {4}   feed {5}' -f $stamp, $V.Control, $V.ControlTo, $V.Engine, $V.EngineTo, $V.Seq) 'Yellow'
}

function Invoke-Update {
    param([string]$Mode)
    Write-Line ('  running update.ps1 -Mode {0} ...' -f $Mode) 'Cyan'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root 'update.ps1') -Mode $Mode
    $rc = $LASTEXITCODE
    $colour = 'Green'
    if ($rc -ne 0 -and $rc -ne 1) { $colour = 'Red' }
    Write-Line ('  update.ps1 -> {0}' -f $rc) $colour
}

if (-not $Root) { $Root = $here }

if ($Once) {
    $v = Get-Verdict
    Show-Verdict $v
    exit $v.Code
}

Write-Line ''
Write-Line '  Strata provider - version verifier' 'White'
Write-Line ('  folder    {0}' -f $Root)
Write-Line ('  every     {0} s   (c = control, a = everything, r = re-check, q = quit)' -f $Interval)
Write-Line ''

$v = Get-Verdict
Show-Verdict $v
$next = (Get-Date).AddSeconds($Interval)

while ($true) {
    if ([Console]::KeyAvailable) {
        $key = [Console]::ReadKey($true).KeyChar
        if ($key -eq 'q') { break }
        if ($key -eq 'r') { $v = Get-Verdict; Show-Verdict $v; $next = (Get-Date).AddSeconds($Interval); continue }
        if ($key -eq 'c') { Invoke-Update 'control'; continue }
        if ($key -eq 'a') { Invoke-Update 'yes'; continue }
    }
    if ((Get-Date) -ge $next) {
        $v = Get-Verdict
        Show-Verdict $v
        $next = (Get-Date).AddSeconds($Interval)
    }
    Start-Sleep -Milliseconds 250
}

Write-Line '  stopped.'
exit 0
