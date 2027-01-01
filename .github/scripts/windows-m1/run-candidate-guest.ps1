[CmdletBinding()]
param(
    [string]$Manifest = (Join-Path $PSScriptRoot 'candidate.json'),
    [string]$OutputRoot = (Join-Path $env:LOCALAPPDATA 'PanWatch-Windows-Candidate-QA'),
    [int]$TimeoutSeconds = 150,
    [switch]$NoSerial
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$inputManifest = Get-Content -LiteralPath $Manifest -Encoding UTF8 -Raw | ConvertFrom-Json
if ($inputManifest.run -cnotmatch '^[a-f0-9]{32}$') { throw 'Invalid QA run ID' }
$run = $inputManifest.run
$root = Join-Path $OutputRoot $run
$publish = (New-Item -Path (Join-Path $root 'publish') -ItemType Directory).FullName
$report = [ordered]@{
    protocol = 'panwatch-windows-candidate1'
    role = 'windows11-x64-rc9-d14'
    run = $run
    scope = 'native-windows-cloud-job-after-exit'
    manifest_sha256 = (Get-FileHash -LiteralPath $Manifest).Hash.ToLowerInvariant()
    result = 'FAIL'
    stage = 'starting'
    checks = [ordered]@{}
}
$serial = $null

function Require([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw [InvalidOperationException]::new("QA assertion: $Message") }
}

function Write-Frame([string]$Frame, [string]$Prefix = 'PANWATCH_CANDIDATE1') {
    if ($null -ne $serial) { $serial.WriteLine("$Prefix $Frame") }
}

function Stage([string]$Name) {
    $report.stage = $Name
    Write-Frame "STAGE $run $Name"
    Write-Host "PanWatch Windows candidate: $Name"
}

function Wait-For([string]$Description, [scriptblock]$Probe, [int]$Seconds = $TimeoutSeconds) {
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $value = & $Probe
        if ($null -ne $value -and $value -ne $false) { return $value }
        Start-Sleep -Milliseconds 500
    } while ([DateTime]::UtcNow -lt $deadline)
    throw [TimeoutException]::new("Timed out waiting for $Description")
}

