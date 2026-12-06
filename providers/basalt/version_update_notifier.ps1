# version_update_notifier.ps1
# Watches github.com/jesdga95/basalt once a minute, compares the newest published
# release tag with the version installed in -Root, and on a difference rewrites the
# alert row across the whole console width, flashing, until a key is pressed.
#
#   keys       c = check now   a = flash again   q / Esc / Ctrl+C = quit
#   exit code  0 = same version, 1 = different, 2 = could not tell (-Once / redirected)

[CmdletBinding()]
param(
    [string]$Root = $PSScriptRoot,
    [int]$Interval = 60,
    [int]$FlashMs = 450,
    [switch]$Once
)

$ErrorActionPreference = 'Stop'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch { }

if (-not $Root) { $Root = (Get-Location).Path }
try {
    $Root = (Resolve-Path -LiteralPath $Root).Path.TrimEnd('\') + '\'
} catch {
    Write-Host ('[X] -Root is not a folder: ' + $Root) -ForegroundColor Red
    exit 2
}

$Repo = 'jesdga95/basalt'
$LogDir = Join-Path $Root '.temp\update'
$LogFile = Join-Path $LogDir 'notifier.log'
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }

$script:RowTop    = 0
$script:RowTitle  = 1
$script:RowLine   = 2
$script:RowLocal  = 3
$script:RowRemote = 4
$script:RowState  = 5
$script:RowNext   = 6
$script:RowHint   = 8
$script:RowAlert  = 9

function Write-Log {
    param([string]$Text)
    try {
        $line = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss') + '  ' + $Text
        Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
    } catch { }
}

function Get-CW {
    $w = 0
    try { $w = [Console]::WindowWidth } catch { $w = 0 }
    if ($w -lt 20) { $w = 80 }
    return $w
}

function Write-Row {
    param([int]$Row, [string]$Text = '', [string]$Fg = 'Gray', [string]$Bg = 'Black')
    $w = (Get-CW) - 1
    if ($w -lt 10) { $w = 79 }
    if ($null -eq $Text) { $Text = '' }
    if ($Text.Length -gt $w) { $Text = $Text.Substring(0, $w) }
    elseif ($Text.Length -lt $w) { $Text = $Text + (' ' * ($w - $Text.Length)) }
    try { [Console]::SetCursorPosition(0, $Row) } catch { return }
    $of = 'Gray'; $ob = 'Black'
    try { $of = [Console]::ForegroundColor; $ob = [Console]::BackgroundColor } catch { }
    try {
        [Console]::ForegroundColor = $Fg
        [Console]::BackgroundColor = $Bg
        [Console]::Write($Text)
    } finally {
        try { [Console]::ForegroundColor = $of; [Console]::BackgroundColor = $ob } catch { }
    }
}

function Test-KeyReady {
    try { return [Console]::KeyAvailable } catch { return $false }
}

function Read-KeyChar {
    try { return [Console]::ReadKey($true).KeyChar } catch { return [char]0 }
}

function Get-LocalVersion {
    param([string]$Dir)
    $f = Join-Path $Dir '.basalt_version'
    if (Test-Path -LiteralPath $f) {
        $v = ((Get-Content -LiteralPath $f -TotalCount 1) -replace '\s', '')
        if ($v -match '^\d+\.\d+\.\d+$') { return $v }
    }
    $cl = Join-Path $Dir 'code\docs\changelog'
    if (-not (Test-Path -LiteralPath $cl)) { $cl = Join-Path $Dir 'docs\changelog' }
    if (Test-Path -LiteralPath $cl) {
        $c = @(Get-ChildItem -LiteralPath $cl -Filter '*.md' -ErrorAction SilentlyContinue |
               Where-Object { $_.BaseName -match '^\d+\.\d+\.\d+$' })
        if ($c.Count -gt 0) {
            return ($c | ForEach-Object { [version]$_.BaseName } | Sort-Object | Select-Object -Last 1).ToString()
        }
    }
    return $null
}

