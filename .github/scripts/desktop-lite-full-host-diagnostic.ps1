param([Parameter(Mandatory)][string]$InputRoot, [Parameter(Mandatory)][string]$OutputRoot)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$source = '2900a7dd7d9e48ae7e063ef65452fabdb404cada'
$version = '0.2.0-rc.2'
$installerSha = '3bc82de382fdb86ea5ee9e5815b2bd4dc3bfd1f20e0b93e64cd40e042de18283'
$launcherSha = '7d0793a51c1cced57c5458ced54a28ad4fe20826742221029c564ee5ec5d3d56'
$backendSha = '1ea2ebd3c688b13dc58440c5554a24c9f19b50835c8745222ac8e71b33c7e47a'
$report = [ordered]@{
    os = (Get-CimInstance Win32_OperatingSystem).Caption
    version = $version
    source_commit = $source
    original_artifact = 18404028503
    original_build_run = 53143646423
}
New-Item -ItemType Directory -Path $OutputRoot -Force | Out-Null
$work = Join-Path $env:RUNNER_TEMP ('panwatch-host-probe-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null

function Require($Condition, [string]$Category) {
    if (-not $Condition) { throw [InvalidOperationException]::new($Category) }
}

function Hash-File([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function New-ProbePort {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    try { return [int]$listener.LocalEndpoint.Port }
    finally { $listener.Stop() }
}

function Read-Status([int]$Port, [string]$Path, [string]$LaunchSession = '') {
    $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:${Port}$Path")
    $request.Proxy = $null
    $request.Timeout = 1200
    $request.ReadWriteTimeout = 1200
    $request.KeepAlive = $false
    if ($LaunchSession) { $request.Headers['X-PanWatch-Desktop-Session'] = $LaunchSession }
    try { $response = $request.GetResponse() }
    catch [Net.WebException] { $response = $_.Exception.Response }
    if (-not $response) { return [ordered]@{status=0} }
    try {
        $state = [ordered]@{status=[int]$response.StatusCode}
        if ($state.status -eq 200 -and $Path -eq '/') {
            $sha = [Security.Cryptography.SHA256]::Create()
            try {
                $found = [Convert]::ToHexString($sha.ComputeHash($response.GetResponseStream())).ToLowerInvariant()
                $state.matches_installed_index = ($found -ceq $indexSha)
            } finally { $sha.Dispose() }
        } elseif ($state.status -eq 200 -and $Path -eq '/_desktop/health') {
            $read = [IO.StreamReader]::new($response.GetResponseStream())
            try {
                $payload = $read.ReadToEnd() | ConvertFrom-Json
                $state.service_version_matches = ($payload.serviceVersion -ceq $version)
                $state.health_ok = ($payload.status -ceq 'ok')
            } finally { $read.Dispose() }
        }
        return $state
    } finally { $response.Dispose() }
}

function Get-Markers([string]$Text) {
    return @(
        foreach ($item in ([ordered]@{
            listener_announced = 'M0_LISTENER=[0-9]+'
            lifespan_ready = 'Application startup complete'
            import_error = 'ModuleNotFoundError|ImportError|DLL load failed'
            access_error = 'PermissionError|Access is denied|WinError 5'
            database_error = 'sqlite3\.OperationalError|database is locked'
            invalid_frontend_path = 'The frozen runtime must use its installed frontend'
            frontend_missing = 'The desktop frontend is unavailable'
            session_required = 'The desktop host must provide a workspace session'
            already_open = 'existing workspace|already open|another PanWatch'
            bind_conflict = 'WSAEADDRINUSE|WinError 10048|address already in use'
            traceback = 'Traceback \(most recent call last\)'
        }).GetEnumerator()) {
            if ($Text -match $item.Value) { $item.Key }
        }
    )
}

function Start-Probe([string]$Executable, [string[]]$Arguments, [string]$Directory, [hashtable]$Environment) {
    $info = [Diagnostics.ProcessStartInfo]::new($Executable)
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.WorkingDirectory = $Directory
    foreach ($item in $Arguments) { [void]$info.ArgumentList.Add($item) }
    foreach ($key in @('PANWATCH_DESKTOP_RUNTIME','PANWATCH_DESKTOP_SESSION','PANWATCH_M0_SMOKE','PANWATCH_M0_REMOTE_ORIGIN','PANWATCH_DESKTOP_TEST_PROFILE')) {
        [void]$info.Environment.Remove($key)
    }
    foreach ($pair in $Environment.GetEnumerator()) { $info.Environment[$pair.Key] = [string]$pair.Value }
    return [Diagnostics.Process]::Start($info)
}

function Close-Probe([Diagnostics.Process]$Process, [bool]$IsLauncher) {
    if ($Process.HasExited) { return 'already_exited' }
    if ($IsLauncher) {
        $Process.Refresh()
        $command = [PanWatchCandidateWindow]::FindQuitMenuCommand($Process.MainWindowHandle, [uint32]$Process.Id)
        if ([PanWatchCandidateWindow]::PostQuitMenuCommand($Process.MainWindowHandle, [uint32]$Process.Id, $command) -and
            $Process.WaitForExit(7000)) { return 'normal_native_quit' }
    } else {
        try {
            $Process.StandardInput.WriteLine('stop')
            $Process.StandardInput.Dispose()
        } catch [IO.IOException] { }
        if ($Process.WaitForExit(7000)) { return 'controlled_stop' }
    }
    if (-not $Process.HasExited) {
        $Process.Kill($true)
        [void]$Process.WaitForExit(4500)
    }
    return 'isolated_pid_tree_stopped'
}

function Get-WindowState([Diagnostics.Process]$Process) {
    $Process.Refresh()
    if ($Process.HasExited) { return [ordered]@{kind='exited'} }
    $title = $Process.MainWindowTitle
    $kind = if ($title -match '(?i)workspace|\u5de5\u4f5c\u533a') { 'chooser' }
        elseif ($title -eq 'PanWatch') { 'main' } elseif ($title) { 'other' } else { 'missing' }
    $answer = [ordered]@{kind=$kind; main_window_present=($Process.MainWindowHandle -ne 0)}
    if ($kind -eq 'chooser') {
        try {
            Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
            $tree = [Windows.Automation.AutomationElement]::FromHandle($Process.MainWindowHandle)
            $names = @($tree.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition) |
                ForEach-Object { $_.Current.Name })
            $answer.chooser_categories = @(
                foreach ($item in ([ordered]@{
                    port_busy = 'port is already in use'
                    settings_invalid = 'settings could not be read'
                    launch_failed = 'could not open the workspace|could not start the workspace'
                    webview_failed = 'could not open the installed workspace'
                    settings_write_failed = 'could not save the workspace'
                    starting = 'Opening your workspace|starting'
                    ready_to_choose = '^Open workspace$'
                }).GetEnumerator()) {
                    if ($names -match $item.Value) { $item.Key }
                }
            )
        } catch { $answer.window_probe_error = $_.Exception.GetType().Name }
    }
    return $answer
}

function Invoke-Probe([string]$Name) {
    $port = New-ProbePort
    $profile = Join-Path $work $Name
    $id = [Guid]::NewGuid().ToString()
    $environment = @{ APP_VERSION = $version }
    $category = [ordered]@{mode=$Name}
    New-Item -ItemType Directory -Path (Join-Path $profile 'state') -Force | Out-Null
    $seedFile = Join-Path $profile 'state/workspaces.json'
    $desktop = $Name -eq 'native_launcher'
    $launchSession = ''
    $target = '/api/health'
    if ($desktop) {
        $seed = @{version=1;active=$id;workspaces=@(@{id=$id;selection=@{mode='local'};port=$port})}
        [IO.File]::WriteAllText($seedFile, ($seed | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
        $process = Start-Probe $launcher @('--desktop-test-profile',$profile) $profile $environment
        $target = '/'
    } else {
        $arguments = @('--data-dir',(Join-Path $profile 'data'),'--port',[string]$port,
                       '--controlled-shutdown','--static-dir',$assets)
        if ($Name -eq 'direct_production') {
            $launchSession = [Guid]::NewGuid().ToString('N')
            $environment['PANWATCH_DESKTOP_RUNTIME'] = '1'
            $environment['PANWATCH_DESKTOP_SESSION'] = $launchSession
            $target = '/_desktop/health'
        } else {
            $arguments += '--offline-fixture'
        }
        $process = Start-Probe $backend $arguments $profile $environment
    }
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    try {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        $category.owned_backend_observed = $false
        do {
            if ($process.HasExited) { break }
            $category.readiness = Read-Status $port $target $launchSession
            if ($desktop -and -not $category.owned_backend_observed) {
                $child = Get-CimInstance Win32_Process -Filter "ParentProcessId = $($process.Id)" -ErrorAction SilentlyContinue |
                    Where-Object Name -ieq 'panwatch-m0.exe' | Select-Object -First 1
                $category.owned_backend_observed = [bool]$child
            }
            if ($category.readiness.status -eq 200) { break }
            Start-Sleep -Milliseconds 250
        } while ($watch.Elapsed.TotalSeconds -lt 50)
        $category.elapsed_ms = $watch.ElapsedMilliseconds
        $category.exited_before_probe_finished = $process.HasExited
        if ($category.readiness.status -eq 200) {
            $category.root = Read-Status $port '/'
            if ($Name -ne 'direct_nonproduction') {
                $category.health_without_session_status = (Read-Status $port '/_desktop/health').status
            }
        }
        $category.db_created = Test-Path -LiteralPath (Join-Path $profile 'data/panwatch.db')
        if ($desktop) {
            $category.window = Get-WindowState $process
            $saved = Get-Content -LiteralPath $seedFile -Raw | ConvertFrom-Json
            $category.same_saved_workspace = ($saved.active -ceq $id -and $saved.workspaces[0].port -eq $port)
            $listener = Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $port -State Listen -ErrorAction SilentlyContinue
            $category.listener_present = [bool]$listener
            if ($listener) {
                $owner = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)" -ErrorAction SilentlyContinue
                $category.listener_is_owned_backend = ($owner.ParentProcessId -eq $process.Id -and $owner.Name -ieq 'panwatch-m0.exe')
            }
        }
    } finally {
        $category.teardown = Close-Probe $process $desktop
        if ($process.HasExited) { $category.exit_code = $process.ExitCode }
        if ($stdout.Wait(2500) -and $stderr.Wait(2500)) {
            $category.safe_process_markers = @(Get-Markers ($stdout.Result + [Environment]::NewLine + $stderr.Result))
        }
        $childLog = Join-Path $profile "logs/$id.log"
        if (Test-Path -LiteralPath $childLog) {
            try { $category.safe_owned_backend_markers = @(Get-Markers (Get-Content -LiteralPath $childLog -Raw -ErrorAction Stop)) }
            catch { $category.owned_backend_log_error = $_.Exception.GetType().Name }
        }
        $process.Dispose()
    }
    return $category
}

try {
    Add-Type -Path (Join-Path $PSScriptRoot 'desktop-lite-full-diagnostic-window.cs')
    $candidate = @(Get-ChildItem -LiteralPath $InputRoot -Filter 'PanWatch-Full-Windows-x64-setup.exe' -File -Recurse)
    Require ($candidate.Count -eq 1) 'expected_one_full_installer'
    Require ((Hash-File $candidate[0].FullName) -ceq $installerSha) 'full_installer_hash_mismatch'
    $report.installer_sha256 = $installerSha
    $report.stage = 'install'
    $installed = Join-Path $env:LOCALAPPDATA 'PanWatch'
    Require (-not (Test-Path -LiteralPath $installed)) 'runner_application_directory_not_empty'
    $setup = Start-Process -FilePath $candidate[0].FullName -ArgumentList '/S' -PassThru -Wait
    $report.nsis_exit = $setup.ExitCode
    Require ($setup.ExitCode -eq 0) 'nsis_failed'
    $identity = Get-Content -LiteralPath (Join-Path $installed 'identity.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    Require ($identity.source_commit -ceq $source -and $identity.version -ceq $version -and
        $identity.edition -ceq 'full') 'installed_identity_mismatch'
    $launcher = Join-Path $installed 'PanWatch.exe'
    $backend = Join-Path $installed 'backend/panwatch-m0.exe'
    $assets = Join-Path $installed 'static'
    $indexSha = Hash-File (Join-Path $assets 'index.html')
    Require ((Hash-File $launcher) -ceq $launcherSha -and (Hash-File $backend) -ceq $backendSha) 'installed_binary_hash_mismatch'
    $report.launcher_sha256 = $launcherSha
    $report.backend_sha256 = $backendSha
    $report.index_sha256 = $indexSha
    foreach ($name in @('direct_nonproduction','direct_production','native_launcher')) {
        $report.stage = $name
        $report[$name] = Invoke-Probe $name
    }
    $report.result = 'DIAGNOSTIC_COMPLETE'
} catch {
    $report.result = 'DIAGNOSTIC_ERROR'
    $report.failure_category = if ($_.Exception.Message -cmatch '^[a-z0-9_]{1,80}$') { $_.Exception.Message } else { $_.Exception.GetType().Name }
    $report.failure_line = $_.InvocationInfo.ScriptLineNumber
} finally {
    $json = $report | ConvertTo-Json -Depth 15
    [IO.File]::WriteAllText((Join-Path $OutputRoot 'host-diagnostic.json'), $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
    Write-Host $json
}