function Hash-File([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Assert-File([string]$Path, [string]$Expected, [string]$Description) {
    Require ($Expected -cmatch '^[a-f0-9]{64}$') "Invalid $Description digest"
    Require ((Hash-File $Path) -ceq $Expected) "$Description SHA-256 differs from candidate manifest"
}

function Assert-X64Pe([string]$Path) {
    $reader = [IO.BinaryReader]::new([IO.File]::OpenRead($Path))
    try {
        Require ($reader.ReadUInt16() -eq 0x5a4d) 'Installed executable does not have a DOS header'
        $reader.BaseStream.Position = 0x3c
        $pe = $reader.ReadUInt32()
        Require ($pe -ge 64 -and $pe -le $reader.BaseStream.Length - 6) 'Installed executable has an invalid PE offset'
        $reader.BaseStream.Position = $pe
        Require ($reader.ReadUInt32() -eq 0x00004550 -and $reader.ReadUInt16() -eq 0x8664) 'Installed executable is not a Windows x64 PE'
    } finally { $reader.Dispose() }
}

function Get-FrontendHash([string]$Directory) {
    $folder = (Resolve-Path -LiteralPath $Directory).Path.TrimEnd('\')
    [string[]]$paths = @(Get-ChildItem -LiteralPath $folder -File -Recurse | ForEach-Object {
        $_.FullName.Substring($folder.Length + 1).Replace('\', '/')
    })
    [Array]::Sort($paths, [StringComparer]::Ordinal)
    Require ($paths.Length -gt 10) 'The shared frontend resource directory is incomplete'
    $lines = foreach ($path in $paths) { "$(Hash-File (Join-Path $folder $path))  $path" }
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes(($lines -join [char]10) + [char]10)
        return [ordered]@{
            files = $paths.Length
            sha256 = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant()
        }
    } finally { $sha.Dispose() }
}

function Get-Window([Diagnostics.Process]$App) {
    $App.Refresh()
    if ($App.HasExited) { throw 'Installed PanWatch exited during UI verification' }
    $handle = [PanWatchCandidateWindow]::GetForegroundWindow()
    [uint32]$owner = 0
    [void][PanWatchCandidateWindow]::GetWindowThreadProcessId($handle, [ref]$owner)
    if ($owner -ne $App.Id) {
        $foreground = Get-Process -Id $owner -ErrorAction SilentlyContinue
        if ($foreground.ProcessName -in @('StartMenuExperienceHost', 'SearchHost')) { $script:shell.SendKeys('{ESC}') }
        [void]$script:shell.AppActivate($App.Id)
        return
    }
    if ([PanWatchCandidateWindow]::IsWindowVisible($handle)) {
        return [Windows.Automation.AutomationElement]::FromHandle($handle)
    }
}

function Find-Control($Window, [string]$Name, [string]$Type) {
    $condition = [Windows.Automation.Condition]::TrueCondition
    if ($Type) {
        $controlType = [Windows.Automation.ControlType]::$Type
        $condition = [Windows.Automation.PropertyCondition]::new(
            [Windows.Automation.AutomationElement]::ControlTypeProperty, $controlType
        )
    }
    return $Window.FindAll([Windows.Automation.TreeScope]::Descendants, $condition) |
        Where-Object {
            -not $_.Current.IsOffscreen -and $_.Current.IsEnabled -and
                ($_.Current.Name -match $Name -or $_.Current.AutomationId -match $Name)
        } | Select-Object -First 1
}

function Wait-Control([Diagnostics.Process]$App, [string]$Name, [string]$Type = '') {
    return Wait-For "$Type $Name in the installed window" {
        try {
            $window = Get-Window $App
            if ($null -ne $window) { Find-Control $window $Name $Type }
        } catch [Windows.Automation.ElementNotAvailableException] { }
    }
}

function Activate($Element) {
    $pattern = $null
    if ($Element.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
        $pattern.Invoke()
    } elseif ($Element.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        $pattern.Select()
    } else {
        $Element.SetFocus()
        [Windows.Forms.SendKeys]::SendWait(' ')
    }
}

function Set-Field($Element, [string]$Value) {
    $Element.SetFocus()
    # Send actual input events so controlled React inputs update their state.
    [Windows.Forms.SendKeys]::SendWait('^a')
    [Windows.Forms.SendKeys]::SendWait($Value)
}

function Capture-Window([Diagnostics.Process]$App, [string]$Name) {
    $window = Wait-For 'visible PanWatch window in foreground' { Get-Window $App }
    $document = $window.FindFirst([Windows.Automation.TreeScope]::Descendants,
        [Windows.Automation.PropertyCondition]::new(
            [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Document
        ))
    Require ($null -ne $document) 'The foreground PanWatch window has no UI Automation web document'
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($App.Id)")
    $webviews = @(
        $children | Where-Object Name -eq 'msedgewebview2.exe'
        foreach ($child in $children) {
            if ($child.Name -ne 'msedgewebview2.exe') {
                Get-CimInstance Win32_Process -Filter "ParentProcessId = $($child.ProcessId)" |
                    Where-Object Name -eq 'msedgewebview2.exe'
            }
        }
    )
    Require ($webviews.Count -ge 1) 'Installed application has no owned WebView2 browser process'
    $raw = $window.Current.BoundingRectangle
    $windowRect = [Drawing.Rectangle]::new([int]$raw.X, [int]$raw.Y, [int]$raw.Width, [int]$raw.Height)
    $screen = [Windows.Forms.SystemInformation]::VirtualScreen
    $area = [Drawing.Rectangle]::Intersect($windowRect, $screen)
    Require ($area.Width -ge 600 -and $area.Height -ge 400) 'PanWatch window capture is too small'
    $bitmap = [Drawing.Bitmap]::new($area.Width, $area.Height)
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        try { $graphics.CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size) }
        finally { $graphics.Dispose() }
        $bitmap.Save((Join-Path $publish $Name), [Drawing.Imaging.ImageFormat]::Png)
    } finally { $bitmap.Dispose() }
}

function Launch-App {
    return Start-Process -FilePath $script:application -PassThru
}

function Get-Worker([Diagnostics.Process]$App) {
    return Get-CimInstance Win32_Process -Filter "ParentProcessId = $($App.Id)" |
        Where-Object { $_.Name -ieq $inputManifest.backend_name } | Select-Object -First 1
}

function Get-Workspace([string]$Profile, [string]$Mode) {
    $preferencesPath = Join-Path $Profile 'state\workspaces.json'
    return Wait-For "persisted $Mode workspace" {
        if (Test-Path -LiteralPath $preferencesPath -PathType Leaf) {
            $preferences = Get-Content -LiteralPath $preferencesPath -Encoding UTF8 -Raw | ConvertFrom-Json
            $preferences.workspaces | Where-Object {
                $_.id -eq $preferences.active -and $_.selection.mode -eq $Mode -and
                    ([int]$_.port -ge 1 -and [int]$_.port -le 65535)
            } | Select-Object -First 1
        }
    }
}

function Get-ResponseCode([string]$Url, [string]$Origin = '') {
    $request = [Net.HttpWebRequest]::Create($Url)
    $request.Proxy = $null
    $request.Timeout = 12000
    if ($Origin) { $request.Headers['Origin'] = $Origin }
    try { $response = $request.GetResponse() }
    catch [Net.WebException] {
        $response = $_.Exception.Response
        if ($null -eq $response) { throw }
    }
    try { return [int]$response.StatusCode }
    finally { $response.Dispose() }
}

function Assert-Loopback($Workspace) {
    $url = "http://127.0.0.1:$($Workspace.port)"
    $healthStatus = Get-ResponseCode "$url/_desktop/health"
    Require ($healthStatus -eq 403) 'The desktop health route did not reject a request without its launch session'
    $foreignStatus = Get-ResponseCode "$url/" 'https://example.invalid'
    Require ($foreignStatus -eq 403) 'The desktop loopback accepted an unrelated origin'
    $sameOriginStatus = Get-ResponseCode "$url/"
    Require ($sameOriginStatus -eq 200) 'Installed same-origin static UI did not return HTTP 200'
    $client = [Net.WebClient]::new()
    $client.Proxy = $null
    $received = Join-Path $root 'same-origin-index.html'
    try { $client.DownloadFile("$url/", $received) }
    finally { $client.Dispose() }
    Require ((Hash-File $received) -ceq $script:indexSha) 'Same-origin UI differs from the exact installed shared index'
    Remove-Item -LiteralPath $received
    return [ordered]@{ static = 200; no_session = 403; unrelated_origin = 403; installed_index_match = $true }
}

function Assert-RemoteProfile([string]$Profile, $Workspace) {
    Require ($Workspace.selection.origin -ceq $inputManifest.remote_origin) 'Remembered remote origin differs'
    $data = Join-Path $Profile "workspaces\$($Workspace.id)\data"
    $localData = Join-Path $Profile 'data'
    Require (-not (Test-Path -LiteralPath $localData)) 'Remote profile unexpectedly created a local business folder'
    Require (-not (Test-Path -LiteralPath $data)) 'Remote workspace unexpectedly created a workspace business folder'
    $files = @(Get-ChildItem -LiteralPath $Profile -Filter 'panwatch.db*' -Recurse -File)
    Require ($files.Count -eq 0) 'Remote profile unexpectedly created a local database'
}

function Setup-Login([Diagnostics.Process]$App, [string]$User, [string]$Password) {
    [void](Wait-Control $App '^Secure your installation$')
    Set-Field (Wait-Control $App '^(Username|login-username)$' 'Edit') $User
    Set-Field (Wait-Control $App '^(Create password|login-password)$' 'Edit') $Password
    Set-Field (Wait-Control $App '^(Confirm password|login-confirm-password)$' 'Edit') $Password
    Activate (Wait-Control $App '^Save password and continue$' 'Button')
    Activate (Wait-Control $App '^Explore without AI key$' 'Button')
    [void](Wait-Control $App '^Add account$' 'Button')
}

function Open-Portfolio([Diagnostics.Process]$App, [string]$User, [string]$Password) {
    $first = Wait-For 'portfolio or normal reauthentication' {
        $window = Get-Window $App
        if ($window) {
            $button = Find-Control $window '^Add account$' 'Button'
            if ($button) { return 'portfolio' }
            $login = Find-Control $window '^Sign in$' 'Button'
            if ($login) { return 'login' }
            $link = Find-Control $window '^Portfolio$' 'Hyperlink'
            if ($link) { return 'navigation' }
        }
    }
    if ($first -eq 'login') {
        Set-Field (Wait-Control $App '^(Username|login-username)$' 'Edit') $User
        Set-Field (Wait-Control $App '^(Password|login-password)$' 'Edit') $Password
        Activate (Wait-Control $App '^Sign in$' 'Button')
    }
    if ($first -ne 'portfolio') { Activate (Wait-Control $App '^Portfolio$' 'Hyperlink') }
    [void](Wait-Control $App '^Add account$' 'Button')
}

function Assert-Watchlist([Diagnostics.Process]$App) {
    Activate (Wait-Control $App '^Watchlist\s*\d*$' 'Button')
    [void](Wait-Control $App '^Alerts only$' 'Button')
    Activate (Wait-Control $App '^Positions\s*\d*$' 'Button')
    [void](Wait-Control $App '^Add account$' 'Button')
}

function Add-Account([Diagnostics.Process]$App, [string]$Account) {
    Activate (Wait-Control $App '^Add account$' 'Button')
    Set-Field (Wait-Control $App '^Account name$' 'Edit') $Account
    Set-Field (Wait-Control $App '^(Available funds|account-available-funds)$' 'Edit') '1234.56'
    Activate (Wait-Control $App '^Create$' 'Button')
    [void](Wait-Control $App ('^' + [Regex]::Escape($Account) + '$'))
}

function Choose-Remote([Diagnostics.Process]$App) {
    Activate (Wait-Control $App '^Remote workspace' 'RadioButton')
    Set-Field (Wait-Control $App '^(PanWatch HTTPS address|remote-address)$' 'Edit') $inputManifest.remote_origin
    Activate (Wait-Control $App '^Open workspace$' 'Button')
}

function Invoke-CloudJson([string]$Path, [string]$Method = 'GET', $Data = $null, [string]$Token = '', [string]$Control = '') {
    Require ($Path.StartsWith('/') -and -not $Path.StartsWith('//')) 'Cloud request path is not relative to the fixed HTTPS origin'
    $request = [Net.HttpWebRequest]::Create($inputManifest.remote_origin + $Path)
    $request.Proxy = $null
    $request.Method = $Method
    $request.AllowAutoRedirect = $false
    [PanWatchCandidateWindow]::PinSyntheticCloudLeaf($request, $inputManifest.remote_leaf_sha256)
    $request.Timeout = 7000
    $request.ReadWriteTimeout = 7000
    if ($Token) { $request.Headers['Authorization'] = "Bearer $Token" }
    if ($Control) { $request.Headers['X-PanWatch-QA-Key'] = $Control }
    if ($null -ne $Data) {
        $encoded = [Text.Encoding]::UTF8.GetBytes(($Data | ConvertTo-Json -Depth 8 -Compress))
        $request.ContentType = 'application/json'
        $request.ContentLength = $encoded.Length
        $stream = $request.GetRequestStream()
        try { $stream.Write($encoded, 0, $encoded.Length) } finally { $stream.Dispose() }
    }
    $response = $request.GetResponse()
    try {
        $reader = [IO.StreamReader]::new($response.GetResponseStream(), [Text.Encoding]::UTF8)
        try { return ($reader.ReadToEnd() | ConvertFrom-Json) }
        finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}

function Quit-Normally([Diagnostics.Process]$App, [int]$WorkerId) {
    $worker = Get-Process -Id $WorkerId -ErrorAction SilentlyContinue
    Require ($null -ne $worker) 'The owned worker was absent before explicit quit'
    $attempt = [ordered]@{
        stage = $report.stage
        action = 'native_panwatch_menu'
        app_pid = $App.Id
        worker_pid = $WorkerId
        menu_command_id = $null
        command_queued = $false
        app_running = $null
        worker_running = $null
        app_exit_code = $null
    }
    if (-not $report.Contains('quit_attempts')) { $report.quit_attempts = @() }
    $report.quit_attempts += $attempt
    try {
        $target = Wait-For 'enabled PanWatch > Quit PanWatch menu on the foreground application window' {
            try {
                $window = Get-Window $App
                if ($null -eq $window) { return }
                $handle = [IntPtr]$window.Current.NativeWindowHandle
                $command = [PanWatchCandidateWindow]::FindQuitMenuCommand($handle, [uint32]$App.Id)
                if ($command -ne 0) { return @{ handle = $handle; command = $command } }
            } catch [Windows.Automation.ElementNotAvailableException] { }
        } -Seconds 45
        $attempt.menu_command_id = $target.command
        Require ([PanWatchCandidateWindow]::PostQuitMenuCommand($target.handle, [uint32]$App.Id, $target.command)) 'Could not queue the verified native Quit PanWatch menu command'
        $attempt.command_queued = $true
        [void](Wait-For 'native Quit PanWatch and owned worker shutdown' {
            $App.Refresh()
            $worker.Refresh()
            if ($App.HasExited -and $worker.HasExited) { $true }
        } -Seconds 45)
        Require ($App.ExitCode -eq 0) 'PanWatch normal quit returned a failure exit code'
    } finally {
        $App.Refresh()
        $worker.Refresh()
        $attempt.app_running = -not $App.HasExited
        $attempt.worker_running = -not $worker.HasExited
        if ($App.HasExited) { $attempt.app_exit_code = $App.ExitCode }
    }
}

function Write-Receipt([string]$Name, $Data) {
    $path = Join-Path $publish $Name
    $json = $Data | ConvertTo-Json -Depth 12
    [IO.File]::WriteAllText($path, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
}

function Send-Receipt([string[]]$Files, [string]$Archive, [string]$Prefix, [string]$Result) {
    $bundle = Join-Path $root $Archive
    Compress-Archive -Path $Files -DestinationPath $bundle
    $data = [IO.File]::ReadAllBytes($bundle)
    Require ($data.Length -le 8388608) 'Candidate evidence exceeds the 8 MiB serial transfer limit'
    Write-Frame "BUNDLE $run $($data.Length) $(Hash-File $bundle)" $Prefix
    for ($offset = 0; $offset -lt $data.Length; $offset += 3072) {
        $count = [Math]::Min(3072, $data.Length - $offset)
        $chunk = [Convert]::ToBase64String($data, $offset, $count)
        Write-Frame "CHUNK $run $([int]($offset / 3072)) $chunk" $Prefix
    }
    Write-Frame "FINAL $run $Result" $Prefix
}

function Publish-Receipt {
    Write-Receipt 'windows11-remote-candidate.json' $report
    if ($null -eq $serial -or -not $serial.IsOpen) { return }
    Send-Receipt (Join-Path $publish '*') 'candidate-evidence.zip' 'PANWATCH_CANDIDATE1' $report.result
}

try {
    if (-not $NoSerial) {
        $serial = [IO.Ports.SerialPort]::new('COM1', 115200, [IO.Ports.Parity]::None, 8, [IO.Ports.StopBits]::One)
        $serial.WriteTimeout = 20000
        $serial.Open()
        Write-Frame "START $run"
    }

    Stage 'interactive-windows'
    $session = (Get-Process -Id $PID).SessionId
    Require ($session -gt 0 -and [Environment]::UserInteractive) 'Run at the clean interactive QA guest logon'
    [void](Wait-For 'Windows Explorer' {
        Get-Process -Name explorer -ErrorAction SilentlyContinue | Where-Object SessionId -eq $session | Select-Object -First 1
    })
    & (Join-Path $PSScriptRoot 'windows-guest-check.ps1') -Output (Join-Path $publish 'windows-guest-check.json')
    $display = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').DisplayVersion
    Require ($display -eq '24H2') 'The guest is not Windows 11 24H2'
    $report.checks.windows_11_24h2_x64 = 'PASS'
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
public static class PanWatchCandidateWindow {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr handle, out uint process);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr handle, uint message, IntPtr w, IntPtr l);

    public static void PinSyntheticCloudLeaf(HttpWebRequest request, string expected) {
        if (request.RequestUri.Scheme != "https" || request.RequestUri.Host != "10.0.2.100" ||
            request.RequestUri.Port != 8443 || expected == null || expected.Length != 64) {
            throw new InvalidOperationException("Invalid synthetic QA HTTPS endpoint or certificate pin.");
        }
        request.ServerCertificateValidationCallback = (sender, certificate, chain, errors) => {
            if (certificate == null || (errors & ~SslPolicyErrors.RemoteCertificateChainErrors) != SslPolicyErrors.None)
                return false;
            using (var leaf = new X509Certificate2(certificate))
            using (var sha256 = SHA256.Create()) {
                var now = DateTime.UtcNow;
                return leaf.NotBefore.ToUniversalTime() <= now && now <= leaf.NotAfter.ToUniversalTime() &&
                    String.Equals(BitConverter.ToString(sha256.ComputeHash(leaf.RawData)).Replace("-", ""),
                        expected, StringComparison.OrdinalIgnoreCase);
            }
        };
    }

    private const uint ByPosition = 0x400;
    private const uint DisabledOrGrayed = 0x3;
    private const uint MenuCommand = 0x0111;

    [DllImport("user32.dll")] private static extern IntPtr GetMenu(IntPtr window);
    [DllImport("user32.dll")] private static extern int GetMenuItemCount(IntPtr menu);
    [DllImport("user32.dll")] private static extern IntPtr GetSubMenu(IntPtr menu, int position);
    [DllImport("user32.dll")] private static extern uint GetMenuItemID(IntPtr menu, int position);
    [DllImport("user32.dll")] private static extern uint GetMenuState(IntPtr menu, uint item, uint flags);
    [DllImport("user32.dll", EntryPoint = "GetMenuStringW", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int GetMenuString(IntPtr menu, uint item, StringBuilder label, int capacity, uint flags);

    private static string MenuLabel(IntPtr menu, int position) {
        var label = new StringBuilder(256);
        if (GetMenuString(menu, (uint)position, label, label.Capacity, ByPosition) == 0) return "";
        // Win32 menu text may contain both a mnemonic and a tab-separated accelerator.
        return label.ToString().Split('\t')[0].Replace("&", "").Trim();
    }

    private static bool IsOwnedForegroundWindow(IntPtr window, uint owner) {
        uint actualOwner;
        return window != IntPtr.Zero &&
               window == GetForegroundWindow() &&
               IsWindowVisible(window) &&
               GetWindowThreadProcessId(window, out actualOwner) != 0 &&
               actualOwner == owner;
    }

    public static uint FindQuitMenuCommand(IntPtr window, uint owner) {
        if (!IsOwnedForegroundWindow(window, owner)) return 0;
        IntPtr bar = GetMenu(window);
        if (bar == IntPtr.Zero) return 0;
        for (int top = 0; top < GetMenuItemCount(bar); top++) {
            if (MenuLabel(bar, top) != "PanWatch") continue;
            IntPtr menu = GetSubMenu(bar, top);
            if (menu == IntPtr.Zero) return 0;
            for (int row = 0; row < GetMenuItemCount(menu); row++) {
                string label = MenuLabel(menu, row);
                if (label != "Quit PanWatch" && label != "\u9000\u51fa PanWatch") continue;
                uint flags = GetMenuState(menu, (uint)row, ByPosition);
                uint id = GetMenuItemID(menu, row);
                if ((flags & DisabledOrGrayed) == 0 && id > 0 && id < 0xF000) return id;
                return 0;
            }
            return 0;
        }
        return 0;
    }

    public static bool PostQuitMenuCommand(IntPtr window, uint owner, uint commandId) {
        if (commandId == 0 || FindQuitMenuCommand(window, owner) != commandId) return false;
        // Menu invocation uses a zero high word and zero lParam. Muda resolves the low-word ID.
        return PostMessage(window, MenuCommand, new IntPtr((int)commandId), IntPtr.Zero);
    }
}
'@
    $script:shell = New-Object -ComObject WScript.Shell
    Remove-Item Env:PANWATCH_M0_SMOKE, Env:PANWATCH_M0_REMOTE_ORIGIN, Env:PANWATCH_DESKTOP_TEST_PROFILE -ErrorAction SilentlyContinue

    Stage 'install-and-verify-candidate'
    foreach ($name in @('launcher_name', 'backend_name')) {
        Require ($inputManifest.$name -match '^[a-zA-Z0-9._ -]+\.exe$') "Invalid manifest $name"
    }
    Require ($inputManifest.app_identifier -match '^[a-zA-Z0-9.-]+$') 'Invalid app identifier'
    $installer = Join-Path $PSScriptRoot 'PanWatch-candidate-setup.exe'
    Assert-File $installer $inputManifest.installer_sha256 'NSIS installer'
    $registryKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PanWatch'
    $install = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'PanWatch'))
    $userPrefix = [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\') + '\'
    $remoteProfile = Join-Path $env:LOCALAPPDATA $inputManifest.app_identifier
    Require ($install.StartsWith($userPrefix, [StringComparison]::OrdinalIgnoreCase)) 'Default installer location is outside the clean QA user profile'
    Require (-not (Test-Path -LiteralPath $registryKey)) 'PanWatch is already registered for the QA user'
    Require (-not (Test-Path -LiteralPath $install)) 'The default candidate install location is not clean'
    Require (-not (Test-Path -LiteralPath $remoteProfile)) 'The normal app profile is not clean'
    $setup = Start-Process -FilePath $installer -ArgumentList '/S' -PassThru -Wait
    Require ($setup.ExitCode -eq 0) 'Candidate NSIS installation failed'
    Require (Test-Path -LiteralPath $registryKey) 'NSIS did not register PanWatch for the current user'
    $registration = Get-ItemProperty -LiteralPath $registryKey
    Require ($registration.DisplayName -ceq 'PanWatch') 'Installed package is not registered as PanWatch'
    $registeredRaw = ([string]$registration.InstallLocation).Trim().Trim('"')
    Require ($registeredRaw -match '^[A-Za-z]:\\') 'Registered InstallLocation is not an absolute drive path'
    $registeredPath = [IO.Path]::GetFullPath($registeredRaw).TrimEnd('\')
    Require ([string]::Equals($registeredPath, $install, [StringComparison]::OrdinalIgnoreCase)) 'Registered InstallLocation differs from the default current-user PanWatch directory'
    $script:application = Join-Path $registeredPath $inputManifest.launcher_name
    $backendDir = Join-Path $registeredPath 'backend'
    $backend = Join-Path $backendDir $inputManifest.backend_name
    $internals = Join-Path $backendDir '_internal'
    $static = Join-Path $internals 'static'
    $identityPath = Join-Path $registeredPath 'identity.json'
    foreach ($itemPath in @($registeredPath, $application, $backendDir, $backend, $internals, $static, $identityPath)) {
        Require (Test-Path -LiteralPath $itemPath) 'A required registered PanWatch resource was not installed'
        $item = Get-Item -LiteralPath $itemPath -Force
        Require (-not ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) 'A registered PanWatch resource redirects outside its expected path'
    }
    $report.installation = [ordered]@{
        mode = 'current-user-nsis-default'
        registry = 'HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\PanWatch'
        location = 'LocalAppData\PanWatch'
        clean_before_install = $true
        exact_registered_path = $true
        no_resource_redirects = $true
    }
    Assert-X64Pe $script:application
    Assert-X64Pe $backend
    $report.launcher_sha256 = Hash-File $script:application
    if ($inputManifest.launcher_sha256) {
        Require ($report.launcher_sha256 -ceq $inputManifest.launcher_sha256) 'Installed launcher SHA-256 differs from build evidence'
    }
    $report.backend_sha256 = Hash-File $backend
    if ($inputManifest.backend_sha256) {
        Require ($report.backend_sha256 -ceq $inputManifest.backend_sha256) 'Installed backend SHA-256 differs from build evidence'
    }
    $identity = Get-Content -LiteralPath $identityPath -Encoding UTF8 -Raw | ConvertFrom-Json
    foreach ($name in @('source_commit','version','candidate','frontend_sha256','capability_contract_sha256')) {
        Require ([string]$identity.$name -ceq [string]$inputManifest.$name) "Installed identity does not match candidate manifest $name"
    }
    $front = Get-FrontendHash $static
    Require ($front.sha256 -ceq $inputManifest.frontend_sha256) 'Installed frontend fails canonical all-file SHA-256'
    $script:indexSha = Hash-File (Join-Path $static 'index.html')
    $report.identity = $identity | Select-Object source_commit,version,candidate,frontend_sha256,capability_contract_sha256
    $report.frontend_files = $front.files
    $report.checks.exact_nsis_and_resources = 'PASS'

    $remoteUser = 'qa-remote'
    $remotePassword = [Guid]::NewGuid().ToString('N')
    $remoteAccount = "QA Windows Remote $($run.Substring(0, 8))"

    Stage 'remote-normal-chooser'
    Assert-File (Join-Path $PSScriptRoot 'qa-ca.pem') $inputManifest.remote_ca_sha256 'One-run test CA'
    $uri = [Uri]$inputManifest.remote_origin
    Require ($uri.Scheme -ceq 'https' -and $uri.Host -ceq '10.0.2.100' -and $uri.Port -eq 8443 -and
        -not $uri.UserInfo -and $uri.AbsolutePath -eq '/' -and -not $uri.Query -and -not $uri.Fragment) 'Remote fixture must be the restricted QEMU forwarding address'
    $env:SSL_CERT_FILE = Join-Path $PSScriptRoot 'qa-ca.pem'
    $d14Control = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'd14-private.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    Require ($d14Control.run -ceq $run -and $d14Control.control_key -cmatch '^[a-f0-9]{48}$') 'Unexpected cloud scheduling control material'
    $remote = Launch-App
    Choose-Remote $remote
    $remoteWorkspace = Get-Workspace $remoteProfile 'remote'
    Assert-RemoteProfile $remoteProfile $remoteWorkspace
    $report.checks.normal_remote_chooser = 'PASS'

    Stage 'remote-real-https-onboarding'
    Setup-Login $remote $remoteUser $remotePassword
    $report.loopback = Assert-Loopback $remoteWorkspace
    $report.checks.local_assets_and_loopback_origin_guards = 'PASS'
    Assert-Watchlist $remote
    Add-Account $remote $remoteAccount
    Assert-RemoteProfile $remoteProfile $remoteWorkspace
    $worker = Wait-For 'owned packaged HTTPS gateway after saving a remote account' { Get-Worker $remote }
    Require ([string]::Equals($worker.ExecutablePath, $backend, [StringComparison]::OrdinalIgnoreCase)) 'Remote gateway is not the exact installed executable'
    $report.remote_account = $remoteAccount
    $report.checks.real_https_setup_and_account_write = 'PASS'
    Stage 'remote-create-authenticated-cloud-rule'
    $login = Invoke-CloudJson '/api/auth/login' 'POST' @{ username = $remoteUser; password = $remotePassword }
    Require ($login.success -and $login.data.token) 'The cloud did not issue a real authenticated session'
    $token = $login.data.token
    $stockList = Invoke-CloudJson '/api/stocks' -Token $token
    Require ($stockList.success) 'Cloud stock list unavailable'
    $stock = @($stockList.data | Where-Object { $_.symbol -eq '600987' -and $_.market -eq 'CN' })
    if ($stock.Count -eq 0) {
        $added = Invoke-CloudJson '/api/stocks' 'POST' @{ symbol = '600987'; name = 'D14 synthetic test'; market = 'CN' } $token
        Require ($added.success -and $added.data.id) 'Could not create the synthetic cloud stock'
        $stock = @($added.data)
    }
    Require ($stock.Count -eq 1) 'Expected one synthetic stock for the scheduled task'
    $ruleName = "QA RC9 Cloud alert $($run.Substring(0, 8))"
    $rule = Invoke-CloudJson '/api/price-alerts' 'POST' @{
        stock_id = [int]$stock[0].id
        name = $ruleName
        market_hours_mode = 'always'
        repeat_mode = 'once'
        notify_channel_ids = @()
        condition_group = @{ items = @(@{ type = 'price'; op = '>='; value = 40 }) }
    } $token
    Require ($rule.success -and $rule.data.id) 'The authenticated cloud price-alert POST did not succeed'
    $ruleId = [int]$rule.data.id
    $report.checks.authenticated_cloud_rule_before_exit = 'PASS'
    Stage 'remote-native-menu-quit-first'
    Quit-Normally $remote $worker.ProcessId
    Stage 'remote-cloud-scheduled-scans-with-no-desktop'
    $exit = $report.quit_attempts[0]
    $arm = Invoke-CloudJson '/__qa_d14/arm' 'POST' @{
        run = $run; rule_id = $ruleId
        app_pid = $exit.app_pid; worker_pid = $exit.worker_pid; app_exit_code = $exit.app_exit_code
        app_running = $exit.app_running; worker_running = $exit.worker_running
    } -Control $d14Control.control_key
    Require ($arm.armed) 'The cloud rejected scheduling after normal desktop exit'
    $completion = Wait-For 'three cloud scans and one notice while the desktop remains exited' {
        $status = Invoke-CloudJson '/__qa_d14/state' -Control $d14Control.control_key
        if ($status.ready) { return $status }
    } -Seconds 45
    Require ($completion.scans.Count -eq 3 -and $completion.state_after_scans.hit_ids.Count -eq 1 -and
        $completion.state_after_scans.notices.Count -eq 1 -and $completion.state_after_scans.rule_id -eq $ruleId) 'The cloud scheduler did not create exactly one result'
    $noticeId = [int]$completion.state_after_scans.notices[0].id
    $report.d14 = [ordered]@{ rule_id = $ruleId; notification_id = $noticeId; native_inbox_read = $false }
    $report.checks.three_cloud_scans_and_one_notice_after_native_quit = 'PASS'

    Stage 'remote-restart-readback'
    $remote = Launch-App
    Open-Portfolio $remote $remoteUser $remotePassword
    [void](Wait-Control $remote ('^' + [Regex]::Escape($remoteAccount) + '$'))
    $reopened = Get-Workspace $remoteProfile 'remote'
    Require ($reopened.id -ceq $remoteWorkspace.id -and $reopened.port -eq $remoteWorkspace.port) 'Restart changed the remembered remote workspace or port'
    Assert-RemoteProfile $remoteProfile $reopened
    Capture-Window $remote 'remote-account-window.png'
    $restartedWorker = Wait-For 'owned packaged HTTPS gateway after remote restart' { Get-Worker $remote }
    Require ($restartedWorker.ProcessId -ne $worker.ProcessId -and
        [string]::Equals($restartedWorker.ExecutablePath, $backend, [StringComparison]::OrdinalIgnoreCase)) 'A different installed gateway process did not start'
    $report.checks.remote_restart_account_readback = 'PASS'
    Stage 'remote-native-notification-inbox'
    Activate (Wait-Control $remote '^Notifications: \d+ unread$' 'Button')
    [void](Wait-Control $remote ([Regex]::Escape($ruleName)) 'Button')
    Capture-Window $remote 'remote-notification-window.png'
    $report.d14.native_inbox_read = $true
    $report.checks.native_inbox_reads_same_notice_after_reopen = 'PASS'
    Stage 'remote-native-menu-quit-after-restart'
    Quit-Normally $remote $restartedWorker.ProcessId
    Assert-RemoteProfile $remoteProfile $reopened
    $report.checks.remote_no_local_business_data = 'PASS'
    $report.checks.native_app_and_gateway_quit_after_both_starts = 'PASS'
    $report.result = 'PASS'
    Stage 'complete'
} catch {
    # Only authored validation messages and exception type. Never serialize credentials, request headers, or raw logs.
    $report.failure = $_.Exception.GetType().Name
    if ($_.Exception -is [TimeoutException] -or $_.Exception.Message.StartsWith('QA assertion: ')) {
        $report.failure_detail = $_.Exception.Message
    }
    $report.failure_line = $_.InvocationInfo.ScriptLineNumber
    Write-Warning "Candidate QA stopped in $($report.stage): $($report.failure) at line $($report.failure_line)"
} finally {
    try { Publish-Receipt }
    finally { if ($null -ne $serial) { $serial.Dispose() } }
}

if ($report.result -ne 'PASS') { exit 1 }
