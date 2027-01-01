param([string]$Executable, [string]$Output)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing, System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class DialogControlWindow {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr handle, uint command);
    [DllImport("user32.dll", EntryPoint = "GetWindowTextW", CharSet = CharSet.Unicode, ExactSpelling = true)]
    public static extern int GetWindowText(IntPtr handle, StringBuilder title, int length);
}
'@

function Find-Control($Window, [string]$Pattern, [string]$Type) {
    $condition = if ($Type) {
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,
            [Windows.Automation.ControlType]::$Type)
    } else { [Windows.Automation.Condition]::TrueCondition }
    $Window.FindAll([Windows.Automation.TreeScope]::Descendants, $condition) |
        Where-Object { -not $_.Current.IsOffscreen -and $_.Current.IsEnabled -and
            ($_.Current.Name -match $Pattern -or $_.Current.AutomationId -match $Pattern) } |
        Select-Object -First 1
}
function Find-DefaultFileEdit($Window) {
    foreach ($edit in $Window.FindAll([Windows.Automation.TreeScope]::Descendants,
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,
            [Windows.Automation.ControlType]::Edit))) {
        if ($edit.Current.IsOffscreen -or -not $edit.Current.IsEnabled) { continue }
        $value = $null
        if ($edit.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$value) -and
            $value.Current.Value -ceq 'PanWatch-backup.zip') { return $edit }
    }
}

function Capture-Picker($Window, [string]$Mode) {
    $raw = $Window.Current.BoundingRectangle
    $bounds = [Drawing.Rectangle]::new([int]$raw.X, [int]$raw.Y, [int]$raw.Width, [int]$raw.Height)
    $desktop = [Windows.Forms.SystemInformation]::VirtualScreen
    if (-not $desktop.Contains($bounds) -or $bounds.Width -lt 300 -or $bounds.Height -lt 250 -or
        $bounds.Width -gt 1600 -or $bounds.Height -gt 1200) { return $false }
    $bitmap = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        try { $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size) }
        finally { $graphics.Dispose() }
        $png = [IO.Path]::ChangeExtension($Output, "$Mode.png")
        $bitmap.Save($png, [Drawing.Imaging.ImageFormat]::Png)
        return $true
    } catch [System.ComponentModel.Win32Exception] { return $false }
    finally { $bitmap.Dispose() }
}

function Observe-Picker([string]$Mode) {
    $app = Start-Process -FilePath $Executable -ArgumentList $Mode -PassThru
    $facts = [ordered]@{
        mode = $Mode; same_pid_top_level_count = 0; observed_dialog_class = $false
        exact_win32_expected_title_in_app_pid = $false; expected_uia_title = $false
        expected_dialog_foreground = $false; expected_dialog_has_owner_hwnd = $false
        exact_save_button = $false; native_filename_selector = $false
        edit_with_expected_default_name = $false; baseline_strict_selector = $false
        scoped_capture = $false; cancelled = $false; process_exited = $false
    }
    $condition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ProcessIdProperty, $app.Id)
    $deadline = [DateTime]::UtcNow.AddSeconds(26)
    do {
        $windows = @([Windows.Automation.AutomationElement]::RootElement.FindAll(
            [Windows.Automation.TreeScope]::Children, $condition))
        $facts.same_pid_top_level_count = [Math]::Max($facts.same_pid_top_level_count, $windows.Count)
        foreach ($window in $windows) {
            try {
                $isDialog = $window.Current.ClassName -eq '#32770'
                $facts.observed_dialog_class = $facts.observed_dialog_class -or $isDialog
                $handle = [IntPtr]$window.Current.NativeWindowHandle
                if ($handle -eq [IntPtr]::Zero) { continue }
                $expected = $window.Current.Name -ceq 'Export PanWatch backup'
                if (-not $expected -and -not $isDialog) { continue }
                $caption = [Text.StringBuilder]::new(128)
                [void][DialogControlWindow]::GetWindowText($handle, $caption, $caption.Capacity)
                $facts.exact_win32_expected_title_in_app_pid = $facts.exact_win32_expected_title_in_app_pid -or
                    ($caption.ToString() -ceq 'Export PanWatch backup')
                $facts.expected_uia_title = $facts.expected_uia_title -or $expected
                $foreground = [DialogControlWindow]::GetForegroundWindow() -eq $handle
                $facts.expected_dialog_foreground = $facts.expected_dialog_foreground -or ($expected -and $foreground)
                $facts.expected_dialog_has_owner_hwnd = $facts.expected_dialog_has_owner_hwnd -or
                    ($expected -and [DialogControlWindow]::GetWindow($handle, 4) -ne [IntPtr]::Zero)
                $save = Find-Control $window '^Save$' 'Button'
                $facts.exact_save_button = $facts.exact_save_button -or ($null -ne $save)
                $name = Find-Control $window '^(File name:?|1148)$' 'Edit'
                if ($null -eq $name) {
                    $hostControl = Find-Control $window '^FileNameControlHost$' ''
                    if ($null -eq $hostControl) {
                        $hostControl = Find-Control $window '^(File name:?|1148)$' 'ComboBox'
                    }
                    if ($null -ne $hostControl) { $name = Find-Control $hostControl '.*' 'Edit' }
                }
                $default = Find-DefaultFileEdit $window
                $facts.native_filename_selector = $facts.native_filename_selector -or ($null -ne $name)
                $facts.edit_with_expected_default_name = $facts.edit_with_expected_default_name -or ($null -ne $default)
                $facts.baseline_strict_selector = $facts.baseline_strict_selector -or
                    ($expected -and $foreground -and $null -ne $save -and $null -ne $name)
                if ($expected -and $foreground -and -not $facts.scoped_capture) {
                    $facts.scoped_capture = Capture-Picker $window $Mode
                }
                $cancel = Find-Control $window '^Cancel$' 'Button'
                if (($expected -or $isDialog) -and $null -ne $cancel -and ($null -ne $name -or $null -ne $default)) {
                    $invoke = $null
                    if ($cancel.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$invoke)) {
                        $invoke.Invoke()
                        $facts.cancelled = $true
                    }
                }
            } catch [Windows.Automation.ElementNotAvailableException] { }
        }
        $app.Refresh()
        if ($app.HasExited -or $facts.cancelled) { break }
        Start-Sleep -Milliseconds 400
    } while ([DateTime]::UtcNow -lt $deadline)
    $facts.process_exited = $app.WaitForExit(20000)
    return $facts
}

$receipt = [ordered]@{
    user_interactive = [Environment]::UserInteractive
    current_session = (Get-Process -Id $PID).SessionId
    host_os = [Environment]::OSVersion.Version.ToString()
    rfd = '0.18.0'
    modes = @()
}
try {
    foreach ($mode in @('parentless', 'parented')) {
        $receipt.modes += Observe-Picker $mode
    }
} finally {
    $receipt | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Output -Encoding UTF8
}