function Get-RemoteVersion {
    # 1) release-page redirect: no API quota, so one poll a minute costs nothing.
    try {
        $req = [Net.HttpWebRequest]::Create("https://github.com/$Repo/releases/latest")
        $req.AllowAutoRedirect = $false
        $req.Method = 'HEAD'
        $req.UserAgent = 'basalt-version-notifier'
        $req.Timeout = 20000
        $resp = $req.GetResponse()
        $loc = [string]$resp.Headers['Location']
        $resp.Close()
        if ($loc -match '/tag/v?(\d+\.\d+\.\d+)') { return $matches[1] }
    } catch { }

    # 2) REST fallback, used only when the redirect cannot be read.
    try {
        $h = @{ 'User-Agent' = 'basalt-version-notifier'; 'Accept' = 'application/vnd.github+json' }
        if ($env:GITHUB_TOKEN) { $h['Authorization'] = 'Bearer ' + $env:GITHUB_TOKEN }
        $r = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases?per_page=20" -Headers $h -TimeoutSec 20
        $st = @($r | Where-Object { -not $_.draft -and -not $_.prerelease -and $_.tag_name -match '^v?\d+\.\d+\.\d+$' })
        if ($st.Count -gt 0) {
            return ($st | ForEach-Object { [version]($_.tag_name.TrimStart('v')) } | Sort-Object | Select-Object -Last 1).ToString()
        }
    } catch { }
    return $null
}

function Compare-Version {
    param($Local, $Remote)
    if (-not $Local -or -not $Remote) { return 'unknown' }
    $l = [version]$Local
    $r = [version]$Remote
    if ($l -eq $r) { return 'same' }
    if ($l -lt $r) { return 'newer' }
    return 'older'
}

function Invoke-Check {
    $local = Get-LocalVersion -Dir $Root
    $remote = $null
    $err = $null
    try { $remote = Get-RemoteVersion } catch { $err = $_.Exception.Message }
    $verdict = Compare-Version $local $remote
    $ll = if ($local) { $local } else { '?' }
    $rr = if ($remote) { $remote } else { '?' }
    $ee = if ($err) { '  error=' + $err } else { '' }
    Write-Log ("checked  local={0}  remote={1}  verdict={2}{3}" -f $ll, $rr, $verdict, $ee)
    return [pscustomobject]@{
        Local   = $local
        Remote  = $remote
        Verdict = $verdict
        Checked = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        Error   = $err
    }
}

function Get-AlertText {
    param($State)
    switch ($State.Verdict) {
        'same'  { return " BASALT UP TO DATE - installed $($State.Local) is the newest release " }
        'newer' { return " BASALT UPDATE AVAILABLE - installed $($State.Local), newest release $($State.Remote) - run update.bat " }
        'older' { return " BASALT VERSION DIFFERS - installed $($State.Local) is ahead of the published $($State.Remote) " }
        default { return " BASALT VERSION UNKNOWN - local '$($State.Local)', remote '$($State.Remote)' " }
    }
}

function Show-State {
    param($State)
    $lt = if ($State.Local) { $State.Local } else { 'could not read .basalt_version / docs\changelog' }
    $rt = if ($State.Remote) { "$($State.Remote)   (github.com/$Repo latest release)" } else { "unreachable - $($State.Error)" }
    Write-Row -Row $script:RowLocal  -Text (" installed  : " + $lt) -Fg Gray
    Write-Row -Row $script:RowRemote -Text (" published  : " + $rt) -Fg Gray
    Write-Row -Row $script:RowNext   -Text (" checked    : $($State.Checked)   polling every $Interval s") -Fg DarkGray
    switch ($State.Verdict) {
        'same'  { Write-Row -Row $script:RowState -Text ' status     : UP TO DATE' -Fg Green
                  Write-Row -Row $script:RowHint -Text ' waiting - press c to check now, q to quit' -Fg DarkGray }
        'newer' { Write-Row -Row $script:RowState -Text " status     : OUTDATED - $($State.Remote) is out" -Fg Black -Bg Yellow }
        'older' { Write-Row -Row $script:RowState -Text " status     : DIFFERENT - local is ahead of published $($State.Remote)" -Fg Black -Bg Yellow }
        default { Write-Row -Row $script:RowState -Text ' status     : COULD NOT CHECK' -Fg White -Bg DarkRed }
    }
}

function Draw-Chrome {
    $w = (Get-CW) - 1
    $bar = '=' * $w
    Write-Row -Row $script:RowTop   -Text $bar -Fg DarkCyan
    Write-Row -Row $script:RowTitle -Text " Basalt version notifier   github.com/$Repo   [c]heck now  [a]lert again  [q]uit" -Fg Cyan
    Write-Row -Row $script:RowLine  -Text $bar -Fg DarkCyan
    Write-Row -Row $script:RowHint  -Text ' press any key to stop the flashing' -Fg DarkGray
}

function Invoke-Flash {
    param([string]$Message, [int]$Ms)
    Write-Row -Row $script:RowHint -Text ' flashing - press any key to stop the flashing' -Fg DarkGray
    $pairs = @(
        @{ F = 'White'; B = 'DarkRed' },
        @{ F = 'Black'; B = 'Yellow' }
    )
    $i = 0
    while ($true) {
        $p = $pairs[$i % 2]
        $i++
        Write-Row -Row $script:RowAlert -Text $Message -Fg $p.F -Bg $p.B
        $until = (Get-Date).AddMilliseconds($Ms)
        while ((Get-Date) -lt $until) {
            if (Test-KeyReady) { return (Read-KeyChar) }
            Start-Sleep -Milliseconds 25
        }
    }
    return [char]0
}

