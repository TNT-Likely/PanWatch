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
$m2ProbePath = Join-Path $PSScriptRoot 'run-data-m2.ps1'
$runMaintenance = Test-Path -LiteralPath (Join-Path $PSScriptRoot 'm2-inputs.json') -PathType Leaf
$phase = 'm1'
$root = Join-Path $OutputRoot $run
$publish = (New-Item -Path (Join-Path $root 'publish') -ItemType Directory).FullName
$report = [ordered]@{
    protocol = 'panwatch-windows-candidate1'
    role = 'windows11-x64-m1-candidate'
    run = $run
    manifest_sha256 = (Get-FileHash -LiteralPath $Manifest).Hash.ToLowerInvariant()
    result = 'FAIL'
    stage = 'starting'
    checks = [ordered]@{}
}
$serial = $null

function Require([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw [InvalidOperationException]::new("QA assertion: $Message") }
}

function Write-Frame([string]$Frame, [string]$Prefix = '') {
    if (-not $Prefix) { $Prefix = if ($phase -eq 'm2') { 'PANWATCH_M2' } else { 'PANWATCH_CANDIDATE1' } }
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

function Find-Control($Window, [string]$Name, [string]$Type, [switch]$IncludeDisabled, [switch]$IncludeOffscreen) {
    $condition = [Windows.Automation.Condition]::TrueCondition
    if ($Type) {
        $controlType = [Windows.Automation.ControlType]::$Type
        $condition = [Windows.Automation.PropertyCondition]::new(
            [Windows.Automation.AutomationElement]::ControlTypeProperty, $controlType
        )
    }
    return $Window.FindAll([Windows.Automation.TreeScope]::Descendants, $condition) |
        Where-Object {
            ($IncludeOffscreen -or -not $_.Current.IsOffscreen) -and ($IncludeDisabled -or $_.Current.IsEnabled) -and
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

function Wait-LocalCsvCount([string]$Profile, [string]$Account, [int]$Expected) {
    $dataDir = Get-Item -LiteralPath (Join-Path $Profile 'data')
    $database = Get-Item -LiteralPath (Join-Path $dataDir.FullName 'panwatch.db')
    Require ($dataDir.PSIsContainer -and -not $database.PSIsContainer -and
        -not ($dataDir.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
        -not ($database.Attributes -band [IO.FileAttributes]::ReparsePoint)) 'The isolated local CSV database must not redirect'
    [void](Wait-For "the exact synthetic CSV holding count ($Expected) in the installed local database" {
        $count = [PanWatchCsvReadback]::MatchingCount($database.FullName, $Account)
        if ($count -ge 0 -and $count -eq $Expected) { $true }
    })
}

function Observe-CsvVisualState([Diagnostics.Process]$App) {
    $visual = [ordered]@{ window_observed = $false; apply_toast_observed = $false
        import_dialog_observed = $false; position_button_observed = $false }
    try {
        $window = Get-Window $App
        if ($null -ne $window) {
            $visual.window_observed = $true
            $visual.apply_toast_observed = [bool](Find-Control $window '^Imported 1 new.*0 positions' '' -IncludeDisabled)
            $visual.import_dialog_observed = [bool](Find-Control $window '^Import positions$' '')
            if (-not $visual.import_dialog_observed) {
                $position = Find-Control $window '^Windows QA Position$' 'Button' -IncludeOffscreen
                if ($position) {
                    $pattern = $null
                    if ($position.Current.IsOffscreen -and
                        $position.TryGetCurrentPattern([Windows.Automation.ScrollItemPattern]::Pattern, [ref]$pattern)) {
                        try { $pattern.ScrollIntoView() }
                        catch [InvalidOperationException] { }
                    }
                    $visual.position_button_observed = -not $position.Current.IsOffscreen
                }
            }
        }
    } catch [Windows.Automation.ElementNotAvailableException] { }
    return $visual
}

function Observe-CsvFailure([Diagnostics.Process]$App) {
    $visual = Observe-CsvVisualState $App
    try {
        $window = Get-Window $App
        if ($null -ne $window) {
            $confirm = Find-Control $window '^Confirm import \(1\)$' 'Button' -IncludeDisabled
            $visual.confirm_still_visible = $null -ne $confirm
            $visual.confirm_still_enabled = ($null -ne $confirm) -and $confirm.Current.IsEnabled
        }
    } catch [Windows.Automation.ElementNotAvailableException] { }
    return $visual
}

function Import-SyntheticCsv([Diagnostics.Process]$App, [string]$Profile, [string]$Account) {
    Activate (Wait-Control $App '^Import$' 'Button')
    Activate (Wait-Control $App '^CSV / Paste$')
    $upload = Wait-Control $App '^Upload CSV file$' 'Button'
    # The CSV textarea immediately follows Upload CSV file in the product's tab order.
    $upload.SetFocus()
    [Windows.Forms.SendKeys]::SendWait('{TAB}')
    $clipboard = "symbol,market,name,quantity,cost_price,account" + [char]10 +
        "600987,CN,Windows QA Position,100,12.25,$Account" + [char]10
    try {
        [Windows.Forms.Clipboard]::SetText($clipboard)
        [Windows.Forms.SendKeys]::SendWait('^v')
        Activate (Wait-Control $App '^Preview import$' 'Button')
    } finally { [Windows.Forms.Clipboard]::Clear() }
    Wait-LocalCsvCount $Profile $Account 0
    $confirm = Wait-Control $App '^Confirm import \(1\)$' 'Button'
    $confirm.SetFocus()
    [void](Wait-For 'focused CSV confirm button before keyboard submission' {
        $confirm.Current.HasKeyboardFocus
    })
    [Windows.Forms.SendKeys]::SendWait('{ENTER}')
    try { Wait-LocalCsvCount $Profile $Account 1 }
    catch {
        $report.local_csv_failure_ui = Observe-CsvFailure $App
        throw
    }
    try {
        $visual = Wait-For 'the closed import dialog and visible persisted holding' {
            $observed = Observe-CsvVisualState $App
            if ($observed.position_button_observed -and -not $observed.import_dialog_observed) { $observed }
        } -Seconds 25
    } catch [TimeoutException] {
        $visual = Observe-CsvVisualState $App
    }
    $report.local_csv = [ordered]@{
        method = 'windows-system-sqlite-readonly'
        symbol = '600987'; market = 'CN'; name = 'Windows QA Position'; account = $Account
        quantity = 100; cost_price = 12.25
        absent_before_confirm = $true; committed_after_confirm = $true
        retained_after_normal_restart = $false
        post_confirm_ui = $visual
    }
    if ($report.local_csv.post_confirm_ui.import_dialog_observed) {
        # Commit is already proven. Dismiss a still-visible dialog to isolate the following lifecycle gates.
        [Windows.Forms.SendKeys]::SendWait('{ESC}')
    }
}

function Choose-Remote([Diagnostics.Process]$App) {
    Activate (Wait-Control $App '^Remote workspace' 'RadioButton')
    Set-Field (Wait-Control $App '^(PanWatch HTTPS address|remote-address)$' 'Edit') $inputManifest.remote_origin
    Activate (Wait-Control $App '^Open workspace$' 'Button')
}

function Open-Chooser([Diagnostics.Process]$App) {
    $seconds = 30
    $target = Wait-For 'enabled PanWatch > Workspace menu on the foreground application window' {
        try {
            $window = Get-Window $App
            if ($null -eq $window) { return }
            $handle = [IntPtr]$window.Current.NativeWindowHandle
            $command = [PanWatchCandidateWindow]::FindWorkspaceMenuCommand($handle, [uint32]$App.Id)
            if ($command -ne 0) { return @{ handle = $handle; command = $command } }
        } catch [Windows.Automation.ElementNotAvailableException] { }
    } $seconds
    $attempt = [ordered]@{
        stage = $report.stage
        action = 'native_panwatch_workspace_menu'
        menu_command_id = $target.command
        command_queued = $false
        chooser_confirmed = $false
    }
    if (-not $report.Contains('workspace_menu_attempts')) { $report.workspace_menu_attempts = @() }
    $report.workspace_menu_attempts += $attempt
    Require ([PanWatchCandidateWindow]::PostWorkspaceMenuCommand($target.handle, [uint32]$App.Id, $target.command)) 'Could not queue the verified native Workspace menu command'
    $attempt.command_queued = $true
    [void](Wait-For 'native PanWatch Workspace chooser in the foreground' {
        try {
            $window = Get-Window $App
            if ($null -ne $window -and $window.Current.Name -match '^PanWatch (?:Workspace|\u5de5\u4f5c\u533a)$') {
                Find-Control $window '^(?:Open workspace|\u6253\u5f00\u5de5\u4f5c\u533a)$' 'Button'
            }
        } catch [Windows.Automation.ElementNotAvailableException] { }
    } $seconds)
    $attempt.chooser_confirmed = $true
}

function Check-PortConflict([string]$Profile, $Workspace, [string]$User, [string]$Password, [string]$Account) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, [int]$Workspace.port)
    $listener.ExclusiveAddressUse = $true
    try {
        $listener.Start()
        $app = Launch-App
        [void](Wait-Control $app '^The workspace port is already in use\.')
        Activate (Wait-Control $app '^Choose a new port$' 'Button')
        Open-Portfolio $app $User $Password
        $replacement = Get-Workspace $Profile 'local'
        Require ($replacement.id -eq $Workspace.id -and $replacement.port -ne $Workspace.port) 'Port recovery did not retain the workspace with a new port'
        Wait-LocalCsvCount $Profile $Account 1
    } finally { $listener.Stop() }
    return $app
}

function Assert-SameProfileSwitch([string]$Profile, [string]$LocalUser, [string]$LocalPassword,
    [string]$RemoteUser, [string]$RemotePassword, [string]$LocalAccount, [string]$RemoteAccount) {
    $app = Launch-App
    Open-Portfolio $app $LocalUser $LocalPassword
    $local = Get-Workspace $Profile 'local'
    $remoteState = Join-Path $Profile 'workspaces'
    $localBackend = Wait-For 'local worker before switching' { Get-Worker $app }
    Open-Chooser $app
    Choose-Remote $app
    $remote = Get-Workspace $Profile 'remote'
    [void](Wait-Control $app '^Sign in$' 'Button')
    Open-Portfolio $app $RemoteUser $RemotePassword
    [void](Wait-Control $app ('^' + [Regex]::Escape($RemoteAccount) + '$'))
    Require ($remote.id -ne $local.id -and $remote.port -ne $local.port) 'Local and remote workspace identity or origin overlapped'
    Require (-not (Get-Process -Id $localBackend.ProcessId -ErrorAction SilentlyContinue)) 'Local worker survived switching to remote'
    Require (-not (Test-Path -LiteralPath (Join-Path $remoteState "$($remote.id)\data"))) 'Remote workspace acquired a local business data folder'
    $remoteBackend = Wait-For 'remote gateway before switching back' { Get-Worker $app }
    Open-Chooser $app
    Activate (Wait-Control $app '^(On this (Mac|PC|computer)|Local workspace)' 'RadioButton')
    Activate (Wait-Control $app '^Open workspace$' 'Button')
    Open-Portfolio $app $LocalUser $LocalPassword
    $returned = Get-Workspace $Profile 'local'
    Require ($returned.id -eq $local.id -and $returned.port -eq $local.port) 'Switching back changed the local workspace ID or port'
    Require (-not (Get-Process -Id $remoteBackend.ProcessId -ErrorAction SilentlyContinue)) 'Remote gateway survived switching back to local'
    [void](Wait-Control $app ('^' + [Regex]::Escape($LocalAccount) + '$'))
    Wait-LocalCsvCount $Profile $LocalAccount 1
    $worker = Wait-For 'local worker after switching back' { Get-Worker $app }
    Quit-Normally $app $worker.ProcessId
}

function Quit-Normally([Diagnostics.Process]$App, [int]$WorkerId) {
    $worker = Get-Process -Id $WorkerId -ErrorAction SilentlyContinue
    Require ($null -ne $worker) 'The owned worker was absent before explicit quit'
    [void]$worker.Handle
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
        })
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

function Publish-LocalCsvCheckpoint {
    $name = 'windows-m1-local-csv.json'
    Write-Receipt $name ([ordered]@{
        protocol = $report.protocol
        role = 'windows11-x64-m1-local-csv'
        run = $run
        manifest_sha256 = $report.manifest_sha256
        identity = $report.identity
        launcher_sha256 = $report.launcher_sha256
        backend_sha256 = $report.backend_sha256
        result = 'PASS'
        local_csv = $report.local_csv
    })
    if ($null -eq $serial -or -not $serial.IsOpen) { return }
    $prefix = 'PANWATCH_CANDIDATE1_LOCAL_CSV'
    try {
        Write-Frame "START $run" $prefix
        Send-Receipt @(Join-Path $publish $name) 'candidate-local-csv.zip' $prefix 'PASS'
    } catch {
        Write-Warning 'Could not send the early CSV checkpoint. It remains in the full M1 evidence bundle.'
    }
}

function Publish-CoreReceipt {
    Stage 'core-complete'
    $core = [ordered]@{}
    foreach ($key in $report.Keys) { $core[$key] = $report[$key] }
    $core.role = 'windows11-x64-m1-core'
    $core.result = 'PASS'
    Write-Receipt 'windows-m1-core.json' $core
    if (-not $inputManifest.extended -or $null -eq $serial -or -not $serial.IsOpen) { return }

    $files = @('windows-m1-core.json', 'windows-guest-check.json', 'local-account-window.png', 'remote-account-window.png') |
        ForEach-Object { Join-Path $publish $_ }
    $prefix = 'PANWATCH_CANDIDATE1_CORE'
    try {
        Write-Frame "START $run" $prefix
        Send-Receipt $files 'candidate-core-evidence.zip' $prefix 'PASS'
    } catch {
        Write-Warning 'Could not transmit the M1 core checkpoint. The full receipt will still be attempted.'
    }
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
    if ($phase -eq 'm2') {
        Write-Receipt 'windows-m2-candidate.json' $report
        if ($null -ne $serial -and $serial.IsOpen) {
            Send-Receipt (Join-Path $publish '*') 'candidate-m2-evidence.zip' 'PANWATCH_M2' $report.result
        }
        return
    }
    Write-Receipt 'windows-m1-candidate.json' $report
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
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

public static class PanWatchCandidateWindow {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr handle, out uint process);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr handle, uint message, IntPtr w, IntPtr l);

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

    private static uint FindMenuCommand(IntPtr window, uint owner, string english, string chinese) {
        if (!IsOwnedForegroundWindow(window, owner)) return 0;
        IntPtr bar = GetMenu(window);
        if (bar == IntPtr.Zero) return 0;
        for (int top = 0; top < GetMenuItemCount(bar); top++) {
            if (MenuLabel(bar, top) != "PanWatch") continue;
            IntPtr menu = GetSubMenu(bar, top);
            if (menu == IntPtr.Zero) return 0;
            for (int row = 0; row < GetMenuItemCount(menu); row++) {
                string label = MenuLabel(menu, row).TrimEnd('.', '\u2026').TrimEnd();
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

    public static uint FindQuitMenuCommand(IntPtr window, uint owner) {
        return FindMenuCommand(window, owner, "Quit PanWatch", "\u9000\u51fa PanWatch");
    }

    public static uint FindWorkspaceMenuCommand(IntPtr window, uint owner) {
        return FindMenuCommand(window, owner, "Workspace", "\u5de5\u4f5c\u533a");
    }

    private static bool PostVerifiedMenuCommand(IntPtr window, uint commandId, uint verifiedId) {
        if (commandId == 0 || commandId != verifiedId) return false;
        // Menu invocation uses a zero high word and zero lParam. Muda resolves the low-word ID.
        return PostMessage(window, MenuCommand, new IntPtr((int)commandId), IntPtr.Zero);
    }

    public static bool PostQuitMenuCommand(IntPtr window, uint owner, uint commandId) {
        return PostVerifiedMenuCommand(window, commandId, FindQuitMenuCommand(window, owner));
    }

    public static bool PostWorkspaceMenuCommand(IntPtr window, uint owner, uint commandId) {
        return PostVerifiedMenuCommand(window, commandId, FindWorkspaceMenuCommand(window, owner));
    }
}

public static class PanWatchCsvReadback {
    private const int ReadOnly = 1;
    private const int SqliteRow = 100;

    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_open_v2(byte[] path, out IntPtr database, int flags, IntPtr vfs);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_close(IntPtr database);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_prepare_v2(IntPtr database, byte[] sql, int length, out IntPtr statement, IntPtr tail);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_bind_text(IntPtr statement, int index, byte[] text, int length, IntPtr destructor);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_step(IntPtr statement);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_column_int(IntPtr statement, int column);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    private static extern int sqlite3_finalize(IntPtr statement);

    private static bool IsBusy(int code) { return code == 5 || code == 6; }

    public static int MatchingCount(string path, string account) {
        IntPtr database = IntPtr.Zero;
        IntPtr statement = IntPtr.Zero;
        const string query = "SELECT COUNT(*), COUNT(CASE WHEN s.name = 'Windows QA Position' " +
            "AND p.quantity = 100 AND p.cost_price = 12.25 THEN 1 END) " +
            "FROM positions p JOIN stocks s ON p.stock_id = s.id JOIN accounts a ON p.account_id = a.id " +
            "WHERE a.name = ?1 AND s.symbol = '600987' AND s.market = 'CN'";
        try {
            int code = sqlite3_open_v2(Encoding.UTF8.GetBytes(path + "\0"), out database, ReadOnly, IntPtr.Zero);
            if (IsBusy(code)) return -1;
            if (code != 0) throw new InvalidOperationException("Read-only SQLite open failed: " + code);
            code = sqlite3_prepare_v2(database, Encoding.UTF8.GetBytes(query + "\0"), -1, out statement, IntPtr.Zero);
            if (IsBusy(code)) return -1;
            if (code != 0) throw new InvalidOperationException("Preparing synthetic SQLite readback failed: " + code);
            byte[] accountBytes = Encoding.UTF8.GetBytes(account);
            code = sqlite3_bind_text(statement, 1, accountBytes, accountBytes.Length, new IntPtr(-1));
            if (code != 0) throw new InvalidOperationException("Binding synthetic SQLite account failed: " + code);
            code = sqlite3_step(statement);
            if (IsBusy(code)) return -1;
            if (code != SqliteRow) throw new InvalidOperationException("Synthetic SQLite readback failed: " + code);
            int rows = sqlite3_column_int(statement, 0);
            if (rows > 1 || sqlite3_column_int(statement, 1) != rows)
                throw new InvalidOperationException("Synthetic SQLite row has unexpected persisted fields or duplicates");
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
    $report.installer_sha256 = Hash-File $installer
    $signature = Get-AuthenticodeSignature -LiteralPath $installer
    $report.authenticode = [string]$signature.Status
    Require ($report.authenticode -ceq 'NotSigned') 'Preview installer Authenticode status differs from the approved unsigned policy'
    $report.checks.installer_authenticode_not_signed = 'PASS'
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
    foreach ($name in @('source_commit','version','candidate','frontend_sha256','capability_contract_sha256','server_compatibility_version')) {
        Require ([string]$identity.$name -ceq [string]$inputManifest.$name) "Installed identity does not match candidate manifest $name"
    }
    $front = Get-FrontendHash $static
    Require ($front.sha256 -ceq $inputManifest.frontend_sha256) 'Installed frontend fails canonical all-file SHA-256'
    $script:indexSha = Hash-File (Join-Path $static 'index.html')
    $report.identity = $identity | Select-Object source_commit,version,candidate,frontend_sha256,capability_contract_sha256,server_compatibility_version
    $report.frontend_files = $front.files
    $report.checks.exact_nsis_and_resources = 'PASS'

    $localUser = 'qa-local'
    $remoteUser = 'qa-remote'
    $localPassword = [Guid]::NewGuid().ToString('N')
    $remotePassword = [Guid]::NewGuid().ToString('N')
    $localAccount = "QA Windows Local $($run.Substring(0, 8))"
    $remoteAccount = "QA Windows Remote $($run.Substring(0, 8))"
    $remoteProfile = Join-Path $root 'remote-profile'

    Stage 'local-chooser-and-no-key'
    $local = Launch-App
    Activate (Wait-Control $local '^Open workspace$' 'Button')
    $localWorkspace = Get-Workspace $localProfile 'local'
    Stage 'local-same-origin-http'
    $report.loopback = Assert-Loopback $localWorkspace
    $report.checks.normal_chooser_and_same_origin = 'PASS'
    Stage 'local-workspace-onboarding'
    Setup-Login $local $localUser $localPassword
    Assert-Watchlist $local
    $report.checks.local_no_key_stock_list = 'PASS'

    Stage 'local-account-close-and-quit'
    Add-Account $local $localAccount
    $report.checks.local_account_write = 'PASS'
    Stage 'local-csv-import'
    Import-SyntheticCsv $local $localProfile $localAccount
    $report.checks.local_csv_preview_apply = 'PASS'
    if (-not $report.local_csv.post_confirm_ui.import_dialog_observed) {
        try { Capture-Window $local 'local-csv-window.png' }
        catch { Write-Warning 'Could not capture the synthetic CSV portfolio workspace.' }
    }
    Stage 'local-hide-reopen-quit'
    $localWorker = Wait-For 'owned packaged backend' { Get-Worker $local }
    $window = Wait-For 'visible local workbench before close' { Get-Window $local }
    $handle = [IntPtr]$window.Current.NativeWindowHandle
    Require ([PanWatchCandidateWindow]::PostMessage($handle, 0x10, [IntPtr]::Zero, [IntPtr]::Zero)) 'Could not send normal window close'
    [void](Wait-For 'window hidden with a running sidecar' {
        $local.Refresh()
        if ($local.HasExited) { throw 'Closing the window exited the launcher' }
        if (-not [PanWatchCandidateWindow]::IsWindowVisible($handle)) {
            if (Get-Process -Id $localWorker.ProcessId -ErrorAction SilentlyContinue) { $true }
        }
    })
    $duplicate = Launch-App
    [void](Wait-For 'second launch reactivated the original window' {
        $duplicate.Refresh()
        if ($duplicate.HasExited -and [PanWatchCandidateWindow]::IsWindowVisible($handle)) { Get-Window $local }
    })
    Require ($localWorkspace.port -eq (Get-Workspace $localProfile 'local').port) 'Second launch changed the active local workspace port'
    $report.checks.close_hides_and_second_launch_reopens = 'PASS'
    Quit-Normally $local $localWorker.ProcessId
    $report.checks.local_explicit_quit_and_sidecar_exit = 'PASS'

    Stage 'local-restart-readback'
    $local = Launch-App
    Open-Portfolio $local $localUser $localPassword
    [void](Wait-Control $local ('^' + [Regex]::Escape($localAccount) + '$'))
    Wait-LocalCsvCount $localProfile $localAccount 1
    $report.local_csv.retained_after_normal_restart = $true
    $report.local_csv.post_restart_ui = Observe-CsvVisualState $local
    $report.checks.local_csv_restart_readback = 'PASS'
    Publish-LocalCsvCheckpoint
    Require (Test-Path -LiteralPath (Join-Path $localProfile 'data\panwatch.db') -PathType Leaf) 'Local restart did not retain the business database'
    Capture-Window $local 'local-account-window.png'
    $worker = Wait-For 'owned packaged backend after local restart' { Get-Worker $local }
    Quit-Normally $local $worker.ProcessId
    $report.checks.local_restart_account_readback = 'PASS'

    Stage 'remote-https-chooser-and-no-key'
    Assert-File (Join-Path $PSScriptRoot 'qa-ca.pem') $inputManifest.remote_ca_sha256 'One-run test CA'
    $uri = [Uri]$inputManifest.remote_origin
    Require ($uri.Scheme -ceq 'https' -and $uri.Host -ceq '10.0.2.100' -and $uri.Port -eq 8443 -and
        -not $uri.UserInfo -and $uri.AbsolutePath -eq '/' -and -not $uri.Query -and -not $uri.Fragment) 'Remote fixture must be the restricted QEMU forwarding address'
    $env:SSL_CERT_FILE = Join-Path $PSScriptRoot 'qa-ca.pem'
    $remote = Launch-App $remoteProfile
    Choose-Remote $remote
    $remoteWorkspace = Get-Workspace $remoteProfile 'remote'
    Setup-Login $remote $remoteUser $remotePassword
    [void](Assert-Loopback $remoteWorkspace)
    Assert-Watchlist $remote
    Add-Account $remote $remoteAccount
    Assert-RemoteProfile $remoteProfile $remoteWorkspace
    $worker = Wait-For 'owned packaged HTTPS gateway' { Get-Worker $remote }
    Quit-Normally $remote $worker.ProcessId
    $report.checks.real_https_setup_and_account_write = 'PASS'

    Stage 'remote-restart-readback'
    $remote = Launch-App $remoteProfile
    Open-Portfolio $remote $remoteUser $remotePassword
    [void](Wait-Control $remote ('^' + [Regex]::Escape($remoteAccount) + '$'))
    Capture-Window $remote 'remote-account-window.png'
    $worker = Wait-For 'owned packaged HTTPS gateway after remote restart' { Get-Worker $remote }
    Quit-Normally $remote $worker.ProcessId
    Assert-RemoteProfile $remoteProfile $remoteWorkspace
    $report.remote_account = $remoteAccount
    $report.checks.remote_restart_account_readback = 'PASS'
    $report.checks.remote_no_local_business_data = 'PASS'
    Publish-CoreReceipt
    if ($inputManifest.extended) {
        Stage 'remembered-local-port-conflict'
        $local = Check-PortConflict $localProfile $localWorkspace $localUser $localPassword $localAccount
        $worker = Wait-For 'local backend after port recovery' { Get-Worker $local }
        Quit-Normally $local $worker.ProcessId
        $report.checks.remembered_local_port_conflict_recovery = 'PASS'

        Stage 'same-profile-workspace-session-isolation'
        Assert-SameProfileSwitch $localProfile $localUser $localPassword $remoteUser $remotePassword $localAccount $remoteAccount
        $report.checks.same_profile_workspace_session_isolation = 'PASS'
    }
    $report.result = 'PASS'
    Stage 'complete'
    if ($runMaintenance) {
        Require ($inputManifest.extended -eq $true) 'Combined validation requires all M1 desktop checks before maintenance'
        $m2Publish = (New-Item -Path (Join-Path $root 'publish-m2') -ItemType Directory).FullName
        Copy-Item -LiteralPath (Join-Path $publish 'windows-guest-check.json') -Destination $m2Publish
        $m2Report = [ordered]@{
            protocol = 'panwatch-windows-m2'
            role = 'windows11-x64-m2-candidate'
            run = $run
            manifest_sha256 = $report.manifest_sha256
            result = 'FAIL'
            stage = 'starting'
            launcher_sha256 = $report.launcher_sha256
            backend_sha256 = $report.backend_sha256
            installation = $report.installation
            identity = $report.identity
            frontend_files = $report.frontend_files
            checks = [ordered]@{
                windows_11_24h2_x64 = 'PASS'
                exact_nsis_and_resources = 'PASS'
            }
        }
        Publish-Receipt
        $phase = 'm2'
        $publish = $m2Publish
        $report = $m2Report
        Write-Frame "START $run"
        . $m2ProbePath
        Invoke-M2 $registeredPath $installer $localProfile $localUser $localPassword
        $report.result = 'PASS'
        Stage 'complete'
    }
} catch {
    # Only authored validation messages and exception type. Never serialize credentials, request headers, or raw logs.
    $report.result = 'FAIL'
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
