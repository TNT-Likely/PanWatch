param([Parameter(Mandatory)][string]$InputRoot, [Parameter(Mandatory)][string]$Report)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -Path (Join-Path $PSScriptRoot 'rc3-windows-lite-replacement-restart-manager.cs')
$expectedPair = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'rc3-windows-lite-replacement-input.json') -Raw | ConvertFrom-Json
$install = Join-Path $env:LOCALAPPDATA 'PanWatch'
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PanWatch'
$edgeClient = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
$bootstrap = Join-Path $env:TEMP 'MicrosoftEdgeWebview2Setup.exe'
$receipt = [ordered]@{
    source_commit = $expectedPair.source_commit
    version = $expectedPair.candidate_version
    original_producer = $expectedPair.producer_run
    original_producer_attempt = $expectedPair.producer_attempt
    original_archive = $expectedPair.artifact_id
    original_archive_sha256 = $expectedPair.artifact_sha256
    os = (Get-CimInstance Win32_OperatingSystem).Caption
    host_image_revision = $env:ImageVersion
    stage = 'verify_exact_failed_pair'
}

function Hash-File([string]$Path) {
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
}

function Demand($Condition, [string]$Category) {
    if (-not $Condition) { throw [InvalidOperationException]::new($Category) }
}

function Read-Version([string]$RegistryPath) {
    try {
        $value = Get-ItemPropertyValue -LiteralPath $RegistryPath -Name pv
        if ([string]$value -cmatch '^[0-9.]{1,32}$') { return $value }
        return 'present_unexpected_type'
    } catch { return $null }
}

function Snapshot {
    $identityPath = Join-Path $install 'identity.json'
    $launcherPath = Join-Path $install 'PanWatch.exe'
    $state = [ordered]@{
        webview2_machine32_pv = Read-Version "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$edgeClient"
        webview2_machine64_pv = Read-Version "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$edgeClient"
        webview2_current_user_pv = Read-Version "HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$edgeClient"
        app_process_count = @(Get-Process -Name PanWatch -ErrorAction SilentlyContinue).Count
        installer_profile_directory_present = Test-Path -LiteralPath $install
        backend_present = Test-Path -LiteralPath (Join-Path $install 'backend/panwatch-m0.exe')
        launcher_present = Test-Path -LiteralPath $launcherPath
        app_registration_present = Test-Path -LiteralPath $key
        bootstrap_file_present = Test-Path -LiteralPath $bootstrap
    }
    if ($state.app_registration_present) {
        $registered = Get-ItemProperty -LiteralPath $key
        $state.registered_version = if ($registered.DisplayVersion -cmatch '^[0-9.rc-]{1,32}$') {
            $registered.DisplayVersion
        } else { 'unexpected' }
    }
    if (Test-Path -LiteralPath $identityPath) {
        $id = Get-Content -LiteralPath $identityPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $state.installed_edition = if ($id.edition -in @('full','lite')) { $id.edition } else { 'unexpected' }
        $state.installed_source_matches = $id.source_commit -ceq $expectedPair.source_commit
    }
    if ($state.launcher_present) {
        $locks = [PanWatchReadOnlyRestartManager]::ProbeFile($launcherPath)
        $state.restart_manager = [ordered]@{
            query_result = $locks[0]
            required_process_records = $locks[1]
            reboot_reason_flags = $locks[2]
        }
    }
    return $state
}

