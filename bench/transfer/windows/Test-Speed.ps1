# SPDX-License-Identifier: GPL-2.0-or-later
<#
.SYNOPSIS
  Measure copy speed to and from the NAS, starting slowly.
.DESCRIPTION
  Every test starts at a low speed cap and goes up step by step. Between steps the network adapter is
  checked, and the test stops if it reports errors, loses the link, or Windows logs a problem. The step is
  written to the log file on disk before it starts, so after a crash the log shows how far it got.

  Tcp:  raw network, no disk and no SMB. Start "layers.sh tcp" on the NAS first.
  Copy: files on a share. The last step uses the same Windows copy function as Explorer.
.EXAMPLE
  .\Test-Speed.ps1 -Mode Tcp -Server 192.168.1.20
  .\Test-Speed.ps1 -Mode Copy -Share \\192.168.1.20\data -MaxMBps 60
#>
param(
    [Parameter(Mandatory)][ValidateSet('Tcp', 'Copy')][string]$Mode,
    [string]$Server, [int]$Port = 5201, [string]$Share,
    [double[]]$StepsMBps = @(5, 10, 20, 40, 60, 80, 100, 0),   # 0 = no cap
    [double]$MaxMBps = 0,                                      # stop before steps above this, 0 = all
    [int]$SecondsPerStep = 10, [ValidateSet('Both', 'ToNas', 'FromNas')][string]$Direction = 'Both',
    [string]$Log = (Join-Path $env:TEMP 'feathernas-speed.log'), [switch]$Force)
. (Join-Path $PSScriptRoot 'Common.ps1')

if ($Mode -eq 'Copy') {
    if ($Share -notmatch '^\\\\([^\\]+)\\[^\\]+') { throw 'Use -Share \\server\share' }
    $Server = $Matches[1]
}
if (-not $Server) { throw 'Use -Server' }
$ip = Get-ServerAddress $Server
$nic = Get-PathAdapter $ip
Test-AdapterSafe $nic -Force:$Force
if ($Mode -eq 'Copy') {
    [void](Get-ChildItem -LiteralPath $Share | Select-Object -First 1)
    Get-SmbConnection -ServerName $Server -ErrorAction SilentlyContinue | Select-Object -First 1 | ForEach-Object {
        $signed = if ($_.PSObject.Properties['Signed']) { $_.Signed } else { 'unknown' }
        Write-Host "SMB $($_.Dialect), signed: $signed, encrypted: $($_.Encrypted). Signing or encryption makes the NAS much slower."
    }
}
if ($MaxMBps -gt 0) { $StepsMBps = @($StepsMBps | Where-Object { $_ -gt 0 -and $_ -le $MaxMBps }) }
$dirs = switch ($Direction) { 'Both' { 'FromNas', 'ToNas' } default { , $Direction } }
$start = Get-Date
$errors0 = Get-AdapterErrors $nic
$results = @()
$dir = if ($Mode -eq 'Copy') { Join-Path $Share ('speedtest-' + [guid]::NewGuid().ToString('N').Substring(0, 8)) }

function Test-Healthy {
    if ($nic) {
        $now = Get-NetAdapter -InterfaceIndex $nic.ifIndex
        if ($now.Status -ne 'Up') { return "adapter is $($now.Status)" }
        if ($now.LinkSpeed -ne $nic.LinkSpeed) { return "link speed changed to $($now.LinkSpeed)" }
        $e = (Get-AdapterErrors $nic) - $errors0
        if ($e -gt 0) { return "$e packet errors" }
    }
    $ev = Get-WinEvent -FilterHashtable @{ LogName = 'System'; Level = 1, 2; StartTime = $start } -ErrorAction SilentlyContinue |
        Where-Object { $_.ProviderName -match 'rt|ndis|tcpip|usb|smb|whea|netadapter' } | Select-Object -First 1
    if ($ev) { return "Windows logged an error from $($ev.ProviderName): $($ev.Message -replace '\s+', ' ')" }
}

try {
    if ($dir) { [void](New-Item -ItemType Directory -Path $dir) }
    :all foreach ($cap in $StepsMBps) {
        # The size follows the cap, a step without cap assumes 110 MB/s
        $bytes = [long]([math]::Max(16, $(if ($cap -gt 0) { $cap } else { 110 }) * $SecondsPerStep)) * 1MB
        $name = if ($cap -gt 0) { "$cap MB/s" } else { 'no cap' }
        foreach ($d in $(if ($Mode -eq 'Copy') { 'ToNas', 'FromNas' | Where-Object { $_ -in $dirs -or $_ -eq 'ToNas' } } else { $dirs })) {
            Write-StepLog $Log "start  $Mode $d, $name, $([int]($bytes / 1MB)) MiB"
            $note = ''
            if ($Mode -eq 'Tcp') {
                $s = [Feather.Io]::Tcp($ip, $Port, ($d -eq 'ToNas'), $bytes, $cap * 1e6, [ref]$note)
            } else {
                $file = Join-Path $dir "$cap.bin"
                if ($d -eq 'ToNas') { $s = [Feather.Io]::WriteFile($file, $bytes, 1MB, $cap * 1e6) }
                else { $s = [Feather.Io]::ReadFile($file, $bytes, 1MB, $cap * 1e6) }
            }
            $speed = $bytes / 1e6 / $s
            Write-StepLog $Log ("result {0} {1}, {2}: {3:N1} MB/s in {4:N1} s {5}" -f $Mode, $d, $name, $speed, $s, $note)
            $results += [pscustomobject]@{ Test = $Mode; Direction = $d; Cap = $name; MBps = [math]::Round($speed, 1) }
            Start-Sleep -Milliseconds 500
            $bad = Test-Healthy
            if ($bad) { Write-StepLog $Log "STOP: $bad"; break all }
        }
        if ($Mode -eq 'Copy' -and $cap -gt 0) { Remove-Item -LiteralPath $file }
    }
    if ($Mode -eq 'Copy' -and -not $bad -and $StepsMBps -contains 0) {
        # What Explorer does, with a local file
        $local = Join-Path $env:TEMP ('feather-' + [guid]::NewGuid().ToString('N') + '.bin')
        try {
            Write-StepLog $Log 'start  Windows copy function, both ways'
            $w = [Diagnostics.Stopwatch]::StartNew(); [IO.File]::Copy($file, $local); $t = $w.Elapsed.TotalSeconds
            $n = (Get-Item -LiteralPath $local).Length
            $results += [pscustomobject]@{ Test = 'Explorer copy'; Direction = 'FromNas'; Cap = 'no cap'; MBps = [math]::Round($n / 1e6 / $t, 1) }
            $w.Restart(); [IO.File]::Copy($local, (Join-Path $dir 'copy.bin')); $t = $w.Elapsed.TotalSeconds
            $results += [pscustomobject]@{ Test = 'Explorer copy'; Direction = 'ToNas'; Cap = 'no cap'; MBps = [math]::Round($n / 1e6 / $t, 1) }
            Write-StepLog $Log 'done   Windows copy function'
        } finally { if (Test-Path -LiteralPath $local) { Remove-Item -LiteralPath $local } }
    }
} finally {
    if ($dir -and (Test-Path -LiteralPath $dir)) { Remove-Item -LiteralPath $dir -Recurse }
}
$results | Format-Table -AutoSize
Write-Host "Log: $Log. MB/s means 1000000 bytes per second."
