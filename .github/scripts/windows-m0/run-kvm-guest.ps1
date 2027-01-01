# Windows PowerShell 5.1. Run at interactive first logon in a disposable LTSC VM.
[CmdletBinding()]
param(
    [string]$OutputRoot = (Join-Path $env:LOCALAPPDATA 'PanWatch-M0-KVM'),
    [int]$DesktopSeconds = 150,
    [int]$StartupSeconds = 240,
    [int]$NativeSeconds = 900,
    [switch]$NoSerial,
    [switch]$RemoteOnly
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$installerSha = '3794c804fea0047009dc277a6adf387cbb0e5b7a0f6938ad5460e6ed5c7f9fff'
$frontendSha = '10e9c8a8446b1a151d6071d2aaa853385a744912552f5b6e183515a1375e197e'
$sourceCommit = '7c6f9e3e63a53e3970c9d3d9217b7825a2dd62f8'
$runId = [Guid]::NewGuid().ToString('N')
$root = (New-Item -ItemType Directory -Path (Join-Path $OutputRoot $runId) -Force).FullName
$nativeRoot = Join-Path $root 'm0'
$reportRoot = (New-Item -ItemType Directory -Path (Join-Path $root 'publish')).FullName
$bundle = Join-Path $root 'evidence.zip'
$serial = $null
$role = if ($RemoteOnly) { 'windows11-x64-kvm-remote-only' } else { 'windows11-x64-kvm' }
$report = [ordered]@{
    verification_role = $role
    result = 'FAIL'
    stage = 'begin'
    run = $runId
    source_commit = $sourceCommit
    frontend_sha256 = $frontendSha
    installer_sha256 = $installerSha
}

function Require([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Write-Json([string]$Path, $Object) {
    $json = $Object | ConvertTo-Json -Depth 12
    [IO.File]::WriteAllText($Path, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
}

function Write-Frame([string]$Text) {
    if ($null -ne $serial) { $serial.WriteLine("PANWATCH_KVM1 $Text") }
}

function Start-Stage([string]$Stage) {
    $report.stage = $Stage
    Write-Host "PanWatch KVM M0: $Stage"
    Write-Frame "STAGE $runId $Stage"
}

function Get-Children([int]$ProcessId) {
    return @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $ProcessId")
}

function Focus-InstalledWindow([Diagnostics.Process]$App) {
    $App.Refresh()
    if ($App.HasExited -or $App.MainWindowHandle -eq [IntPtr]::Zero) { return }
    $foreground = [PanWatchKvmWindow]::GetForegroundWindow()
    if ($foreground -eq $App.MainWindowHandle) { return }
    [uint32]$owner = 0
    [void][PanWatchKvmWindow]::GetWindowThreadProcessId($foreground, [ref]$owner)
    $frontProcess = Get-Process -Id $owner -ErrorAction SilentlyContinue
    if ($frontProcess.ProcessName -in @('StartMenuExperienceHost', 'SearchHost')) {
        $desktopShell.SendKeys('{ESC}')
    }
    [void]$desktopShell.AppActivate($App.Id)
}

function Get-WindowObservation([Diagnostics.Process]$App) {
    $App.Refresh()
    if ($App.HasExited -or $App.MainWindowHandle -eq [IntPtr]::Zero) { return $null }
    $handle = $App.MainWindowHandle
    if (-not [PanWatchKvmWindow]::IsWindowVisible($handle)) { return $null }
    $foreground = [PanWatchKvmWindow]::GetForegroundWindow()
    if ($foreground -ne $handle) { return $null }

    $element = [Windows.Automation.AutomationElement]::FromHandle($handle)
    $documentCondition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ControlTypeProperty,
        [Windows.Automation.ControlType]::Document
    )
    $document = $element.FindFirst([Windows.Automation.TreeScope]::Descendants, $documentCondition)
    if ($null -eq $document) { return $null }
    $editCondition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ControlTypeProperty,
        [Windows.Automation.ControlType]::Edit
    )
    $edits = @(
        $document.FindAll([Windows.Automation.TreeScope]::Descendants, $editCondition) |
            Where-Object { -not $_.Current.IsOffscreen -and $_.Current.IsEnabled }
    )
    if ($edits.Count -lt 2) { return $null }
    $buttonCondition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ControlTypeProperty,
        [Windows.Automation.ControlType]::Button
    )
    $buttons = @(
        $document.FindAll([Windows.Automation.TreeScope]::Descendants, $buttonCondition) |
            Where-Object { -not $_.Current.IsOffscreen -and $_.Current.IsEnabled }
    )
    if ($buttons.Count -lt 1) { return $null }

    $children = Get-Children $App.Id
    $webviews = @(
        $children | Where-Object Name -eq 'msedgewebview2.exe'
        foreach ($child in $children) {
            if ($child.Name -ne 'msedgewebview2.exe') {
                Get-Children ([int]$child.ProcessId) | Where-Object Name -eq 'msedgewebview2.exe'
            }
        }
    )
    if ($webviews.Count -eq 0) { return $null }

    $bounds = [PanWatchKvmWindow+RECT]::new()
    if (-not [PanWatchKvmWindow]::GetWindowRect($handle, [ref]$bounds)) { return $null }
    $window = [Drawing.Rectangle]::FromLTRB($bounds.Left, $bounds.Top, $bounds.Right, $bounds.Bottom)
    $screen = [Windows.Forms.Screen]::FromHandle($handle).Bounds
    $visible = [Drawing.Rectangle]::Intersect($window, $screen)
    if ($visible.Width -lt 300 -or $visible.Height -lt 300) { return $null }

    return [ordered]@{
        title = $App.MainWindowTitle
        pid = $App.Id
        visible_webview2 = $true
        document = $document.Current.Name
        visible_edit_controls = $edits.Count
        visible_button_controls = $buttons.Count
        window = [ordered]@{ x = $window.X; y = $window.Y; width = $window.Width; height = $window.Height }
        screen = [ordered]@{ width = $screen.Width; height = $screen.Height }
        crop = $visible
        webview_process_count = $webviews.Count
    }
}

function Save-WindowPng($Observation, [string]$Path) {
    $area = $Observation.crop
    $bitmap = [Drawing.Bitmap]::new($area.Width, $area.Height)
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        try {
            $graphics.CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size)
        } finally { $graphics.Dispose() }
        $bitmap.Save($Path, [Drawing.Imaging.ImageFormat]::Png)
    } finally { $bitmap.Dispose() }
}

