# SPDX-License-Identifier: GPL-2.0-or-later
<#
.SYNOPSIS
  Copy files of awkward sizes to a share and back and compare SHA-256 sums.
.DESCRIPTION
  Each file is copied to the share with the Windows copy function, read back without Windows' cache,
  copied back, overwritten in part in the middle, and compared again. Prints the sums, so they can also be
  compared with "sha256sum" on the NAS (keep the files with -Keep).
.EXAMPLE
  .\Test-Integrity.ps1 -Share \\192.168.1.20\data
#>
param([Parameter(Mandatory)][string]$Share, [int]$LargeMiB = 300, [switch]$Keep, [switch]$Force)
. (Join-Path $PSScriptRoot 'Common.ps1')
if ($Share -notmatch '^\\\\([^\\]+)\\[^\\]+') { throw 'Use -Share \\server\share' }
Test-AdapterSafe (Get-PathAdapter (Get-ServerAddress $Matches[1])) -Force:$Force

$sizes = 0, 1, 7, 8, 4095, 4096, 4097, 65535, 65536, 65537, 1048575, 1048576, 1048577, 2101247, 8388611, ($LargeMiB * 1MB + 12345)
$id = 'integrity-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
$there = Join-Path $Share $id
$here = Join-Path $env:TEMP $id
$bad = 0
[void](New-Item -ItemType Directory -Path $there); [void](New-Item -ItemType Directory -Path $here)
try {
    foreach ($n in $sizes) {
        $a = Join-Path $here "f$n"; $b = Join-Path $there "f$n"; $c = Join-Path $here "back$n"
        $f = [IO.File]::Create($a)
        try { for ($o = [long]0; $o -lt $n; $o += 1MB) { $p = [Feather.Io]::Noise([int][math]::Min(1MB, $n - $o), [int](($o / 1MB + $n) % [int]::MaxValue)); $f.Write($p, 0, $p.Length) } } finally { $f.Dispose() }
        $want = [Feather.Io]::Sha256($a, $false)
        [IO.File]::Copy($a, $b)
        $got = [Feather.Io]::Sha256($b, $true)
        [IO.File]::Copy($b, $c)
        $back = [Feather.Io]::Sha256($c, $false)
        # Change 100001 bytes at an odd place, here and there
        if ($n -gt 300000) {
            $p = [Feather.Io]::Noise(100001, 99)
            foreach ($x in $a, $b) { $f = [IO.File]::Open($x, 'Open', 'ReadWrite'); try { [void]$f.Seek(77777, 'Begin'); $f.Write($p, 0, $p.Length) } finally { $f.Dispose() } }
            $want2 = [Feather.Io]::Sha256($a, $false); $got2 = [Feather.Io]::Sha256($b, $true)
        } else { $want2 = $got2 = '' }
        $ok = $want -eq $got -and $want -eq $back -and $want2 -eq $got2
        if (-not $ok) { $bad++ }
        '{0,-5} {1,11} bytes  {2}' -f $(if ($ok) { 'ok' } else { 'WRONG' }), $n, $(if ($want2) { $got2 } else { $got })
        Remove-Item -LiteralPath $a, $c
    }
} finally {
    Remove-Item -LiteralPath $here -Recurse
    if ($Keep) { "Files are in $there" } else { Remove-Item -LiteralPath $there -Recurse }
}
if ($bad) { "FAIL: $bad files differ"; exit 1 } else { "PASS: $(@($sizes).Count) files, all sums equal" }
