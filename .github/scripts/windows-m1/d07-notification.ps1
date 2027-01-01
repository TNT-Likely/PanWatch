function Get-D07Cursor([string]$Path) {
    try {
        if (Test-Path -LiteralPath $Path -PathType Leaf) {
            $value = (Get-Content -LiteralPath $Path -Raw).Trim()
            if ($value -match '^\d{1,19}$') { return [long]$value }
        }
    } catch [IO.IOException] {}
    return -1
}

function Find-D07ShellToast([string]$Title, [int]$Seconds) {
    $rootElement = [Windows.Automation.AutomationElement]::RootElement
    $condition = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::NameProperty, $Title)
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $processIds = @(Get-Process -Name ShellExperienceHost, ShellHost, explorer -ErrorAction SilentlyContinue |
            Where-Object SessionId -eq (Get-Process -Id $PID).SessionId | ForEach-Object Id)
        try {
            foreach ($shellWindow in $rootElement.FindAll([Windows.Automation.TreeScope]::Children,
                    [Windows.Automation.Condition]::TrueCondition)) {
                if ($shellWindow.Current.ProcessId -notin $processIds -or $shellWindow.Current.IsOffscreen) { continue }
                foreach ($entry in $shellWindow.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)) {
                    if (-not $entry.Current.IsOffscreen) { return $entry }
                }
                $type = [Windows.Automation.AutomationElement]::ControlTypeProperty
                $text = [Windows.Automation.PropertyCondition]::new($type, [Windows.Automation.ControlType]::Text)
                foreach ($entry in $shellWindow.FindAll([Windows.Automation.TreeScope]::Descendants, $text)) {
                    if (-not $entry.Current.IsOffscreen -and $entry.Current.Name.Contains($Title)) { return $entry }
                }
            }
        } catch [Windows.Automation.ElementNotAvailableException] {}
        Start-Sleep -Milliseconds 300
    } while ([DateTime]::UtcNow -lt $deadline)
}

function Save-D07ShellCapture($Entry, [string]$File) {
    $raw = $Entry.Current.BoundingRectangle
    $target = [Drawing.Rectangle]::new([int]$raw.X, [int]$raw.Y, [int]$raw.Width, [int]$raw.Height)
    $screen = [Windows.Forms.SystemInformation]::VirtualScreen
    $area = [Drawing.Rectangle]::Intersect($target, $screen)
    Require ($area.Width -ge 50 -and $area.Height -ge 15) 'Windows shell toast could not be captured'
    $bitmap = [Drawing.Bitmap]::new($area.Width, $area.Height)
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        try { $graphics.CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size) }
        finally { $graphics.Dispose() }
        $bitmap.Save((Join-Path $publish $File), [Drawing.Imaging.ImageFormat]::Png)
    } finally { $bitmap.Dispose() }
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
        start_menu_aumid = $false; shell_surface = 'not-observed'; toast_tap_raises_window = $false
        tap_attempted = $false; notification_id = -1; in_app_target = $false; read_after_restart = $false
        window_hidden_at_shell_observation = $false; center_diagnostic_captured = $false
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
    Stage 'd07-hidden-await-toast'
    $entry = Find-D07ShellToast $title 36
    $surface = 'windows-banner'
    if ($null -eq $entry) {
        Stage 'd07-notification-center-fallback'
        [PanWatchCandidateWindow]::OpenNotificationCenter()
        $entry = Find-D07ShellToast $title 12
        $surface = 'windows-notification-center'
        if ($null -eq $entry -and -not [PanWatchCandidateWindow]::IsWindowVisible($handle)) {
            try {
                $foreground = [PanWatchCandidateWindow]::GetForegroundWindow()
                [uint32]$shellOwner = 0
                [void][PanWatchCandidateWindow]::GetWindowThreadProcessId($foreground, [ref]$shellOwner)
                $process = Get-Process -Id $shellOwner -ErrorAction SilentlyContinue
                if ($process.ProcessName -in @('ShellExperienceHost', 'ShellHost')) {
                    $shellCenter = [Windows.Automation.AutomationElement]::FromHandle($foreground)
                    if ($shellCenter.Current.BoundingRectangle.Width -le 720) {
                        Save-D07ShellCapture $shellCenter 'd07-shell-center-diagnostic.png'
                        $report.d07.center_diagnostic_captured = $true
                    }
                }
            } catch {}
        }
    }
    if ($null -ne $entry) {
        Require (-not [PanWatchCandidateWindow]::IsWindowVisible($handle)) 'PanWatch was visible at the shell observation'
        $report.d07.window_hidden_at_shell_observation = $true
        $report.d07.shell_surface = $surface
        Save-D07ShellCapture $entry 'd07-windows-shell-toast.png'
        try {
            $point = [Windows.Point]::new()
            if ($entry.TryGetClickablePoint([ref]$point)) {
                $report.d07.tap_attempted = $true
                [PanWatchCandidateWindow]::Tap([int]$point.X, [int]$point.Y)
            }
            if ($report.d07.tap_attempted) {
                $deadline = [DateTime]::UtcNow.AddSeconds(7)
                do {
                    [uint32]$owner = 0
                    [void][PanWatchCandidateWindow]::GetWindowThreadProcessId(
                        [PanWatchCandidateWindow]::GetForegroundWindow(), [ref]$owner)
                    if ($owner -eq $App.Id -and [PanWatchCandidateWindow]::IsWindowVisible($handle)) {
                        $report.d07.toast_tap_raises_window = $true
                        break
                    }
                    Start-Sleep -Milliseconds 200
                } while ([DateTime]::UtcNow -lt $deadline)
            }
        } catch [Windows.Automation.ElementNotAvailableException] {}
    }
    Stage 'd07-in-app-target'
    if (-not $report.d07.toast_tap_raises_window) {
        [void](Launch-App)
        [void](Wait-For 'same workspace foreground after fallback relaunch' {
            if ([PanWatchCandidateWindow]::IsWindowVisible($handle)) { Get-Window $App }
        })
    }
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
