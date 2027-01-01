param([Parameter(Mandatory)][string]$InputRoot, [Parameter(Mandatory)][string]$Report, [switch]$Chooser, [switch]$AuthSetup, [switch]$RetryChallenge)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$source = '4b2dffee2bd5294635c3a30db0dd83d3438e351e'
$version = '0.2.0-rc.4'
$installerSha = 'c3586f1b3a7ceb04d786f6dc5aa0e5a43e0566779190c2c238debd2f33295baa'
$manifestSha = '73fb6e6043e2863bd4b8cd18fa5d51c2bb45a03b2037a8ac3beb33bd69041b2f'
$receipt = [ordered]@{
  os = (Get-CimInstance Win32_OperatingSystem).Caption
  image_version = $env:ImageVersion
  source_commit = $source
  version = $version
  producer_artifact = 18412115631
  producer_run = 53161708855
  verified_archive_sha256 = '937d3f8d0272c47fbc08fdf9824e191b73e51319bab54ef1f50d116fa7a4694c'
  scope = if ($RetryChallenge) { 'server_2025_exact_lite_saved_remote_version_retry' } elseif ($AuthSetup) { 'server_2025_native_react_auth_with_synthetic_https' } elseif ($Chooser) { 'server_2025_prior_local_chooser_native_qa' } else { 'server_2025_preseeded_remote_native_qa' }
}
$work = Join-Path $env:RUNNER_TEMP ('panwatch-lite-probe-' + [Guid]::NewGuid().ToString('N'))
$fixture = $null
$thumbprint = $null
$rootImported = $false
$certificate = $null

