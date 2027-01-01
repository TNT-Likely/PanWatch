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
    role = 'windows-server-x64-rc9-native-backup'
    run = $run
    manifest_sha256 = (Get-FileHash -LiteralPath $Manifest).Hash.ToLowerInvariant()
    result = 'FAIL'
    stage = 'starting'
    checks = [ordered]@{}
}
$serial = $null
$local = $null

function Require([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw [InvalidOperationException]::new("QA assertion: $Message") }
}

function Write-Frame([string]$Frame, [string]$Prefix = '') {
    if (-not $Prefix) { $Prefix = 'PANWATCH_CANDIDATE1' }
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

function Find-Control($Window, [string]$Name, [string]$Type, [switch]$IncludeDisabled) {
    $condition = [Windows.Automation.Condition]::TrueCondition
    if ($Type) {
        $controlType = [Windows.Automation.ControlType]::$Type
        $condition = [Windows.Automation.PropertyCondition]::new(
            [Windows.Automation.AutomationElement]::ControlTypeProperty, $controlType
        )
    }
    return $Window.FindAll([Windows.Automation.TreeScope]::Descendants, $condition) |
        Where-Object {
            -not $_.Current.IsOffscreen -and ($IncludeDisabled -or $_.Current.IsEnabled) -and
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

function Launch-App([string]$Profile = '') {
    if ($Profile) {
        return Start-Process -FilePath $script:application -ArgumentList ('--desktop-test-profile "{0}"' -f $Profile) -PassThru
    }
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

function Setup-Login([Diagnostics.Process]$App, [string]$User, [string]$Password) {
    [void](Wait-Control $App '^Secure your installation$')
    Set-Field (Wait-Control $App '^(Username|login-username)$' 'Edit') $User
    Set-Field (Wait-Control $App '^(Create password|login-password)$' 'Edit') $Password
    Set-Field (Wait-Control $App '^(Confirm password|login-confirm-password)$' 'Edit') $Password
    $submit = Wait-Control $App '^Save password and continue$' 'Button'
    $submit.SetFocus()
    [void](Wait-For 'focused normal setup form submit button' { $submit.Current.HasKeyboardFocus } -Seconds 15)
    $report.post_save_auth = [ordered]@{
        method = 'focused_enter_on_setup_form'
        guide_action = $null
        portfolio_navigation = $false
        add_account_ready = $false
        last_observation = $null
        observed_password_created = $false
    }
    [Windows.Forms.SendKeys]::SendWait('{ENTER}')
    $progress = @{ workspace_visible_since = $null }
    [void](Wait-For 'an authenticated Portfolio or an actionable normal getting-started route' {
        try {
            $window = Get-Window $App
            if ($null -eq $window) { return }
            $setup = Find-Control $window '^Save password and continue$' 'Button' -IncludeDisabled
            $signin = Find-Control $window '^Sign in$' 'Button' -IncludeDisabled
            $welcome = Find-Control $window '^Interactive getting started$' ''
            $explore = Find-Control $window '^Explore without AI key$' 'Button' -IncludeDisabled
            $later = Find-Control $window '^Do this later$' 'Button'
            $portfolio = Find-Control $window '^Portfolio$' 'Hyperlink'
            $add = Find-Control $window '^Add account$' 'Button'
            $exploreReady = $null -ne $explore -and $explore.Current.IsEnabled
            $report.post_save_auth.last_observation = [ordered]@{
                setup_form = $null -ne $setup
                setup_submit_enabled = $null -ne $setup -and $setup.Current.IsEnabled
                sign_in = $null -ne $signin
                guide_dialog = $null -ne $welcome
                guide_center_label = $null -ne (Find-Control $window '^Guide center$' '')
                explore_without_key = $null -ne $explore
                explore_enabled = $exploreReady
                defer_guide = $null -ne $later
                setup_load_error = $null -ne (Find-Control $window '^Could not load setup progress\. Please retry\.$' '')
                portfolio_link = $null -ne $portfolio
                add_account = $null -ne $add
            }
            if (Find-Control $window '^Password created$' '') { $report.post_save_auth.observed_password_created = $true }
            if ($null -ne $setup -or $null -ne $signin) { return }
            if ($exploreReady -and -not $report.post_save_auth.guide_action) {
                Activate $explore
                $report.post_save_auth.guide_action = 'explore_without_key'
                return
            }
            if ($null -ne $later -and -not $report.post_save_auth.guide_action) {
                Activate $later
                $report.post_save_auth.guide_action = 'do_this_later'
                return
            }
            if ($null -ne $add -and $null -eq $welcome) {
                $report.post_save_auth.add_account_ready = $true
                return $true
            }
            if ($null -ne $portfolio -and $null -eq $welcome -and -not $report.post_save_auth.portfolio_navigation) {
                if ($null -eq $progress.workspace_visible_since) { $progress.workspace_visible_since = [DateTime]::UtcNow }
                if ($report.post_save_auth.guide_action -eq 'do_this_later' -or
                    ([DateTime]::UtcNow - $progress.workspace_visible_since).TotalSeconds -ge 15) {
                    Activate $portfolio
                    $report.post_save_auth.portfolio_navigation = $true
                }
            }
        } catch [Windows.Automation.ElementNotAvailableException] { }
    })
}

function Wait-AuthCount([string]$DataDirectory, [int]$Expected) {
    [void](Wait-For 'the expected auth-setting presence count in a read-only local database' {
        if (-not (Test-Path -LiteralPath $DataDirectory -PathType Container)) { return }
        $directory = Get-Item -LiteralPath $DataDirectory
        $database = Get-Item -LiteralPath (Join-Path $directory.FullName 'panwatch.db') -ErrorAction SilentlyContinue
        if ($null -eq $database) { return }
        Require (-not $database.PSIsContainer -and -not ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
            -not ($database.Attributes -band [IO.FileAttributes]::ReparsePoint)) 'Isolated backup data must not redirect'
        if ([PanWatchBackupReadback]::AuthCount($database.FullName) -eq $Expected) { $true }
    } -Seconds 30)
}

function Observe-MenuBar([Diagnostics.Process]$App) {
    $window = Wait-For 'app-owned foreground window for native menu inspection' { Get-Window $App } -Seconds 20
    $counts = [PanWatchCandidateWindow]::InspectMenuBar([IntPtr]$window.Current.NativeWindowHandle, [uint32]$App.Id)
    return [ordered]@{ root_items = $counts[0]; panwatch_items = $counts[1] }
}

function Open-BackupMenu([Diagnostics.Process]$App, [bool]$Restore) {
    $operation = if ($Restore) { 'restore' } else { 'export' }
    $action = [ordered]@{command_id = $null; menu_bar = $null; visible_item = $null; selection_method = $null}
    $report.native_backup["${operation}_menu"] = $action
    $target = Wait-For "foreground with enabled native $operation menu item" {
        $handle = [PanWatchCandidateWindow]::GetForegroundWindow()
        $command = [PanWatchCandidateWindow]::FindBackupMenuCommand($handle, [uint32]$App.Id, $Restore)
        if ($command -ne 0) { @{ handle = $handle; command = $command } }
    } -Seconds 15
    $action.command_id = $target.command
    $action.menu_bar = [PanWatchCandidateWindow]::ClickBackupMenuBar($target.handle, [uint32]$App.Id)
    Require ($action.menu_bar -ceq 'click_delivered') 'Native PanWatch menu bar was not physically hit-tested and clicked'
    [void](Wait-For "visible $operation menu row to be verified and clicked on the same process" {
        $action.visible_item = [PanWatchCandidateWindow]::ClickVisibleBackupItem(
            $target.handle, [uint32]$App.Id, $target.command, $Restore)
        if ($action.visible_item -ceq 'click_delivered') { $true }
    } -Seconds 12)
    $action.selection_method = 'visible_same_process_win32_click'
    return $target.command
}

function Capture-NativePicker($Window, [string]$Name) {
    $raw = $Window.Current.BoundingRectangle
    $bounds = [Drawing.Rectangle]::new([int]$raw.X, [int]$raw.Y, [int]$raw.Width, [int]$raw.Height)
    $screen = [Windows.Forms.SystemInformation]::VirtualScreen
    if (-not $screen.Contains($bounds) -or $bounds.Width -lt 300 -or $bounds.Height -lt 250 -or
        $bounds.Width -gt 1600 -or $bounds.Height -gt 1200) { return $false }
    $bitmap = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        try { $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size) }
        finally { $graphics.Dispose() }
        $bitmap.Save((Join-Path $publish $Name), [Drawing.Imaging.ImageFormat]::Png)
        return $true
    } catch [System.ComponentModel.Win32Exception] { return $false }
    finally { $bitmap.Dispose() }
}

function Wait-NativeDialog([Diagnostics.Process]$App, [string]$Title, [string]$ButtonName, [string]$Body, [switch]$Picker) {
    $observed = [ordered]@{
        app_top_level_count = 0; any_same_pid_dialog = $false; expected_win32_title = $false
        expected_uia_title = $false; expected_dialog_foreground = $false
        expected_dialog_has_owner_handle = $false; expected_button = $false; filename_edit = $false
        diagnostic_capture = $false
    }
    if (-not $report.native_backup.Contains('dialogs')) { $report.native_backup.dialogs = [ordered]@{} }
    $report.native_backup.dialogs[$report.stage] = $observed
    return Wait-For "app-owned native $Title dialog with $ButtonName" {
        $windows = @([PanWatchCandidateWindow]::VisibleTopLevelWindows([uint32]$App.Id))
        $observed.app_top_level_count = [Math]::Max($observed.app_top_level_count, $windows.Count)
        $foreground = [PanWatchCandidateWindow]::GetForegroundWindow()
        foreach ($handle in $windows) {
            try {
                $classMatches = [PanWatchCandidateWindow]::NativeClass($handle) -ceq '#32770'
                $observed.any_same_pid_dialog = $observed.any_same_pid_dialog -or $classMatches
                $captionMatches = [PanWatchCandidateWindow]::NativeTitle($handle) -ceq $Title
                $observed.expected_win32_title = $observed.expected_win32_title -or $captionMatches
                if (-not $captionMatches) { continue }
                $window = [Windows.Automation.AutomationElement]::FromHandle($handle)
                if ($null -eq $window) { continue }
                $observed.expected_uia_title = $observed.expected_uia_title -or ($window.Current.Name -ceq $Title)
                $inFront = $foreground -eq $handle
                $observed.expected_dialog_foreground = $observed.expected_dialog_foreground -or $inFront
                $observed.expected_dialog_has_owner_handle = $observed.expected_dialog_has_owner_handle -or
                    ([PanWatchCandidateWindow]::GetWindow($handle, 4) -ne [IntPtr]::Zero)
                if ($Picker -and $inFront -and -not $observed.diagnostic_capture) {
                    $observed.diagnostic_capture = Capture-NativePicker $window "$($report.stage).png"
                }
                if ($Body -and -not (Find-Control $window $Body 'Text')) { continue }
                $button = Find-Control $window $ButtonName 'Button'
                if ($null -eq $button) { continue }
                $observed.expected_button = $true
                if (-not $Picker) { return @{ button = $button } }
                $name = Find-Control $window '^(File name:?|1148)$' 'Edit'
                if ($null -eq $name) {
                    $hostControl = Find-Control $window '^FileNameControlHost$' ''
                    if ($null -eq $hostControl) {
                        $hostControl = Find-Control $window '^(File name:?|1148)$' 'ComboBox'
                    }
                    if ($null -ne $hostControl) { $name = Find-Control $hostControl '.*' 'Edit' }
                }
                if ($null -ne $name) {
                    $observed.filename_edit = $true
                    if (-not $inFront) { [void][PanWatchCandidateWindow]::SetForegroundWindow($handle); continue }
                    return @{ button = $button; file_name = $name }
                }
            } catch [Windows.Automation.ElementNotAvailableException] { }
        }
    } -Seconds 45
}

function Select-BackupFile($Dialog, [string]$Path) {
    $value = $null
    Require ($Dialog.file_name.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$value)) 'Native picker file name has no ValuePattern'
    Set-Field $Dialog.file_name $Path
    Require ($value.Current.Value -ieq $Path) 'Native picker did not contain the exact isolated path'
    Activate $Dialog.button
}

function Read-BackupMetadata([string]$Path) {
    $file = Get-Item -LiteralPath $Path
    Require (-not $file.PSIsContainer -and -not ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
        $file.Length -gt 0 -and $file.Length -le 1048576) 'Native export did not create a bounded ordinary ZIP'
    $archive = [IO.Compression.ZipFile]::OpenRead($file.FullName)
    try {
        $manifestRecord = $archive.GetEntry('manifest.json')
        $databaseRecord = $archive.GetEntry('panwatch.db')
        Require ($archive.Entries.Count -eq 2 -and $null -ne $manifestRecord -and $null -ne $databaseRecord -and
            $manifestRecord.Length -le 4096 -and $databaseRecord.Length -gt 0 -and
            $databaseRecord.Length -le 8388608) 'Portable backup inventory or expanded size differs'
        $reader = [IO.StreamReader]::new($manifestRecord.Open())
        try { $manifest = $reader.ReadToEnd() | ConvertFrom-Json }
        finally { $reader.Dispose() }
        $database = $databaseRecord.Open()
        try { $hash = (Get-FileHash -InputStream $database).Hash.ToLowerInvariant() }
        finally { $database.Dispose() }
        Require ($manifest.format -ceq 'panwatch-portable-backup' -and $manifest.version -eq 1 -and
            $manifest.schema_version -eq 155 -and $manifest.requires_setup -eq $true -and $manifest.jobs_paused -eq $true -and
            $manifest.files.'panwatch.db'.bytes -eq $databaseRecord.Length -and
            $manifest.files.'panwatch.db'.sha256 -ceq $hash) 'Native backup portable manifest does not match its database and redaction flags'
        return [ordered]@{
            sha256 = Hash-File $Path
            bytes = $file.Length
            database_sha256 = $hash
            schema = $manifest.schema_version
            requires_setup = $true
            jobs_paused = $true
        }
    } finally { $archive.Dispose() }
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
        }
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
    Write-Receipt 'windows-native-backup.json' $report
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
    $os = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    Require ([Environment]::Is64BitOperatingSystem -and $env:PROCESSOR_ARCHITECTURE -eq 'AMD64' -and
        $os.InstallationType -match '^Server' -and [int]$os.CurrentBuildNumber -ge 26100) 'Use the isolated interactive Windows Server 2025 x64 runner'
    $report.host = [ordered]@{ installation_type = $os.InstallationType; build = [int]$os.CurrentBuildNumber; session = $session }
    $report.checks.windows_server_x64 = 'PASS'
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing, System.IO.Compression.FileSystem
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Collections.Generic;
using System.Text;
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

public static class PanWatchCandidateWindow {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr handle);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr handle, uint command);
    [DllImport("user32.dll", EntryPoint = "GetWindowTextW", CharSet = CharSet.Unicode, ExactSpelling = true)]
    public static extern int GetWindowText(IntPtr handle, StringBuilder title, int length);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr handle, out uint process);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr handle, uint message, IntPtr w, IntPtr l);

    [StructLayout(LayoutKind.Sequential)]
    public struct Point { public int X, Y; }

    [StructLayout(LayoutKind.Sequential)]
    public struct Rect { public int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    private struct MouseInput {
        public int X, Y;
        public uint Data, Flags, Time;
        public IntPtr Extra;
    }

    [StructLayout(LayoutKind.Explicit)]
    private struct InputData {
        [FieldOffset(0)] public MouseInput Mouse;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Input {
        public uint Type;
        public InputData Data;
    }

    private delegate bool WindowEnumerator(IntPtr handle, IntPtr value);
    [DllImport("user32.dll")] private static extern bool EnumWindows(WindowEnumerator enumerate, IntPtr data);
    [DllImport("user32.dll", EntryPoint = "GetClassNameW", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int GetClassName(IntPtr handle, StringBuilder value, int length);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr handle, out Rect rect);
    [DllImport("user32.dll")] private static extern bool GetMenuItemRect(IntPtr window, IntPtr menu, uint row, out Rect rect);
    [DllImport("user32.dll")] private static extern int MenuItemFromPoint(IntPtr window, IntPtr menu, Point point);
    [DllImport("user32.dll")] private static extern IntPtr WindowFromPoint(Point point);
    [DllImport("user32.dll")] private static extern bool ScreenToClient(IntPtr window, ref Point point);
    [DllImport("user32.dll")] private static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] private static extern uint SendInput(uint count, Input[] input, int size);

    public static string NativeClass(IntPtr handle) {
        var text = new StringBuilder(128);
        GetClassName(handle, text, text.Capacity);
        return text.ToString();
    }

    public static string NativeTitle(IntPtr handle) {
        var text = new StringBuilder(256);
        GetWindowText(handle, text, text.Capacity);
        return text.ToString();
    }

    private static bool VisibleOwnedWindow(IntPtr handle, uint owner) {
        uint actualOwner;
        return handle != IntPtr.Zero && IsWindowVisible(handle) &&
               GetWindowThreadProcessId(handle, out actualOwner) != 0 && actualOwner == owner;
    }

    public static IntPtr[] VisibleTopLevelWindows(uint owner) {
        var windows = new List<IntPtr>();
        EnumWindows(delegate(IntPtr handle, IntPtr value) {
            if (VisibleOwnedWindow(handle, owner)) windows.Add(handle);
            return true;
        }, IntPtr.Zero);
        return windows.ToArray();
    }

    private static bool SameMenuItem(IntPtr window, IntPtr menu, bool popup, int row, Point point) {
        IntPtr hitTestWindow = popup ? IntPtr.Zero : window;
        if (MenuItemFromPoint(hitTestWindow, menu, point) == row) return true;
        if (popup) {
            Point client = point;
            if (!ScreenToClient(window, ref client)) return false;
            return MenuItemFromPoint(window, menu, client) == row;
        }

        Rect bounds;
        if (!GetWindowRect(window, out bounds)) return false;
        var relative = new Point { X = point.X - bounds.Left, Y = point.Y - bounds.Top };
        return MenuItemFromPoint(window, menu, relative) == row;
    }

    private static string ClickMenuItem(IntPtr main, IntPtr menu, uint owner, bool popup, int row) {
        Rect rect;
        if (!GetMenuItemRect(popup ? IntPtr.Zero : main, menu, (uint)row, out rect) ||
            rect.Right - rect.Left < 5 || rect.Bottom - rect.Top < 5) return "no_visible_item_rectangle";

        var point = new Point { X = (rect.Left + rect.Right) / 2, Y = (rect.Top + rect.Bottom) / 2 };
        IntPtr hit = WindowFromPoint(point);
        if (!VisibleOwnedWindow(hit, owner)) return "item_point_not_owned";
        if (popup ? NativeClass(hit) != "#32768" : hit != main) return "item_point_not_on_expected_menu";
        if (!SameMenuItem(hit, menu, popup, row, point)) return "native_hit_test_did_not_match";
        if (!SetCursorPos(point.X, point.Y) || WindowFromPoint(point) != hit ||
            !SameMenuItem(hit, menu, popup, row, point)) return "item_changed_before_click";

        var input = new[] {
            new Input { Data = new InputData { Mouse = new MouseInput { Flags = 0x0002 } } },
            new Input { Data = new InputData { Mouse = new MouseInput { Flags = 0x0004 } } }
        };
        uint delivered = SendInput((uint)input.Length, input, Marshal.SizeOf(typeof(Input)));
        return delivered == input.Length ? "click_delivered" : "click_not_delivered";
    }

    public static string ClickBackupMenuBar(IntPtr window, uint owner) {
        if (!IsOwnedForegroundWindow(window, owner)) return "main_window_not_foreground";
        IntPtr bar = GetMenu(window);
        if (!IsMenu(bar)) return "no_attached_menu";
        for (int top = 0; top < GetMenuItemCount(bar); top++) {
            if (MenuLabel(bar, top) == "PanWatch" && IsMenu(GetSubMenu(bar, top))) {
                return ClickMenuItem(window, bar, owner, false, top);
            }
        }
        return "no_panwatch_menu";
    }

    public static string ClickVisibleBackupItem(IntPtr window, uint owner, uint expectedCommand, bool restore) {
        IntPtr foreground = GetForegroundWindow();
        if (!VisibleOwnedWindow(window, owner) || !VisibleOwnedWindow(foreground, owner) ||
            (foreground != window && NativeClass(foreground) != "#32768")) return "menu_process_not_foreground";
        IntPtr bar = GetMenu(window);
        if (!IsMenu(bar)) return "no_attached_menu";
        for (int top = 0; top < GetMenuItemCount(bar); top++) {
            if (MenuLabel(bar, top) != "PanWatch") continue;
            IntPtr menu = GetSubMenu(bar, top);
            if (!IsMenu(menu)) return "no_panwatch_submenu";
            for (int row = 0; row < GetMenuItemCount(menu); row++) {
                string label = MenuLabel(menu, row);
                if (label != (restore ? "Restore Backup" : "Export Backup") &&
                    label != (restore ? "\u6062\u590d\u5907\u4efd" : "\u5bfc\u51fa\u5907\u4efd")) continue;
                uint flags = GetMenuState(menu, (uint)row, ByPosition);
                if ((flags & DisabledOrGrayed) != 0 || GetMenuItemID(menu, row) != expectedCommand)
                    return "expected_item_disabled_or_changed";
                return ClickMenuItem(window, menu, owner, true, row);
            }
            return "no_matching_backup_item";
        }
        return "no_panwatch_menu";
    }

    private const uint ByPosition = 0x400;
    private const uint DisabledOrGrayed = 0x3;
    private const uint MenuCommand = 0x0111;

    [DllImport("user32.dll")] private static extern IntPtr GetMenu(IntPtr window);
    [DllImport("user32.dll")] private static extern int GetMenuItemCount(IntPtr menu);
    [DllImport("user32.dll")] private static extern bool IsMenu(IntPtr menu);
    [DllImport("user32.dll")] private static extern IntPtr GetSubMenu(IntPtr menu, int position);
    [DllImport("user32.dll")] private static extern uint GetMenuItemID(IntPtr menu, int position);
    [DllImport("user32.dll")] private static extern uint GetMenuState(IntPtr menu, uint item, uint flags);
    [DllImport("user32.dll", EntryPoint = "GetMenuStringW", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int GetMenuString(IntPtr menu, uint item, StringBuilder label, int capacity, uint flags);

    private static string MenuLabel(IntPtr menu, int position) {
        var label = new StringBuilder(256);
        if (GetMenuString(menu, (uint)position, label, label.Capacity, ByPosition) == 0) return "";
        // Win32 menu text may contain both a mnemonic and a tab-separated accelerator.
        return label.ToString().Split('\t')[0].Replace("&", "").Trim().TrimEnd('.', '\u2026').TrimEnd();
    }

    private static bool IsOwnedForegroundWindow(IntPtr window, uint owner) {
        uint actualOwner;
        return window != IntPtr.Zero &&
               window == GetForegroundWindow() &&
               IsWindowVisible(window) &&
               GetWindowThreadProcessId(window, out actualOwner) != 0 &&
               actualOwner == owner;
    }

    public static int[] InspectMenuBar(IntPtr window, uint owner) {
        if (!IsOwnedForegroundWindow(window, owner)) return new[] { -3, -3 };
        IntPtr bar = GetMenu(window);
        if (bar == IntPtr.Zero) return new[] { -1, -1 };
        if (!IsMenu(bar)) return new[] { -2, -2 };
        int count = GetMenuItemCount(bar);
        for (int row = 0; row < count; row++) {
            if (MenuLabel(bar, row) != "PanWatch") continue;
            IntPtr submenu = GetSubMenu(bar, row);
            return new[] { count, IsMenu(submenu) ? GetMenuItemCount(submenu) : -2 };
        }
        return new[] { count, -1 };
    }

    private static uint FindMenuCommand(IntPtr window, uint owner, string english, string chinese) {
        if (!IsOwnedForegroundWindow(window, owner)) return 0;
        IntPtr bar = GetMenu(window);
        if (bar == IntPtr.Zero) return 0;
        for (int top = 0; top < GetMenuItemCount(bar); top++) {
            if (MenuLabel(bar, top) != "PanWatch") continue;
            IntPtr menu = GetSubMenu(bar, top);
            if (menu == IntPtr.Zero) return 0;
            for (int row = 0; row < GetMenuItemCount(menu); row++) {
                string label = MenuLabel(menu, row);
                if (label != english && label != chinese) continue;
                uint flags = GetMenuState(menu, (uint)row, ByPosition);
                uint id = GetMenuItemID(menu, row);
                if ((flags & DisabledOrGrayed) == 0 && id > 0 && id < 0xF000) return id;
                return 0;
            }
            return 0;
        }
        return 0;
    }

    public static uint FindBackupMenuCommand(IntPtr window, uint owner, bool restore) {
        return restore
            ? FindMenuCommand(window, owner, "Restore Backup", "\u6062\u590d\u5907\u4efd")
            : FindMenuCommand(window, owner, "Export Backup", "\u5bfc\u51fa\u5907\u4efd");
    }

    public static bool PostBackupMenuCommand(IntPtr window, uint owner, uint commandId, bool restore) {
        if (commandId == 0 || FindBackupMenuCommand(window, owner, restore) != commandId) return false;
        return PostMessage(window, MenuCommand, new IntPtr((int)commandId), IntPtr.Zero);
    }

    public static uint FindQuitMenuCommand(IntPtr window, uint owner) {
        return FindMenuCommand(window, owner, "Quit PanWatch", "\u9000\u51fa PanWatch");
    }

    public static bool PostQuitMenuCommand(IntPtr window, uint owner, uint commandId) {
        if (commandId == 0 || FindQuitMenuCommand(window, owner) != commandId) return false;
        // Menu invocation uses a zero high word and zero lParam. Muda resolves the low-word ID.
        return PostMessage(window, MenuCommand, new IntPtr((int)commandId), IntPtr.Zero);
    }
}

public static class PanWatchBackupReadback {
    private const int ReadOnly = 1;
    private const int SqliteRow = 100;

    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_open_v2(byte[] path, out IntPtr database, int flags, IntPtr vfs);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_close(IntPtr database);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_prepare_v2(IntPtr database, byte[] sql, int length, out IntPtr statement, IntPtr tail);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_step(IntPtr statement);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_column_int(IntPtr statement, int column);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_finalize(IntPtr statement);

    private static bool IsBusy(int code) { return code == 5 || code == 6; }

    public static int AuthCount(string path) {
        IntPtr database = IntPtr.Zero;
        IntPtr statement = IntPtr.Zero;
        const string query = "SELECT COUNT(*), COUNT(CASE WHEN length(value) > 0 THEN 1 END) " +
            "FROM app_settings WHERE key IN ('auth_username', 'auth_password_hash')";
        try {
            int code = sqlite3_open_v2(Encoding.UTF8.GetBytes(path + "\0"), out database, ReadOnly, IntPtr.Zero);
            if (IsBusy(code)) return -1;
            if (code != 0) throw new InvalidOperationException("Read-only SQLite open failed: " + code);
            code = sqlite3_prepare_v2(database, Encoding.UTF8.GetBytes(query + "\0"), -1, out statement, IntPtr.Zero);
            if (IsBusy(code)) return -1;
            if (code != 0) throw new InvalidOperationException("Preparing synthetic SQLite readback failed: " + code);
            code = sqlite3_step(statement);
            if (IsBusy(code)) return -1;
            if (code != SqliteRow) throw new InvalidOperationException("Synthetic SQLite readback failed: " + code);
            int rows = sqlite3_column_int(statement, 0);
            if (rows > 2 || sqlite3_column_int(statement, 1) != rows)
                throw new InvalidOperationException("Auth setting presence is not internally consistent");
            return rows;
        } finally {
            if (statement != IntPtr.Zero) sqlite3_finalize(statement);
            if (database != IntPtr.Zero) sqlite3_close(database);
        }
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
    $localProfile = Join-Path $env:LOCALAPPDATA $inputManifest.app_identifier
    Require ($install.StartsWith($userPrefix, [StringComparison]::OrdinalIgnoreCase)) 'Default installer location is outside the clean QA user profile'
    Require (-not (Test-Path -LiteralPath $registryKey)) 'PanWatch is already registered for the QA user'
    Require (-not (Test-Path -LiteralPath $install)) 'The default candidate install location is not clean'
    Require (-not (Test-Path -LiteralPath $localProfile)) 'The normal app profile is not clean'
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

    $localUser = 'qa-local'
    $localPassword = [Guid]::NewGuid().ToString('N')
    $dataDirectory = Join-Path $localProfile 'data'
    $backupDirectory = (New-Item -Path (Join-Path $root 'native-picker') -ItemType Directory).FullName
    $backupPath = Join-Path $backupDirectory 'PanWatch-RC9-backup.zip'
    $report.native_backup = [ordered]@{}

    Stage 'local-chooser-and-onboarding'
    $local = Launch-App
    $openWorkspace = Wait-Control $local '^Open workspace$' 'Button'
    $report.native_backup.chooser_menu = Observe-MenuBar $local
    Activate $openWorkspace
    $localWorkspace = Get-Workspace $localProfile 'local'
    Stage 'local-same-origin-http'
    $report.loopback = Assert-Loopback $localWorkspace
    Stage 'local-authentication'
    Setup-Login $local $localUser $localPassword
    $report.checks.local_onboarding = 'PASS'

    $report.native_backup.workspace_menu = Observe-MenuBar $local
    Stage 'verify-initialized-workspace'
    Wait-AuthCount $dataDirectory 2
    $report.checks.initialized_workspace = 'PASS'
    $report.native_backup.initialized_workspace_screenshot = $false
    try {
        Capture-Window $local 'local-initialized-window.png'
        $report.native_backup.initialized_workspace_screenshot = $true
    } catch { }

    Stage 'export-native-menu'
    $report.native_backup.export_menu_command_id = Open-BackupMenu $local $false
    Stage 'export-native-save-picker'
    $save = Wait-NativeDialog $local 'Export PanWatch backup' '^Save$' '' -Picker
    $report.native_backup.export_picker_observed = $true
    Select-BackupFile $save $backupPath
    $report.native_backup.export_picker_submitted = $true
    Stage 'export-portable-result'
    $exportResult = Wait-NativeDialog $local 'PanWatch backup' '^OK$' '^Backup operation completed\.$'
    $report.native_backup.export_success_visible = $true
    Activate $exportResult.button
    $report.native_backup.archive = Read-BackupMetadata $backupPath
    $report.checks.native_export = 'PASS'

    Stage 'verify-export-keeps-local-auth'
    Wait-AuthCount $dataDirectory 2
    $report.checks.export_keeps_local_auth = 'PASS'

    Stage 'restore-native-menu'
    $report.native_backup.restore_menu_command_id = Open-BackupMenu $local $true
    Stage 'restore-native-open-picker'
    $open = Wait-NativeDialog $local 'Restore PanWatch backup' '^Open$' '' -Picker
    $report.native_backup.restore_picker_observed = $true
    Select-BackupFile $open $backupPath
    $report.native_backup.restore_picker_submitted = $true
    Stage 'restore-native-confirm'
    $confirm = Wait-NativeDialog $local 'Restore PanWatch backup' '^Restore backup$' '^Restore this backup into the local workspace\?'
    $report.native_backup.restore_confirmation_observed = $true
    Activate $confirm.button
    Stage 'restore-native-result'
    $restoreResult = Wait-NativeDialog $local 'PanWatch backup' '^OK$' '^Backup restored\. Previous data is retained at:'
    $report.native_backup.restore_success_visible = $true
    Activate $restoreResult.button
    Require ((Hash-File $backupPath) -ceq $report.native_backup.archive.sha256) 'The selected portable backup changed during restore'
    $report.checks.native_restore = 'PASS'

    Stage 'verify-recovery-and-quit'
    [void](Wait-Control $local '^Secure your installation$')
    $oldData = @(Get-ChildItem -LiteralPath $localProfile -Directory | Where-Object Name -CMatch '^data\.before-restore-[a-f0-9]{32}$')
    Require ($oldData.Count -eq 1) 'Native restore did not retain exactly one prior workspace'
    Wait-AuthCount $oldData[0].FullName 2
    $report.native_backup.prior_auth_present_in_recovery = $true
    $worker = Wait-For 'owned packaged backend after native restore' { Get-Worker $local }
    Quit-Normally $local $worker.ProcessId

    Stage 'restore-reopen-readback'
    $local = Launch-App
    $report.loopback_after_restore = Assert-Loopback (Get-Workspace $localProfile 'local')
    [void](Wait-Control $local '^Secure your installation$')
    $report.native_backup.reopen_requires_new_auth = $true
    Wait-AuthCount $dataDirectory 0
    $report.native_backup.active_auth_excluded_after_restore = $true
    $report.checks.normal_reopen_after_restore = 'PASS'

    Stage 'final-native-quit'
    $worker = Wait-For 'owned packaged backend after restore reopen' { Get-Worker $local }
    Quit-Normally $local $worker.ProcessId
    $report.checks.native_quit_and_sidecar_exit = 'PASS'
    $report.result = 'PASS'
    Stage 'complete'
} catch {
    # Only authored validation messages and exception type. Never serialize credentials, request headers, or raw logs.
    $report.result = 'FAIL'
    $report.failure = $_.Exception.GetType().Name
    if ($_.Exception -is [TimeoutException] -or $_.Exception.Message.StartsWith('QA assertion: ')) {
        $report.failure_detail = $_.Exception.Message
    }
    $report.failure_line = $_.InvocationInfo.ScriptLineNumber
    if ($null -ne $local -and $report.stage -match '^(export|restore)-native-(save-picker|open-picker|result|confirm)$' -and
        $report.checks.Contains('initialized_workspace')) {
        try {
            $window = Get-Window $local
            if ($null -ne $window -and $window.Current.Name -ceq 'PanWatch') {
                Capture-Window $local 'native-backup-terminal-window.png'
            }
        } catch { }
    }
    Write-Warning "Candidate QA stopped in $($report.stage): $($report.failure) at line $($report.failure_line)"
} finally {
    try { Publish-Receipt }
    finally { if ($null -ne $serial) { $serial.Dispose() } }
}

if ($report.result -ne 'PASS') { exit 1 }
