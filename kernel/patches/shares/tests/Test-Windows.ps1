# SPDX-License-Identifier: GPL-2.0-only
# The real Windows 11 of this PC against the test machine: how Explorer and programs delete, replace, restore.
#   in WSL:     TESTS=shell run.sh x86 KERNEL ROOT.img DIR
#   in Windows: powershell -ExecutionPolicy Bypass -File Test-Windows.ps1 -Port 14450
# Two people at once: Windows takes 127.0.0.1 and localhost for two servers. The connections are not
# persistent and are removed at the end, no Windows setting is touched.
param([int]$Port = 14450, [string]$Share = 'Files', [string]$Only = '')
$ErrorActionPreference = 'Stop'
$S = "\\127.0.0.1\$Share"
$M = "\\localhost\$Share"
$Bin = 'Recycle bin'
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
public static class Win {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  struct Op { public IntPtr w; public uint f; public string from, to; public ushort flags; public bool any; public IntPtr m; public string t; }
  [DllImport("shell32.dll", CharSet = CharSet.Unicode)] static extern int SHFileOperationW(ref Op o);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool MoveFileExW(string a, string b, uint f);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool DeleteFileW(string a);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool ReplaceFileW(string a, string b, string c, uint f, IntPtr x, IntPtr y);
  static string Result(bool ok) { return ok ? "ok" : new Win32Exception(Marshal.GetLastWin32Error()).Message; }
  // What Explorer does, without its questions and windows. 1 move, 2 copy, 3 delete
  public static string Shell(uint f, string from, string to) {
    var o = new Op { f = f, from = from.Replace("|", "\0") + "\0\0", to = to == null ? null : to + "\0\0", flags = 0x614 };
    int r = SHFileOperationW(ref o);
    return r == 0 && !o.any ? "ok" : "error 0x" + r.ToString("x") + (o.any ? " aborted" : "");
  }
  public static string Move(string a, string b, uint flags) { return Result(MoveFileExW(a, b, flags)); }
  public static string Replace(string dst, string src, string backup) {
    return Result(ReplaceFileW(dst, src, backup == "" ? null : backup, 0, IntPtr.Zero, IntPtr.Zero));
  }
  public static string Delete(string a) { return Result(DeleteFileW(a)); }
  // Open with FILE_FLAG_DELETE_ON_CLOSE, write one letter, close
  public static void Temp(string p, bool create) {
    using (var f = new FileStream(p, create ? FileMode.CreateNew : FileMode.Open, FileAccess.ReadWrite, FileShare.Read, 4096, FileOptions.DeleteOnClose))
      f.WriteByte(65);
  }
}
'@
function Write-Doc($p, $text) { [IO.File]::WriteAllText($p, $text) }
function Read-Doc($p) { [IO.File]::ReadAllText($p) }
function Get-Tree {
    $all = Get-ChildItem -LiteralPath $S -Recurse -Force | Sort-Object FullName | ForEach-Object {
        $n = $_.FullName.Substring($S.Length + 1)
        if ($_.PSIsContainer) { "$n\" } else { "$n=" + $(try { Read-Doc $_.FullName } catch { '?' }) }
    }
    @($all | Where-Object { $_ -ne "$Bin\" }) -join ' | '
}
# Windows remembers for 5 seconds that a name did not exist, so a name that comes back needs patience
function Clear-Share {
    for ($i = 0; $i -lt 30; $i++) {
        Get-ChildItem -LiteralPath $S -Force | Where-Object Name -ne $Bin | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        Get-ChildItem -LiteralPath "$S\$Bin" -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Get-Tree)) { return }
        Start-Sleep -Milliseconds 500
    }
    throw "The share cannot be emptied: $(Get-Tree)"
}
$bad = 0
function Test-Case([string]$what, [scriptblock]$code, [string]$want) {
    if ($Only -and $what -notmatch $Only) { return }
    Clear-Share
    $t = [Diagnostics.Stopwatch]::StartNew()
    try { $r = @(& $code) -join ', ' } catch { $r = 'EXCEPTION ' + $_.Exception.Message }
    $sec = '{0:n1} s' -f $t.Elapsed.TotalSeconds
    $got = "$r : $(Get-Tree)"
    if ($got -ceq $want) { "ok    $what ($sec)" }
    else { "FAIL  $what ($sec)`n        got  $got`n        want $want"; $script:bad++ }
}
New-SmbMapping -RemotePath $S -TcpPort $Port -UserName anna -Password secret-anna -Persistent $false | Out-Null
New-SmbMapping -RemotePath $M -TcpPort $Port -UserName marc -Password secret-marc -Persistent $false | Out-Null
$tmp = Join-Path $env:TEMP "feather-win-$PID"
New-Item -ItemType Directory $tmp -Force | Out-Null
try {
    # --- Explorer
    Test-Case 'Explorer: delete a file' {
        Write-Doc "$S\a.txt" 1; [Win]::Shell(3, "$S\a.txt", $null) } 'ok : Recycle bin\a.txt=1'
    Test-Case 'Explorer: delete three files' {
        1..3 | ForEach-Object { Write-Doc "$S\$_" $_ }; [Win]::Shell(3, "$S\1|$S\2|$S\3", $null)
    } 'ok : Recycle bin\1=1 | Recycle bin\2=2 | Recycle bin\3=3'
    Test-Case 'Explorer: delete a folder' {
        [void](mkdir "$S\d\e"); Write-Doc "$S\d\x" 1; Write-Doc "$S\d\e\y" 2; [Win]::Shell(3, "$S\d", $null)
    } 'ok : Recycle bin\d\ | Recycle bin\d\e\ | Recycle bin\d\e\y=2 | Recycle bin\d\x=1'
    Test-Case 'Explorer: delete in the bin' {
        Write-Doc "$S\a" 1; [Win]::Shell(3, "$S\a", $null); [Win]::Shell(3, "$S\$Bin\a", $null) } 'ok, ok : '
    Test-Case 'Explorer: delete the bin itself' {
        Write-Doc "$S\a" 1; [Win]::Shell(3, "$S\a", $null); [void][Win]::Shell(3, "$S\$Bin", $null); Test-Path "$S\$Bin" } 'ok, True : '
    Test-Case 'Explorer: restore a file' {
        [void](mkdir "$S\d"); Write-Doc "$S\d\x" 1; [Win]::Shell(3, "$S\d\x", $null); [Win]::Shell(1, "$S\$Bin\d\x", "$S\d")
    } 'ok, ok : d\ | d\x=1 | Recycle bin\d\'
    Test-Case 'Explorer: restore a file over a newer one' {
        Write-Doc "$S\x" old; [Win]::Delete("$S\x"); Write-Doc "$S\x" new; [Win]::Shell(1, "$S\$Bin\x", $S)
    } 'ok, ok : Recycle bin\x (2)=new | x=old'
    Test-Case 'Explorer: restore a folder' {
        [void](mkdir "$S\d"); Write-Doc "$S\d\x" 1; Write-Doc "$S\d\y" 2; [Win]::Shell(3, "$S\d", $null); [Win]::Shell(1, "$S\$Bin\d", $S)
    } 'ok, ok : d\ | d\x=1 | d\y=2'
    Test-Case 'Explorer: restore a folder into the one that is still there' {
        [void](mkdir "$S\d"); Write-Doc "$S\d\x" 1; Write-Doc "$S\d\y" 2; [Win]::Shell(3, "$S\d\x", $null); [Win]::Shell(1, "$S\$Bin\d", $S)
    } 'ok, ok : d\ | d\x=1 | d\y=2'
    Test-Case 'Explorer: move over a file' {
        [void](mkdir "$S\d"); Write-Doc "$S\d\x" old; Write-Doc "$S\x" new; [Win]::Shell(1, "$S\x", "$S\d")
    } 'ok : d\ | d\x=new | Recycle bin\d\ | Recycle bin\d\x=old'
    Test-Case 'Explorer: copy over a file is not a delete' {
        Write-Doc "$S\x" old; Write-Doc "$tmp\x" new; [Win]::Shell(2, "$tmp\x", $S) } 'ok : x=new'
    Test-Case 'Explorer: read-only and hidden files' {
        Write-Doc "$S\r" 1; Write-Doc "$S\h" 2; attrib +r "$S\r"; attrib +h "$S\h"; [Win]::Shell(3, "$S\r|$S\h", $null); attrib -r "$S\$Bin\r"
    } 'ok : Recycle bin\h=2 | Recycle bin\r=1'
    # --- Programs
    Test-Case 'del, Remove-Item, File.Delete, rd /s' {
        1..3 | ForEach-Object { Write-Doc "$S\$_" $_ }; [void](mkdir "$S\d\e"); Write-Doc "$S\d\e\y" 4
        cmd /c "del `"$S\1`""; Remove-Item "$S\2"; [IO.File]::Delete("$S\3"); cmd /c "rd /s /q `"$S\d`""
    } ' : Recycle bin\1=1 | Recycle bin\2=2 | Recycle bin\3=3 | Recycle bin\d\ | Recycle bin\d\e\ | Recycle bin\d\e\y=4'
    Test-Case 'a large file, deleted at once' {
        $data = New-Object byte[] 20000000; (New-Object Random 5).NextBytes($data); [IO.File]::WriteAllBytes("$S\big", $data)
        [Win]::Delete("$S\big"); $back = [IO.File]::ReadAllBytes("$S\$Bin\big"); Remove-Item "$S\$Bin\big"
        [Linq.Enumerable]::SequenceEqual([byte[]]$data, [byte[]]$back) } 'ok, True : '
    Test-Case '300 files in one folder' {
        [void](mkdir "$S\d"); 1..300 | ForEach-Object { Write-Doc "$S\d\$_" $_ }; [Win]::Shell(3, "$S\d", $null)
        @(Get-ChildItem "$S\$Bin\d").Count; Remove-Item "$S\$Bin\d" -Recurse } 'ok, 300 : '
    # Windows does not send what was written last if the file is to be deleted anyway
    Test-Case 'delete on close' { Write-Doc "$S\f" 1; [Win]::Temp("$S\f", $false) } ' : Recycle bin\f=1'
    Test-Case 'delete on close, a new file (lock file of Office)' { [Win]::Temp("$S\~`$l.docx", $true) } ' : Recycle bin\~$l.docx='
    Test-Case 'save by MoveFileEx over the old file' {
        Write-Doc "$S\f" old; Write-Doc "$S\t" new; [Win]::Move("$S\t", "$S\f", 1) } 'ok : f=new | Recycle bin\f=old'
    Test-Case 'the same, right after reading the old file' {
        Write-Doc "$S\f" old; Write-Doc "$S\t" new; [void](Read-Doc "$S\f"); [Win]::Move("$S\t", "$S\f", 1) } 'ok : f=new | Recycle bin\f=old'
    Test-Case 'the same, right after ANOTHER person has read it' {
        Write-Doc "$S\f" old; Write-Doc "$S\t" new; [void](Read-Doc "$M\f"); [Win]::Move("$S\t", "$S\f", 1) } 'ok : f=new | Recycle bin\f=old'
    Test-Case 'the same, while another person has it open' {
        Write-Doc "$S\f" old; Write-Doc "$S\t" new
        $h = [IO.File]::Open("$M\f", 'Open', 'Read', 'ReadWrite,Delete')
        try { [Win]::Move("$S\t", "$S\f", 1) } finally { $h.Close() }
    } 'Access is denied : f=old | t=new'
    Test-Case 'delete, right after another person has read it' {
        Write-Doc "$S\f" old; [void](Read-Doc "$M\f"); [Win]::Delete("$S\f") } 'ok : Recycle bin\f=old'
    Test-Case 'ReplaceFile without a backup' {
        Write-Doc "$S\f" old; Write-Doc "$S\t" new; [Win]::Replace("$S\f", "$S\t", $null)
        # Under a temporary name like f~RF1a2b3c.TMP, together with an empty file that Windows makes for this
        (Get-ChildItem "$S\$Bin" -Force | ForEach-Object { Read-Doc $_.FullName }) -ne ''; Remove-Item "$S\$Bin\*" -Force
    } 'ok, old : f=new'
    Test-Case 'ReplaceFile with a backup' {
        Write-Doc "$S\f" old; Write-Doc "$S\t" new; [Win]::Replace("$S\f", "$S\t", "$S\f.bak") } 'ok : f=new | f.bak=old'
    Test-Case 'ReplaceFile with a backup that exists' {
        Write-Doc "$S\f" old; Write-Doc "$S\t" new; Write-Doc "$S\f.bak" older; [Win]::Replace("$S\f", "$S\t", "$S\f.bak")
    } 'ok : f=new | f.bak=old | Recycle bin\f.bak=older'
    Test-Case 'save like Word' {
        Write-Doc "$S\r.docx" v1; Write-Doc "$S\~WRD0000.tmp" v2; [Win]::Move("$S\r.docx", "$S\~WRL0001.tmp", 0)
        [Win]::Move("$S\~WRD0000.tmp", "$S\r.docx", 0); [Win]::Delete("$S\~WRL0001.tmp")
    } 'ok, ok, ok : r.docx=v2 | Recycle bin\~WRL0001.tmp=v1'
    # --- Letters: Windows takes "a" and "A" for the same name, the disk does not
    Test-Case 'change only the case of a name' { Write-Doc "$S\readme" 1; [Win]::Move("$S\readme", "$S\README", 0) } 'ok : README=1'
    Test-Case 'another spelling of the name of the bin' {
        Write-Doc "$S\a" 1; [Win]::Delete("$S\a"); [Win]::Delete("$S\RECYCLE BIN\A") } 'ok, ok : '
    Test-Case 'two deleted files that differ only in case' {
        Write-Doc "$S\Rep" one; [Win]::Delete("$S\Rep"); Write-Doc "$S\rep" two; [Win]::Delete("$S\rep")
        (Get-ChildItem "$S\$Bin" | ForEach-Object { Read-Doc $_.FullName } | Sort-Object)
        # What a person does who wants to get rid of the second one while the first one is on the screen
        $keep = [IO.File]::Open((Get-ChildItem "$S\$Bin" | Where-Object { (Read-Doc $_.FullName) -eq 'one' }).FullName, 'Open', 'Read', 'ReadWrite,Delete')
        try { [Win]::Delete((Get-ChildItem "$S\$Bin" | Where-Object { (Read-Doc $_.FullName) -eq 'two' }).FullName) } finally { $keep.Close() }
        (Get-ChildItem "$S\$Bin" | ForEach-Object { Read-Doc $_.FullName }); Remove-Item "$S\$Bin\*" -Force
    } 'ok, ok, one, two, ok, one : '
} finally {
    try { Clear-Share } catch { "cleaning up: $($_.Exception.Message)" }
    Remove-SmbMapping -RemotePath $S -Force -ErrorAction SilentlyContinue
    Remove-SmbMapping -RemotePath $M -Force -ErrorAction SilentlyContinue
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
"$bad problems"
exit $bad
