# Separate Windows guest process. Records only coarse PanWatch process/window/listener state on COM2.
param([string]$Run, [string]$Progress, [int]$ParentId)

$ErrorActionPreference = 'Stop'
if ($Run -cnotmatch '^[a-f0-9]{32}$' -or -not [IO.Path]::IsPathRooted($Progress)) { exit 1 }
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
public static class PanWatchQAWatchedWindows {
    private delegate bool Enumerator(IntPtr window, IntPtr context);
    [DllImport("user32.dll")] private static extern bool EnumWindows(Enumerator callback, IntPtr context);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint owner);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetWindowText(IntPtr window, StringBuilder text, int length);

    public static string[] Observe(int[] owned) {
        var result = new List<string>();
        var foreground = GetForegroundWindow();
        EnumWindows(delegate(IntPtr hwnd, IntPtr unused) {
            uint owner;
            if (GetWindowThreadProcessId(hwnd, out owner) == 0 || Array.IndexOf(owned, (int)owner) < 0) return true;
            if (result.Count >= 12) return false;
            var caption = new StringBuilder(96);
            GetWindowText(hwnd, caption, caption.Capacity);
            var text = caption.ToString();
            var role = (text == "PanWatch Workspace" || text == "PanWatch \u5de5\u4f5c\u533a")
                ? "chooser" : (text.StartsWith("PanWatch", StringComparison.Ordinal) ? "panwatch" : "other");
            result.Add(role + ":" + (IsWindowVisible(hwnd) ? "visible" : "hidden") + ":" + (foreground == hwnd ? "foreground" : "background"));
            return true;
        }, IntPtr.Zero);
        return result.ToArray();
    }
}
'@

$serial = [IO.Ports.SerialPort]::new('COM2', 115200)
$serial.WriteTimeout = 2000

function Read-LocalStatus([int]$Port, [string]$Route) {
    $request = [Net.HttpWebRequest][Net.WebRequest]::Create("http://127.0.0.1:$Port$Route")
    $request.Proxy = $null
    $request.AllowAutoRedirect = $false
    $request.Timeout = 1500
    $request.ReadWriteTimeout = 1500
    $request.KeepAlive = $false
    $response = $null
    try {
        $response = $request.GetResponse()
        return [int]$response.StatusCode
    } catch {
        $failure = $_.Exception
        while ($failure -and $failure -isnot [Net.WebException]) { $failure = $failure.InnerException }
        if ($failure -and $failure.Response) {
            $response = $failure.Response
            return [int]$response.StatusCode
        }
        return 0
    } finally {
        if ($response) { $response.Dispose() }
    }
}

try {
    $serial.Open()
    $deadline = [DateTime]::UtcNow.AddMinutes(52)
    $sequence = 0
    while ([DateTime]::UtcNow -lt $deadline -and (Get-Process -Id $ParentId -ErrorAction SilentlyContinue)) {
        [int[]]$appIds = @(Get-Process -Name PanWatch -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
        [int[]]$backendIds = @(Get-Process -Name panwatch-m0 -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
        $stage = 'unknown'
        try {
            $phase = [IO.File]::ReadAllText($Progress)
            if ($phase -cmatch '^[a-z0-9-]{1,72}$') { $stage = $phase }
        } catch { }
        $listeners = [ordered]@{ launcher = 0; backend = 0 }
        $launcherPort = 0
        foreach ($row in @(netstat.exe -ano -p tcp)) {
            if ($row -match '^\s*TCP\s+127\.0\.0\.1:(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$') {
                $owner = [int]$Matches[2]
                if ($appIds -contains $owner) {
                    $listeners.launcher++
                    $launcherPort = [int]$Matches[1]
                }
                if ($backendIds -contains $owner) { $listeners.backend++ }
            }
        }
        $rootStatus = $null
        $healthStatus = $null
        if ($listeners.launcher -eq 1) {
            $rootStatus = Read-LocalStatus $launcherPort '/'
            $healthStatus = Read-LocalStatus $launcherPort '/_desktop/health'
        }
        $record = [ordered]@{
            utc = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
            stage = $stage
            launcher_count = $appIds.Count
            backend_count = $backendIds.Count
            windows = @([PanWatchQAWatchedWindows]::Observe($appIds))
            loopback_listeners = $listeners
            launcher_root_status = $rootStatus
            launcher_health_without_session_status = $healthStatus
        }
        $json = $record | ConvertTo-Json -Compress -Depth 4
        $base64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
        $serial.WriteLine("PANWATCH_WATCHDOG1 $Run $sequence $base64")
        $sequence++
        Start-Sleep -Seconds 8
    }
} finally { $serial.Dispose() }
