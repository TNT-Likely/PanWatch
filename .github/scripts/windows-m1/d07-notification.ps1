function Get-D07Cursor([string]$Path) {
    try {
        if (Test-Path -LiteralPath $Path -PathType Leaf) {
            $value = (Get-Content -LiteralPath $Path -Raw).Trim()
            if ($value -match '^\d{1,19}$') { return [long]$value }
        }
    } catch [IO.IOException] {}
    return -1
}

function Get-D07DndToggle {
    $rootElement = [Windows.Automation.AutomationElement]::RootElement
    $nameProperty = [Windows.Automation.AutomationElement]::NameProperty
    $name = [Windows.Automation.PropertyCondition]::new($nameProperty, 'Do not disturb')
    $settingsIds = @(Get-Process -Name SystemSettings -ErrorAction SilentlyContinue | ForEach-Object Id)
    foreach ($settings in $rootElement.FindAll([Windows.Automation.TreeScope]::Children,
            [Windows.Automation.Condition]::TrueCondition)) {
        if ($settings.Current.IsOffscreen -or ($settings.Current.ProcessId -notin $settingsIds -and
                $settings.Current.Name -cne 'Settings')) { continue }
        foreach ($entry in $settings.FindAll([Windows.Automation.TreeScope]::Descendants, $name)) {
            $toggle = $null
            if ($entry.Current.IsEnabled -and -not $entry.Current.IsOffscreen -and
                    $entry.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$toggle)) {
                return [pscustomobject]@{ Toggle = $toggle; Window = $settings }
            }
        }
    }
}

function Disable-D07DoNotDisturb {
    Stage 'd07-verify-do-not-disturb-off'
    Start-Process 'ms-settings:notifications'
    $setting = Wait-For 'the Windows Notifications Do not disturb toggle' { Get-D07DndToggle } 18
    if ($setting.Toggle.Current.ToggleState -eq [Windows.Automation.ToggleState]::On) {
        $setting.Toggle.Toggle()
    }
    $confirmed = Wait-For 'the Windows Notifications Do not disturb toggle to read Off' {
        $current = Get-D07DndToggle
        if ($null -ne $current -and $current.Toggle.Current.ToggleState -eq [Windows.Automation.ToggleState]::Off) {
            $current
        }
    } 8
    $window = $null
    if ($confirmed.Window.TryGetCurrentPattern([Windows.Automation.WindowPattern]::Pattern, [ref]$window)) {
        $window.Close()
    }
    Stage 'd07-do-not-disturb-off'
}

function Open-D07Inbox([Diagnostics.Process]$App) {
    Activate (Wait-Control $App '^Notifications: \d+ unread$' 'Button')
}

function Invoke-D07Notification([Diagnostics.Process]$App, [int]$GatewayId, [string]$Profile, $Workspace) {
    Stage 'd07-native-baseline'
    $title = "PanWatch QA D07 $($run.Substring(0, 8))"
    $cursor = Join-Path $Profile "workspaces\$($Workspace.id)\notifications.cursor"
    $report.d07 = [ordered]@{
        title = $title; baseline = 0; window_hidden_with_gateway = $false
        start_menu_aumid = $false; toast_tap_raises_window = $false
        do_not_disturb_off = $true; notification_id = -1; in_app_target = $false; read_after_restart = $false
    }
    try {
        $report.d07.start_menu_aumid = [bool](Get-StartApps |
            Where-Object { $_.AppID -ceq $inputManifest.app_identifier } | Select-Object -First 1)
    } catch {}
    [void](Wait-For 'empty authenticated native inbox cursor' {
        if ((Get-D07Cursor $cursor) -eq 0) { $true }
    })
    $window = Wait-For 'visible workspace before D07 normal close' { Get-Window $App }
    $handle = [IntPtr]$window.Current.NativeWindowHandle
    Require ([PanWatchCandidateWindow]::PostMessage($handle, 0x10, [IntPtr]::Zero, [IntPtr]::Zero)) 'D07 close was not delivered'
    [void](Wait-For 'hidden desktop window with its gateway still alive' {
        $App.Refresh()
        if ($App.HasExited) { throw 'Installed app exited instead of hiding for D07' }
        if (-not [PanWatchCandidateWindow]::IsWindowVisible($handle) -and
                (Get-Process -Id $GatewayId -ErrorAction SilentlyContinue)) { $true }
    })
    $report.d07.window_hidden_with_gateway = $true
    Stage 'd07-live-banner-await-tap'
    # The isolated QMP driver recognizes and taps the title on the live guest display.
    # Do not open Notification Center or activate PanWatch while observing the click.
    [void](Wait-For 'the original PanWatch window to return after the live banner click' {
        $App.Refresh()
        if ($App.HasExited) { throw 'Installed app exited before the live banner click' }
        $foreground = [PanWatchCandidateWindow]::GetForegroundWindow()
        if ($foreground -eq $handle -and [PanWatchCandidateWindow]::IsWindowVisible($handle)) {
            [uint32]$owner = 0
            [void][PanWatchCandidateWindow]::GetWindowThreadProcessId($foreground, [ref]$owner)
            if ($owner -eq $App.Id) { $true }
        }
    } 55)
    $report.d07.toast_tap_raises_window = $true
    Stage 'd07-live-banner-tap-restored'
    Stage 'd07-in-app-target'
    $noticeId = Wait-For 'advanced authenticated native inbox cursor' {
        $value = Get-D07Cursor $cursor
        if ($value -gt 0) { $value }
    }
    $report.d07.notification_id = $noticeId
    Activate (Wait-Control $App '^Notifications: 1 unread$' 'Button')
    Activate (Wait-Control $App ([Regex]::Escape($title)) 'Button')
    [void](Wait-Control $App '^Price alert hit$')
    $report.d07.in_app_target = $true
    [Windows.Forms.SendKeys]::SendWait('{ESC}')
    [void](Wait-Control $App '^Notifications: 0 unread$' 'Button')
}

function Confirm-D07ReadAfterRestart([Diagnostics.Process]$App) {
    Stage 'd07-in-app-read-after-restart'
    [void](Wait-Control $App '^Notifications: 0 unread$' 'Button')
    Open-D07Inbox $App
    Activate (Wait-Control $App '^View all notifications$' 'Button')
    [void](Wait-Control $App '^Notification center$')
    [void](Wait-Control $App ([Regex]::Escape($report.d07.title)))
    $report.d07.read_after_restart = $true
    [Windows.Forms.SendKeys]::SendWait('{ESC}')
}