function Require($Condition, [string]$Category) {
  if (-not $Condition) { throw [InvalidOperationException]::new($Category) }
}
function Hash-File([string]$Path) {
  (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
function New-ProbePort {
  $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
  $listener.Start()
  try { [int]$listener.LocalEndpoint.Port } finally { $listener.Stop() }
}
function Read-Status([int]$Port, [string]$Path) {
  $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:${Port}$Path")
  $request.Proxy = $null
  $request.KeepAlive = $false
  $request.Timeout = 800
  $request.ReadWriteTimeout = 2000
  try { $response = $request.GetResponse() }
  catch [Net.WebException] { $response = $_.Exception.Response }
  if (-not $response) { return @{ status = 0 } }
  try {
    $state = @{ status = [int]$response.StatusCode }
    if ($state.status -eq 200 -and $Path -eq '/') {
      $sha = [Security.Cryptography.SHA256]::Create()
      try {
        $digest = [Convert]::ToHexString($sha.ComputeHash($response.GetResponseStream())).ToLowerInvariant()
        $state.matches_installed_index = ($digest -ceq $indexSha)
      } finally { $sha.Dispose() }
    }
    return $state
  } finally { $response.Dispose() }
}
function Read-Events([string]$Name) {
  $events = @(Get-Content -LiteralPath (Join-Path $work 'events.txt') -ErrorAction SilentlyContinue |
       Where-Object { $_ -ceq $Name })
  $events.Count
}
function Start-Native([int]$DebugPort, $State) {
  $app = [Diagnostics.ProcessStartInfo]::new($launcher)
  $app.UseShellExecute = $false
  $app.WorkingDirectory = $profile
  $app.RedirectStandardOutput = $true
  $app.RedirectStandardError = $true
  foreach ($name in @('PANWATCH_M0_SMOKE','PANWATCH_M0_REMOTE_ORIGIN','PANWATCH_DESKTOP_RUNTIME','PANWATCH_DESKTOP_TEST_PROFILE')) {
    [void]$app.Environment.Remove($name)
  }
  if (-not $RetryChallenge) { $app.Environment['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = "--remote-debugging-port=$DebugPort --remote-debugging-address=127.0.0.1" }
  [void]$app.ArgumentList.Add('--desktop-test-profile')
  [void]$app.ArgumentList.Add($profile)
  $process = [Diagnostics.Process]::Start($app)
  $State.stdout_drain = $process.StandardOutput.ReadToEndAsync()
  $State.stderr_drain = $process.StandardError.ReadToEndAsync()
  $process
}
function Native-Quit([Diagnostics.Process]$Process) {
  if ($Process.HasExited) { return $false }
  $Process.Refresh()
  $handle = $Process.MainWindowHandle
  $command = [PanWatchCandidateWindow]::FindQuitMenuCommand($handle, [uint32]$Process.Id)
  ([PanWatchCandidateWindow]::PostQuitMenuCommand($handle, [uint32]$Process.Id, $command) -and $Process.WaitForExit(7000))
}
function Read-SharedPreferences {
  $sharing = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
  $file = [IO.File]::Open($seedFile, [IO.FileMode]::Open, [IO.FileAccess]::Read, $sharing)
  try {
    $reader = [IO.StreamReader]::new($file)
    try { $reader.ReadToEnd() | ConvertFrom-Json }
    finally { $reader.Dispose() }
  } finally { $file.Dispose() }
}
function Invoke-Chooser([Diagnostics.Process]$App, [switch]$InspectOnly) {
  $helper = Join-Path $PSScriptRoot 'rc3-windows-lite-chooser-uia.ps1'
  $args = @('-NoProfile', '-STA', '-File', $helper, '-LauncherId', $App.Id, '-Origin', $origin)
  if ($InspectOnly) { $args += '-InspectOnly' }
  $raw = & powershell.exe @args
  if ($LASTEXITCODE -ne 0) { return @{ helper_exit_code = $LASTEXITCODE } }
  $raw | ConvertFrom-Json
}
function Test-Launch([string]$Stage, [string]$Operation, [switch]$UseChooser) {
  $receipt.stage = $Stage
  Write-Host "Begin $Stage"
  $state = [ordered]@{ started = $false }
  $receipt[$Stage] = $state
  $priorVersions = Read-Events 'version'
  $debugPort = New-ProbePort
  $drains = @{}
  $process = Start-Native $debugPort $drains
  $state.started = $true
  $currentPort = $port
  $currentId = $id
  try {
    if ($UseChooser) {
      $state.chooser_automation = Invoke-Chooser $process
      Require ($state.chooser_automation.retained_label -and $state.chooser_automation.address_exact_readback -and
               $state.chooser_automation.invoke_returned) 'chooser_value_or_invoke_not_verified'
      $currentPort = 0
      $currentId = $null
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    do {
      if ($process.HasExited) { break }
      $process.Refresh()
      $main = $process.MainWindowTitle -ceq 'PanWatch' -and $process.MainWindowHandle -ne 0
      if ($UseChooser -and $currentPort -eq 0) {
        $saved = Read-SharedPreferences
        $remote = $saved.workspaces | Where-Object {
          $_.id -ceq $saved.active -and $_.id -cne $id -and $_.selection.mode -ceq 'remote' -and
          $_.selection.origin -ceq $origin -and [int]$_.port -ge 1 -and [int]$_.port -le 65535
        } | Select-Object -First 1
        if ($remote) { $currentPort = [int]$remote.port; $currentId = [string]$remote.id }
      }
      if ($currentPort -gt 0) { $root = Read-Status $currentPort '/' }
      if ($main -and $root.status -eq 200) { break }
      Start-Sleep -Milliseconds 220
    } while ($clock.Elapsed.TotalSeconds -lt 35)
    $state.elapsed_ms = $clock.ElapsedMilliseconds
    $state.main_window = [bool]$main
    $state.workspace_chooser = ($process.MainWindowTitle -match 'Workspace|\u5de5\u4f5c\u533a')
    $state.root = $root
    $state.upstream_version_probes = (Read-Events 'version') - $priorVersions
    if ($UseChooser) {
      $state.new_remote_persisted = $currentPort -gt 0 -and [bool]$currentId
      if (-not $state.main_window -and -not $process.HasExited) {
        $state.chooser_after_submit = Invoke-Chooser $process -InspectOnly
      }
    }
    Require ($state.main_window -and $root.matches_installed_index) 'exact_native_window_or_index_missing'
    $state.sessionless_health = (Read-Status $currentPort '/_desktop/health').status
    $state.listener_owned_by_launcher = [bool](Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $currentPort -State Listen -ErrorAction SilentlyContinue | Where-Object OwningProcess -eq $process.Id)
    $state.local_worker_present = [bool](Get-CimInstance Win32_Process -Filter "ParentProcessId = $($process.Id)" | Where-Object Name -ieq 'panwatch-m0.exe')
    $saved = Read-SharedPreferences
    $matching = @($saved.workspaces | Where-Object { $_.id -ceq $currentId -and $_.port -eq $currentPort -and
                         $_.selection.mode -ceq 'remote' -and $_.selection.origin -ceq $origin })
    $state.same_saved_workspace = $saved.active -ceq $currentId -and $matching.Count -eq 1
    $db = Join-Path $profile 'data/panwatch.db'
    $state.local_db_present = Test-Path -LiteralPath $db
    if ($UseChooser) {
      $state.prior_local_settings_retained = [bool]($saved.workspaces | Where-Object {
        $_.id -ceq $id -and $_.port -eq $port -and $_.selection.mode -ceq 'local'
      } | Select-Object -First 1)
      $state.local_db_unchanged = $state.local_db_present -and (Hash-File $db) -ceq $originalDbSha
      $dbInvariant = $state.prior_local_settings_retained -and $state.local_db_unchanged
    } else { $dbInvariant = -not $state.local_db_present }
    Require ($state.upstream_version_probes -ge 1 -and $state.sessionless_health -eq 403 -and
             $state.listener_owned_by_launcher -and -not $state.local_worker_present -and
             $dbInvariant -and $state.same_saved_workspace) 'incomplete_remote_launch_invariants'
    if ($AuthSetup) {
      $receipt.stage = 'react_auth_setup'
      $helper = Join-Path $PSScriptRoot 'rc3-windows-lite-auth-uia.ps1'
      $ui = & powershell.exe -NoProfile -STA -File $helper -LauncherId $process.Id -Fixture (Join-Path $work 'auth-ui.json')
      Require ($LASTEXITCODE -eq 0) 'react_setup_ui_helper_failed'
      $state.react_auth = $ui | ConvertFrom-Json
      $state.auth_status_uninitialized = Read-Events 'auth_status_uninitialized'
      $state.auth_setup_exact_200 = Read-Events 'auth_setup_exact_200'
      $state.auth_setup_rejected = Read-Events 'auth_setup_rejected'
      $state.auth_followup_bearer_200 = Read-Events 'auth_followup_bearer_200'
      $state.auth_followup_rejected = Read-Events 'auth_followup_rejected'
      Require ($state.react_auth.real_setup_heading -and $state.react_auth.all_inputs_match_before_submit -and
               $state.react_auth.invoke_returned -and $state.auth_status_uninitialized -ge 1 -and
               $state.auth_setup_exact_200 -eq 1 -and $state.auth_followup_bearer_200 -ge 1) 'react_setup_post_or_authenticated_followup_missing'
    }
    if (-not $UseChooser -and -not $RetryChallenge -and (Get-Command node -ErrorAction SilentlyContinue)) {
      try {
        $result = & node (Join-Path $PSScriptRoot 'rc3-windows-lite-remote-host.mjs') $debugPort $port $Operation 2>$null
        $state.renderer_account_check = if ($result -cmatch '^(pass|probe_returned_false|no_devtools_target|devtools_error)$') { $result } else { 'probe_failed' }
      } catch { $state.renderer_account_check = 'probe_failed' }
    }
  } finally {
    $state.normal_menu_quit = Native-Quit $process
    if (-not $process.HasExited) {
      $process.Kill($true)
      [void]$process.WaitForExit(5000)
      $state.cleanup_forced = $true
    }
    if ($process.HasExited) { $state.exit_code = $process.ExitCode }
    $state.listener_closed = ($currentPort -gt 0 -and (Read-Status $currentPort '/').status -eq 0 -and
        -not (Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $currentPort -State Listen -ErrorAction SilentlyContinue))
    $process.Dispose()
  }
  Require ($state.normal_menu_quit -and $state.exit_code -eq 0 -and $state.listener_closed) 'native_quit_not_confirmed'
}

try {
  New-Item -ItemType Directory -Path $work | Out-Null
  Add-Type -Path (Join-Path $PSScriptRoot 'desktop-lite-full-diagnostic-window.cs')
  $receipt.stage = 'install'
  Write-Host 'Verify exact bytes and install Lite'
  $candidate = @(Get-ChildItem -LiteralPath $InputRoot -Filter 'PanWatch-Lite-Windows-x64-setup.exe' -File -Recurse)
  Require ($candidate.Count -eq 1) 'expected_one_lite_installer'
  $manifestFile = Join-Path $candidate[0].DirectoryName 'windows-candidate.json'
  Require ((Hash-File $manifestFile) -ceq $manifestSha) 'producer_manifest_sha_mismatch'
  $artifact = Get-Content -LiteralPath $manifestFile -Raw -Encoding UTF8 | ConvertFrom-Json
  Require ($artifact.source_commit -ceq $source -and $artifact.version -ceq $version -and
           $artifact.edition -ceq 'lite' -and $artifact.os -ceq 'windows' -and $artifact.arch -ceq 'x86_64' -and
           $artifact.signed -eq $false -and $artifact.assets.'PanWatch-Lite-Windows-x64-setup.exe' -ceq $installerSha -and
           (Hash-File $candidate[0].FullName) -ceq $installerSha) 'unexpected_producer_lite_artifact'
  $receipt.installer_sha256 = $installerSha
  $receipt.producer_manifest_sha256 = $manifestSha
  $installed = Join-Path $env:LOCALAPPDATA 'PanWatch'
  Require (-not (Test-Path -LiteralPath $installed)) 'runner_application_directory_not_empty'
  $setup = Start-Process -FilePath $candidate[0].FullName -ArgumentList '/S' -PassThru
  if (-not $setup.WaitForExit(55000)) {
    $setup.Kill($true)
    throw [InvalidOperationException]::new('nsis_timeout')
  }
  $receipt.nsis_exit = $setup.ExitCode
  Require ($setup.ExitCode -eq 0) 'nsis_failed'
  $identity = Get-Content -LiteralPath (Join-Path $installed 'identity.json') -Raw -Encoding UTF8 | ConvertFrom-Json
  Require ($identity.source_commit -ceq $source -and $identity.version -ceq $version -and
           $identity.edition -ceq 'lite' -and $identity.frontend_sha256 -ceq $artifact.frontend_sha256 -and
           $identity.server_compatibility_version -ceq '0.27.0') 'installed_identity_mismatch'
  $launcher = Join-Path $installed 'PanWatch.exe'
  $receipt.launcher_sha256 = Hash-File $launcher
  Require ($receipt.launcher_sha256 -ceq $artifact.launcher_sha256) 'installed_launcher_sha_mismatch'
  $indexSha = Hash-File (Join-Path $installed 'static/index.html')
  $receipt.index_sha256 = $indexSha
  $receipt.backend_directory_present = Test-Path -LiteralPath (Join-Path $installed 'backend')
  Require (-not $receipt.backend_directory_present) 'unexpected_python_backend'

  $receipt.stage = 'trusted_fixture'
  Write-Host 'Start disposable loopback HTTPS and register its test issuer'
  $openssl = Join-Path $env:ProgramFiles 'Git/usr/bin/openssl.exe'
  if (-not (Test-Path -LiteralPath $openssl)) { $openssl = (Get-Command openssl -ErrorAction Stop).Source }
  $python = (Get-Command python -ErrorAction Stop).Source
  $processInfo = [Diagnostics.ProcessStartInfo]::new($python)
  $processInfo.UseShellExecute = $false
  $processInfo.RedirectStandardOutput = $true
  $processInfo.RedirectStandardError = $true
  foreach ($arg in @((Join-Path $PSScriptRoot 'rc3-windows-lite-remote-host.py'), $work, $openssl)) {
    [void]$processInfo.ArgumentList.Add($arg)
  }
  $fixture = [Diagnostics.Process]::Start($processInfo)
  $fixtureDrain = @($fixture.StandardOutput.ReadToEndAsync(), $fixture.StandardError.ReadToEndAsync())
  $portPath = Join-Path $work 'port.txt'
  $deadline = [DateTime]::UtcNow.AddSeconds(25)
  while (-not (Test-Path -LiteralPath $portPath) -and -not $fixture.HasExited -and [DateTime]::UtcNow -lt $deadline) {
    Start-Sleep -Milliseconds 180
  }
  Require ((Test-Path -LiteralPath $portPath) -and -not $fixture.HasExited) 'fixture_did_not_start'
  $origin = 'https://127.0.0.1:' + (Get-Content -LiteralPath $portPath -Raw).Trim()
  $ca = Join-Path $work 'ca.pem'
  $encoded = (Get-Content -LiteralPath $ca -Raw) -replace '-----BEGIN CERTIFICATE-----|-----END CERTIFICATE-----|\s', ''
  $certificate = [Security.Cryptography.X509Certificates.X509Certificate2]::new([Convert]::FromBase64String($encoded))
  $thumbprint = $certificate.Thumbprint
  $rootPath = "Cert:/LocalMachine/Root/$thumbprint"
  Require (-not (Test-Path -LiteralPath $rootPath)) 'fixture_ca_already_present'
  $store = [Security.Cryptography.X509Certificates.X509Store]::new('Root', 'LocalMachine')
  try {
    $store.Open('ReadWrite')
    $store.Add($certificate)
    $rootImported = $true
  } finally { $store.Dispose() }
  Require (Test-Path -LiteralPath $rootPath) 'fixture_ca_import_failed'
  $receipt.fixture_scope = 'disposable_runner_root_loopback_only'

  $profile = Join-Path $work 'profile'
  New-Item -ItemType Directory -Path (Join-Path $profile 'state') -Force | Out-Null
  $seedFile = Join-Path $profile 'state/workspaces.json'
  $port = New-ProbePort
  $id = [Guid]::NewGuid().ToString()
  $selection = if ($Chooser) { @{mode='local'} } else { @{mode='remote';origin=$origin} }
  $preferences = @{version=1; active=$id; workspaces=@(@{id=$id; port=$port; selection=$selection})}
  [IO.File]::WriteAllText($seedFile, ($preferences | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
  if ($Chooser) {
    New-Item -ItemType Directory -Path (Join-Path $profile 'data') | Out-Null
    $seedDB = Join-Path $profile 'data/panwatch.db'
    & $python -c 'import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); db.execute("create table synthetic (id integer)"); db.execute("insert into synthetic values (7)"); db.commit(); db.close()' $seedDB
    Require ($LASTEXITCODE -eq 0) 'synthetic_db_seed_failed'
    $originalDbSha = Hash-File $seedDB
    Test-Launch 'native_chooser' 'none' -UseChooser
    $receipt.local_db_sha_unchanged_after_quit = (Hash-File $seedDB) -ceq $originalDbSha
    Require ($receipt.local_db_sha_unchanged_after_quit) 'local_db_changed_after_chooser'
  } elseif ($RetryChallenge) {
    Test-Launch 'native_launch' 'none'
    $receipt.delay_first_reopen_response_ms = 12000
    [IO.File]::WriteAllText((Join-Path $work 'arm-version-retry'), '')
    Test-Launch 'same_port_reopen' 'none'
    $events = @(Get-Content -LiteralPath (Join-Path $work 'retry-events.jsonl') -Encoding UTF8 |
        ForEach-Object { try { $_ | ConvertFrom-Json } catch [System.ArgumentException] {} })
    $firstRequest = @($events | Where-Object { $_.event -ceq 'request' -and $_.attempt -eq 1 })
    $secondRequest = @($events | Where-Object { $_.event -ceq 'request' -and $_.attempt -eq 2 })
    $secondResponse = @($events | Where-Object { $_.event -ceq 'reply' -and $_.attempt -eq 2 })
    $receipt.retry_challenge = [ordered]@{
      first_request_observed = $firstRequest.Count -eq 1
      second_request_observed = $secondRequest.Count -eq 1
      second_reply_observed = $secondResponse.Count -eq 1
      second_request_since_first_ms = $secondRequest[0].since_first_ms
      second_reply_since_first_ms = $secondResponse[0].since_first_ms
      second_reply_before_first_delay_ended = $secondResponse.Count -eq 1 -and $secondResponse[0].since_first_ms -lt 12000
    }
    Require ($receipt.retry_challenge.first_request_observed -and $receipt.retry_challenge.second_request_observed -and
             $receipt.retry_challenge.second_reply_before_first_delay_ended -and
             $receipt.retry_challenge.second_request_since_first_ms -ge 7000) 'delayed_version_retry_not_observed'
  } else {
    Test-Launch 'native_launch' 'write'
    $receipt.account_write_after_first_exit = Read-Events 'account_write'
    Test-Launch 'same_port_reopen' 'read'
    $receipt.account_reads = Read-Events 'account_read'
    $receipt.renderer_post_exit_readback = $receipt.native_launch.renderer_account_check -ceq 'pass' -and
        $receipt.same_port_reopen.renderer_account_check -ceq 'pass' -and $receipt.account_write_after_first_exit -ge 1
  }
  $receipt.unexpected_upstream_html_or_asset_requests = Read-Events 'unexpected_ui_request'
  Require ($receipt.unexpected_upstream_html_or_asset_requests -eq 0) 'unexpected_upstream_ui_fetch'
  $receipt.result = 'PASS'
} catch {
  $receipt.result = 'FAIL'
  $receipt.failure_category = if ($_.Exception.Message -cmatch '^[a-z0-9_]{1,80}$') { $_.Exception.Message } else { $_.Exception.GetType().Name }
  $receipt.failure_line = $_.InvocationInfo.ScriptLineNumber
} finally {
  if ($fixture) {
    if (-not $fixture.HasExited) { $fixture.Kill($true); [void]$fixture.WaitForExit(5000) }
    $fixture.Dispose()
  }
  $temporaryCredentials = Join-Path $work 'auth-ui.json'
  if (Test-Path -LiteralPath $temporaryCredentials) { Remove-Item -LiteralPath $temporaryCredentials -Force }
  if ($rootImported) {
    try {
      $store = [Security.Cryptography.X509Certificates.X509Store]::new('Root', 'LocalMachine')
      try {
        $store.Open('ReadWrite')
        $store.Remove($certificate)
      } finally { $store.Dispose() }
      $receipt.fixture_ca_removed = -not (Test-Path -LiteralPath $rootPath)
    } catch {
      $receipt.fixture_ca_removed = $false
      $receipt.fixture_cleanup_error = $_.Exception.GetType().Name
    }
    if (-not $receipt.fixture_ca_removed) { $receipt.result = 'FAIL' }
  }
  if ($certificate) { $certificate.Dispose() }
  $payload = $receipt | ConvertTo-Json -Depth 12
  [IO.File]::WriteAllText($Report, $payload + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
  Write-Host $payload
}
if ($receipt.result -ne 'PASS') { throw 'RC3 Lite hosted remote diagnostic failed' }