function Test-QuitKey {
    param($c)
    return ($c -eq 'q' -or $c -eq 'Q' -or $c -eq [char]27 -or $c -eq [char]3)
}

function Show-AlertSolid {
    param($State)
    Write-Row -Row $script:RowAlert -Text ((Get-AlertText -State $State) + ' [press a to flash again]') -Fg White -Bg DarkRed
    Write-Row -Row $script:RowHint  -Text ' flashing stopped - press a to flash again, c to check now, q to quit' -Fg DarkGray
}

function Wait-Next {
    param([int]$Seconds, $State)
    $end = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $end) {
        $left = [int][Math]::Ceiling(($end - (Get-Date)).TotalSeconds)
        if ($left -lt 0) { $left = 0 }
        Write-Row -Row $script:RowNext -Text (" checked    : $($State.Checked)   next check in {0,3}s" -f $left) -Fg DarkGray
        if (Test-KeyReady) {
            $c = Read-KeyChar
            if (Test-QuitKey $c) { return 'quit' }
            if ($c -eq 'c' -or $c -eq 'C') { return 'check' }
            if ($c -eq 'a' -or $c -eq 'A') { return 'flash' }
        }
        Start-Sleep -Milliseconds 200
    }
    return 'timeout'
}

function Show-Once {
    $st = Invoke-Check
    $lt = if ($st.Local) { $st.Local } else { '?' }
    $rt = if ($st.Remote) { $st.Remote } else { '? (' + $st.Error + ')' }
    Write-Host ("installed  : " + $lt)
    Write-Host ("published  : " + $rt)
    Write-Host ("verdict    : " + $st.Verdict)
    Write-Host ("status     : " + (Get-AlertText -State $st).Trim())
    if ($st.Verdict -eq 'same') { return 0 }
    if ($st.Verdict -eq 'unknown') { return 2 }
    return 1
}

$installExe = Join-Path $Root 'code\bin\basalt.exe'
if (-not (Test-Path -LiteralPath $installExe)) { $installExe = Join-Path $Root 'bin\basalt.exe' }
if (-not (Test-Path -LiteralPath $installExe)) {
    Write-Log ('not a basalt install - missing ' + $installExe)
    Write-Output ('[X] Not a Basalt install: ' + $installExe + ' is missing.')
    exit 2
}

$interactive = $true
try { if ([Console]::IsInputRedirected) { $interactive = $false } } catch { $interactive = $false }
if ($Once) { $interactive = $false }

if (-not $interactive) {
    $rc = Show-Once
    Write-Log ('once-run finished  exit=' + $rc)
    exit $rc
}

try {
    try { [Console]::CursorVisible = $false } catch { }
    try { [Console]::TreatControlCAsInput = $true } catch { }
    try { [Console]::Clear() } catch { }
    Draw-Chrome
    Write-Log ('notifier started  root=' + $Root + '  interval=' + $Interval + 's')

    $state = $null
    $script:Ack = ''
    while ($true) {
        $state = Invoke-Check
        Show-State -State $state
        Write-Row -Row $script:RowAlert -Text '' -Fg Gray
        $key = "$($state.Verdict)|$($state.Remote)"

        if ($state.Verdict -ne 'same') {
            if ($script:Ack -ne $key) {
                $k = Invoke-Flash -Message (Get-AlertText -State $state) -Ms $FlashMs
                if (Test-QuitKey $k) { break }
                $script:Ack = $key
                Write-Log ('alert acknowledged  ' + $key)
            }
            Show-AlertSolid -State $state
        }

        $next = Wait-Next -Seconds $Interval -State $state
        if ($next -eq 'quit') { break }
        if ($next -eq 'flash' -and $state.Verdict -ne 'same') {
            $k = Invoke-Flash -Message (Get-AlertText -State $state) -Ms $FlashMs
            if (Test-QuitKey $k) { break }
            Show-AlertSolid -State $state
        }
    }

    Write-Log 'notifier stopped'
    try { Write-Row -Row $script:RowAlert -Text '' -Fg Gray } catch { }
    try { [Console]::SetCursorPosition(0, $script:RowHint) } catch { }
    Write-Host ''
    exit 0
} finally {
    try { [Console]::ResetColor() } catch { }
    try { [Console]::CursorVisible = $true } catch { }
    try { [Console]::TreatControlCAsInput = $false } catch { }
}
