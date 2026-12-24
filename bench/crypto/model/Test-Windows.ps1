# SPDX-License-Identifier: GPL-2.0-or-later
# The real Windows 11 SMB client of this PC against ksmbd in the emulator (or any other test server).
# Windows 11 requires signing and drops a response with a wrong signature ("Invalid Signature"), which
# neither smbclient nor Linux reports as clearly.
#   in WSL:     PORT=4450 run-guest.sh <work dir> test-smb-guest.sh feather.signing=auto feather.encryption=auto
#   in Windows: powershell -ExecutionPolicy Bypass -File Test-Windows.ps1 -Port 4450 -Stop
# The connection is not persistent and is removed at the end; no Windows setting is touched.
param([int]$Port = 4450, [int]$MB = 6, [string]$Server = '127.0.0.1', [switch]$Stop)
$share = "\\$Server\share"
$bad = 0
function Test($what, [scriptblock]$code) {
    $t = [Diagnostics.Stopwatch]::StartNew()
    try { $r = & $code } catch { $r = $_.Exception.Message }
    if ($r -eq $true) { "ok    $what ({0:n1} s)" -f $t.Elapsed.TotalSeconds }
    else { "FAIL  ${what}: $r"; $script:bad++ }
}
$ErrorActionPreference = 'Stop'

"Windows $([Environment]::OSVersion.Version), RequireSecuritySignature = $((Get-SmbClientConfiguration).RequireSecuritySignature)"
try { New-SmbMapping -RemotePath $share -TcpPort $Port -UserName tester -Password secret -Persistent $false | Out-Null }
catch { "FAIL  cannot connect: $($_.Exception.Message)"; exit 1 }
$tmp = Join-Path $env:TEMP "feather-wintest-$PID"
try {
    New-Item -ItemType Directory $tmp -Force | Out-Null
    $data = New-Object byte[] ($MB * 1MB + 77)
    (New-Object Random 5).NextBytes($data)
    [IO.File]::WriteAllBytes("$tmp\src", $data)
    Test "copy $MB MB to the server" { Copy-Item "$tmp\src" "$share\win.bin"; (Get-Item "$share\win.bin").Length -eq $data.Length }
    Test 'copy back, same content' {
        Copy-Item "$share\win.bin" "$tmp\back"
        (Get-FileHash "$tmp\src").Hash -eq (Get-FileHash "$tmp\back").Hash
    }
    Test 'unbuffered reads up to and beyond the end of the file' {
        $fs = New-Object IO.FileStream("$share\win.bin", [IO.FileMode]::Open, [IO.FileAccess]::Read,
            [IO.FileShare]::ReadWrite, 4096, [IO.FileOptions]0x20000000)
        try {
            [void]$fs.Seek($MB * 1MB, 'Begin')
            $buf = New-Object byte[] 4096
            ($fs.Read($buf, 0, 4096) -eq 77) -and ($fs.Read($buf, 0, 4096) -eq 0)
        } finally { $fs.Close() }
    }
    Test 'read the permissions' { (Get-Acl "$share\win.bin").Sddl.Length -gt 0 }
    Test '40 small files written, listed and read' {
        1..40 | ForEach-Object { [IO.File]::WriteAllText("$share\small-$_.txt", "file $_") }
        $l = @(Get-ChildItem "$share\small-*.txt")
        ($l.Count -eq 40) -and -not ($l | Where-Object { (Get-Content $_.FullName) -ne "file $($_.BaseName -replace '\D')" })
    }
    Test 'rename and delete' {
        Rename-Item "$share\small-1.txt" 'renamed.txt'
        Remove-Item "$share\small-*.txt", "$share\renamed.txt", "$share\win.bin"
        -not (Test-Path "$share\win.bin")
    }
    if ($Stop) { [IO.File]::WriteAllText("$share\stop", 'x') }
} finally {
    Remove-SmbMapping -RemotePath $share -Force -ErrorAction SilentlyContinue
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
"$bad problems"
exit $bad