function Run-Installer([string]$Installer, [bool]$WatchBootstrap) {
    $start = [Diagnostics.ProcessStartInfo]::new($Installer)
    $start.UseShellExecute = $false
    [void]$start.ArgumentList.Add('/S')
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $child = [Diagnostics.Process]::Start($start)
    $stdout = $child.StandardOutput.ReadToEndAsync()
    $stderr = $child.StandardError.ReadToEndAsync()
    $deadline = [DateTime]::UtcNow.AddSeconds(240)
    $launched = [DateTime]::UtcNow
    $bootProcess = $false
    $bootWrite = $false
    try {
        while (-not $child.WaitForExit(200) -and [DateTime]::UtcNow -lt $deadline) {
            if ($WatchBootstrap) {
                $staged = Get-Item -LiteralPath $bootstrap -ErrorAction SilentlyContinue
                if ($staged -and $staged.LastWriteTimeUtc -ge $launched.AddSeconds(-1)) { $bootWrite = $true }
                $edge = Get-Process -Name MicrosoftEdgeWebview2Setup -ErrorAction SilentlyContinue
                if ($edge) { $bootProcess = $true }
            }
        }
        if (-not $child.HasExited) {
            $child.Kill($true)
            [void]$child.WaitForExit(5000)
            throw [TimeoutException]::new('isolated_installer_timeout')
        }
        $diag = [ordered]@{
            exit_code = $child.ExitCode
            elapsed_ms = [int]([DateTime]::UtcNow - $launched).TotalMilliseconds
            new_bootstrap_file_seen = $bootWrite
            bootstrap_process_seen = $bootProcess
        }
        if ($stdout.Wait(1500) -and $stderr.Wait(1500)) {
            $text = $stdout.Result + [Environment]::NewLine + $stderr.Result
            $diag.console_categories = @(
                foreach ($marker in ([ordered]@{
                    shared_executable_running = 'PanWatch is running|permission to close|failed to kill'
                    download_or_runtime = 'webview2.*(fail|error)|failed.*webview2'
                    overwrite_open_failed = 'error opening file|unable to write'
                    downgrade = 'downgrade|newer version'
                    unable_to_uninstall = 'unable to uninstall'
                }).GetEnumerator()) {
                    if ($text -match $marker.Value) { $marker.Key }
                }
            )
        }
        return $diag
    } finally { $child.Dispose() }
}

try {
    $full = @(Get-ChildItem -LiteralPath $InputRoot -Filter 'PanWatch-Full-Windows-x64-setup.exe' -File -Recurse)
    $lite = @(Get-ChildItem -LiteralPath $InputRoot -Filter 'PanWatch-Lite-Windows-x64-setup.exe' -File -Recurse)
    Demand ($full.Count -eq 1 -and $lite.Count -eq 1) 'fixture_installer_count_invalid'
    $candidate = Join-Path $full[0].DirectoryName 'windows-candidate.json'
    Demand ((Hash-File $candidate) -ceq $expectedPair.full_manifest_sha256) 'failed_producer_manifest_mismatch'
    Demand ((Hash-File $full[0].FullName) -ceq $expectedPair.full_installer_sha256) 'failed_producer_full_mismatch'
    Demand ((Hash-File $lite[0].FullName) -ceq $expectedPair.lite_installer_sha256) 'failed_producer_lite_mismatch'
    $receipt.full_installer_sha256 = $expectedPair.full_installer_sha256
    $receipt.lite_installer_sha256 = $expectedPair.lite_installer_sha256
    $receipt.before_full = Snapshot
    Demand (-not $receipt.before_full.app_registration_present -and -not $receipt.before_full.installer_profile_directory_present) 'isolation_precondition_failed'
    $receipt.stage = 'full_install'
    $receipt.full_install = Run-Installer $full[0].FullName $false
    Demand ($receipt.full_install.exit_code -eq 0) 'full_install_failed'
    $receipt.after_full = Snapshot
    Demand ($receipt.after_full.installed_edition -ceq 'full' -and $receipt.after_full.backend_present -and
        $receipt.after_full.installed_source_matches) 'full_install_identity_mismatch'
    Demand ((Hash-File (Join-Path $install 'PanWatch.exe')) -ceq $expectedPair.full_launcher_sha256) 'full_launcher_hash_mismatch'
    $receipt.immediately_before_lite = Snapshot
    $receipt.stage = 'lite_replacement'
    $receipt.lite_install = Run-Installer $lite[0].FullName $true
    $receipt.after_lite = Snapshot
    $receipt.result = if ($receipt.lite_install.exit_code -eq 0 -and $receipt.after_lite.installed_edition -ceq 'lite' -and
        -not $receipt.after_lite.backend_present) { 'NOT_REPRODUCED' } else { 'REPRODUCED_OR_PARTIAL' }
} catch {
    $receipt.result = 'DIAGNOSTIC_ERROR'
    $receipt.failure_category = if ($_.Exception.Message -cmatch '^[a-z0-9_]{1,96}$') { $_.Exception.Message } else { $_.Exception.GetType().Name }
    $receipt.failure_line = $_.InvocationInfo.ScriptLineNumber
} finally {
    $json = $receipt | ConvertTo-Json -Depth 10
    [IO.File]::WriteAllText($Report, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
    Write-Host $json
}
