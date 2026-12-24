# SPDX-License-Identifier: GPL-2.0-or-later
# Shared by Test-Speed.ps1 and Test-Integrity.ps1. Windows PowerShell 5.1. Changes no settings.
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'

function Get-ServerAddress([string]$Name) {
    $ip = $null
    if ([Net.IPAddress]::TryParse($Name, [ref]$ip)) { return $ip.ToString() }
    # IPv4 on purpose: the NAS's network chip helps with checksums only for IPv4
    $a = [Net.Dns]::GetHostAddresses($Name) | Where-Object AddressFamily -eq 'InterNetwork' | Select-Object -First 1
    if (-not $a) { throw "No IPv4 address for $Name" }
    return $a.ToString()
}

# The network adapter that is used to reach the server, and what is known about its driver.
function Get-PathAdapter([string]$Address) {
    $route = Find-NetRoute -RemoteIPAddress $Address | Where-Object { $_.PSObject.Properties['InterfaceIndex'] } | Select-Object -First 1
    Get-NetAdapter -InterfaceIndex $route.InterfaceIndex -ErrorAction SilentlyContinue
}

# The 2016 Realtek USB driver (10.7.x) is suspected of a blue screen under full load.
function Test-AdapterSafe($Adapter, [switch]$Force) {
    if (-not $Adapter) { Write-Host 'No physical adapter on the path (local test?), driver check skipped.'; return }
    Write-Host ("Adapter: {0}, {1}, driver {2} from {3}, MTU {4}" -f $Adapter.InterfaceDescription, $Adapter.LinkSpeed,
        $Adapter.DriverVersion, $Adapter.DriverDate, (Get-NetIPInterface -InterfaceIndex $Adapter.ifIndex -AddressFamily IPv4).NlMtu)
    if ($Adapter.DriverVersion -like '10.7.*' -and -not $Force) {
        throw "This driver version ($($Adapter.DriverVersion)) is the one suspected of the crash. Install Microsoft's 11.4.x driver first, or use -Force."
    }
}

function Get-AdapterErrors($Adapter) {
    if (-not $Adapter) { return 0 }
    $s = Get-NetAdapterStatistics -Name $Adapter.Name
    return [long]$s.ReceivedPacketErrors + $s.OutboundPacketErrors
}

# Written through to the disk, so the last step is known even after a crash.
function Write-StepLog([string]$Path, [string]$Text) {
    $line = (Get-Date -Format 's') + ' ' + $Text
    Write-Host $line
    $b = [Text.Encoding]::UTF8.GetBytes($line + "`r`n")
    $f = New-Object IO.FileStream($Path, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read, 4096, [IO.FileOptions]::WriteThrough)
    try { $f.Write($b, 0, $b.Length); $f.Flush($true) } finally { $f.Dispose() }
}

if (-not ('Feather.Io' -as [type])) {
    Add-Type -TypeDefinition @'
using System; using System.Diagnostics; using System.IO; using System.Net.Sockets; using System.Security.Cryptography; using System.Text; using System.Threading;
namespace Feather {
public static class Io {
    // Not buffered by Windows, otherwise a file that was just written is read back from this PC's memory
    public const FileOptions NoBuffering = (FileOptions)0x20000000;
    static void Pace(Stopwatch w, long done, double rate) {
        if (rate <= 0) return;
        double ahead = done / rate - w.Elapsed.TotalSeconds;
        if (ahead > 0.002) Thread.Sleep((int)(ahead * 1000));
    }
    public static byte[] Noise(int n, int seed) { var b = new byte[n]; new Random(seed).NextBytes(b); return b; }
    // All return seconds
    public static double WriteFile(string path, long bytes, int chunk, double rate) {
        var buf = Noise(chunk, 1); var w = Stopwatch.StartNew(); long done = 0;
        using (var f = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1, FileOptions.SequentialScan)) {
            while (done < bytes) { int n = (int)Math.Min(chunk, bytes - done); f.Write(buf, 0, n); done += n; Pace(w, done, rate); }
            f.Flush(true);
        }
        return w.Elapsed.TotalSeconds;
    }
    public static double ReadFile(string path, long bytes, int chunk, double rate) {
        var buf = new byte[chunk]; var w = Stopwatch.StartNew(); long done = 0;
        using (var f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1, NoBuffering | FileOptions.SequentialScan)) {
            int n; while (done < bytes && (n = f.Read(buf, 0, chunk)) > 0) { done += n; Pace(w, done, rate); }
        }
        if (done < bytes) throw new IOException("file is shorter than expected");
        return w.Elapsed.TotalSeconds;
    }
    // Raw TCP against "nasbench serve". toNas: this PC sends
    public static double Tcp(string host, int port, bool toNas, long bytes, double rate, out string report) {
        report = "";
        using (var c = new TcpClient()) {
            c.NoDelay = true; c.SendTimeout = c.ReceiveTimeout = 20000; c.SendBufferSize = c.ReceiveBufferSize = 1 << 20;
            c.Connect(host, port); var s = c.GetStream();
            var req = Encoding.ASCII.GetBytes((toNas ? "R " : "S ") + bytes + " " + (long)rate + "\n"); s.Write(req, 0, req.Length);
            int chunk = rate > 0 ? 65536 : 262144; var buf = Noise(chunk, 2); long done = 0; var w = Stopwatch.StartNew();
            if (toNas) {
                while (done < bytes) { int n = (int)Math.Min(chunk, bytes - done); s.Write(buf, 0, n); done += n; Pace(w, done, rate); }
                int r = s.Read(buf, 0, buf.Length); report = Encoding.ASCII.GetString(buf, 0, r).Trim();
            } else {
                int n; while (done < bytes && (n = s.Read(buf, 0, buf.Length)) > 0) done += n;
                if (done < bytes) throw new IOException("connection ended early");
                s.WriteByte(1);
            }
            return w.Elapsed.TotalSeconds;
        }
    }
    public static string Sha256(string path, bool unbuffered) {
        using (var h = SHA256.Create())
        using (var f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1, (unbuffered ? NoBuffering : 0) | FileOptions.SequentialScan)) {
            var buf = new byte[1 << 20]; int n;
            while ((n = f.Read(buf, 0, buf.Length)) > 0) h.TransformBlock(buf, 0, n, null, 0);
            h.TransformFinalBlock(buf, 0, 0);
            return BitConverter.ToString(h.Hash).Replace("-", "").ToLowerInvariant();
        }
    }
}}
'@
}