try {
    if (-not $NoSerial) {
        $serial = [IO.Ports.SerialPort]::new('COM1', 115200, [IO.Ports.Parity]::None, 8, [IO.Ports.StopBits]::One)
        $serial.NewLine = "`r`n"
        $serial.WriteTimeout = 20000
        $serial.Open()
        Write-Frame "START $runId"
    }

    Start-Stage 'interactive-desktop'
    $session = (Get-Process -Id $PID).SessionId
    Require ($session -gt 0 -and [Environment]::UserInteractive) 'Use the interactive QA logon session, not a system setup session'
    $deadline = [DateTime]::UtcNow.AddSeconds($DesktopSeconds)
    do {
        $shell = @(Get-Process -Name explorer -ErrorAction SilentlyContinue | Where-Object SessionId -eq $session)
        if ($shell.Count -gt 0) { break }
        Start-Sleep -Seconds 2
    } while ([DateTime]::UtcNow -lt $deadline)
    Require ($shell.Count -gt 0) 'The Windows Explorer interactive desktop did not start'
    $report.interactive_desktop = $true

    Start-Stage 'windows-identity'
    $installer = Join-Path $PSScriptRoot 'PanWatch-M0-setup.exe'
    Require ((Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant() -eq $installerSha) 'Installer SHA-256 differs from the pinned M0 input'
    $identityPath = Join-Path $reportRoot 'windows-guest-check.json'
    & (Join-Path $PSScriptRoot 'windows-guest-check.ps1') -Output $identityPath
    $guest = Get-Content -Raw -Encoding UTF8 -LiteralPath $identityPath | ConvertFrom-Json
    $version = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    Require ($guest.accepted -and $guest.tpm_ready -and $guest.build -eq '26100' -and $version.DisplayVersion -eq '24H2') 'Expected AMD64 Windows 11 24H2 client build 26100 with ready TPM 2.0 and Secure Boot'
    Require ($version.EditionID -in @('EnterpriseS', 'EnterpriseSEval')) 'Expected Windows 11 Enterprise LTSC 2024 edition'
    $report.display_version = $version.DisplayVersion
    $report.edition = $version.EditionID

    $remoteProbe = Join-Path $PSScriptRoot 'probe-remote-shell.ps1'
    if ($RemoteOnly) {
        Require (Test-Path -LiteralPath $remoteProbe -PathType Leaf) 'Targeted remote probe missing from QA media'
        Start-Stage 'remote-only-clean-install'
    } else {
        Start-Stage 'install-native-api'
    }
    $installOptions = @{
        Installer = $installer; InstallerSha256 = $installerSha; SourceCommit = $sourceCommit
        FrontendSha256 = $frontendSha; EvidenceDir = $nativeRoot
        StartupSeconds = $StartupSeconds; NativeSeconds = $NativeSeconds
    }
    if ($RemoteOnly) { $installOptions.InstallAndLaunchOnly = $true }
    & (Join-Path $PSScriptRoot 'run-panwatch-m0.ps1') @installOptions
    $smoke = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $nativeRoot 'windows-m0-result.json') | ConvertFrom-Json
    Require ($smoke.verification_role -eq $role) 'Installer and wrapper roles disagree'
    if ($RemoteOnly) {
        Require ($smoke.result -eq 'PASS_INSTALL_AND_LAUNCH' -and $smoke.http_restart -eq 'NOT_RUN') 'Targeted installation proof did not pass'
        $report.installed_native_and_api = 'NOT_RUN'
    } else {
        Require ($smoke.result -eq 'PASS_AUTOMATION' -and $smoke.http_restart -eq 'PASS') 'Installed native/API smoke did not pass'
        $report.installed_native_and_api = $true
    }

    Start-Stage 'installed-webview2'
    Add-Type -AssemblyName System.Drawing, System.Windows.Forms, UIAutomationClient, UIAutomationTypes
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class PanWatchKvmWindow {
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
}
'@
    $desktopShell = New-Object -ComObject WScript.Shell
    $installed = Join-Path $env:LOCALAPPDATA ('Programs\PanWatch M0 {0}\panwatch-m0.exe' -f $installerSha.Substring(0, 8))
    $app = Get-Process -Id $smoke.gui_pid
    Require ($app.Path -eq $installed -and $app.SessionId -eq $session) 'Unexpected GUI process identity'

    $observation = $null
    $deadline = [DateTime]::UtcNow.AddSeconds($DesktopSeconds)
    do {
        Require (-not $app.HasExited) 'The installed launcher exited before WebView2 rendered'
        Focus-InstalledWindow $app
        try { $observation = Get-WindowObservation $app }
        catch [Windows.Automation.ElementNotAvailableException] {}
        if ($null -ne $observation) { break }
        Start-Sleep -Seconds 2
    } while ([DateTime]::UtcNow -lt $deadline)
    Require ($null -ne $observation) 'Could not observe a visible and foreground PanWatch WebView2 document with first-run form controls'

    $capture = Join-Path $reportRoot 'local-window.png'
    Save-WindowPng $observation $capture
    [void]$observation.Remove('crop')
    $observation.screenshot_sha256 = (Get-FileHash -LiteralPath $capture -Algorithm SHA256).Hash.ToLowerInvariant()
    $report.local_gui = $observation
    $sidecars = @(Get-Children $app.Id | Where-Object Name -eq 'panwatch-m0.exe')
    Require ($sidecars.Count -eq 1) 'Expected one packaged PanWatch sidecar owned by this startup'
    Require ($app.CloseMainWindow() -and $app.WaitForExit(30000)) 'Normal close did not exit the tested desktop process'
    Require ($null -eq (Get-Process -Id $sidecars[0].ProcessId -ErrorAction SilentlyContinue)) 'The owned sidecar remained running after desktop exit'
    $report.desktop_and_sidecar_exited = $true
    $report.scope = if ($RemoteOnly) {
        'Targeted Windows M0 remote HTTPS and installed UI; native dependency and local API probes not rerun'
    } else {
        'M0 installed x64 client: native dependency checks, local API persistence, visible first-run UI, clean exit'
    }
    $report.remote_https = 'NOT_RUN'
    if (Test-Path -LiteralPath $remoteProbe -PathType Leaf) {
        $report.remote_https = & $remoteProbe -Launcher $installed -ReceiptDir $reportRoot -Baseline $sourceCommit -VerificationRole $role
        Require ($report.remote_https -eq 'PASS') 'Remote HTTPS evidence is incomplete'
    }
    $report.stage = 'verified'
    $report.result = 'PASS'
} catch {
    $report.error = $_.Exception.Message
    Write-Warning $report.error
} finally {
    $files = @{
        'windows-m0-result.json' = (Join-Path $nativeRoot 'windows-m0-result.json')
        'native-probe.json' = (Join-Path $nativeRoot 'native\native-probe.json')
    }
    foreach ($name in $files.Keys) {
        if (Test-Path -LiteralPath $files[$name] -PathType Leaf) {
            Copy-Item -LiteralPath $files[$name] -Destination (Join-Path $reportRoot $name)
        }
    }
    Write-Json (Join-Path $reportRoot 'windows-kvm-result.json') $report
    Compress-Archive -Path (Join-Path $reportRoot '*') -DestinationPath $bundle
    try {
        if ($null -ne $serial -and $serial.IsOpen) {
            $data = [IO.File]::ReadAllBytes($bundle)
            Require ($data.Length -le 8388608) 'Evidence bundle exceeds the serial transfer limit'
            $digest = (Get-FileHash -LiteralPath $bundle -Algorithm SHA256).Hash.ToLowerInvariant()
            Write-Frame "BUNDLE $runId $($data.Length) $digest"
            for ($offset = 0; $offset -lt $data.Length; $offset += 3072) {
                $count = [Math]::Min(3072, $data.Length - $offset)
                $chunk = [Convert]::ToBase64String($data, $offset, $count)
                $sequence = [int]($offset / 3072)
                Write-Frame "CHUNK $runId $sequence $chunk"
            }
            Write-Frame "FINAL $runId $($report.result)"
        }
    } finally {
        if ($null -ne $serial) { $serial.Dispose() }
    }
    Write-Host "PanWatch KVM M0: $($report.result), evidence $bundle"
}
if ($report.result -ne 'PASS') { exit 1 }
