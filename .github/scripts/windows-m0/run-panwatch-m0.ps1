# Native Windows 11 x64 acceptance; run in the disposable guest only.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][string]$InstallerSha256,
    [Parameter(Mandatory = $true)][string]$SourceCommit,
    [Parameter(Mandatory = $true)][string]$FrontendSha256,
    [Parameter(Mandatory = $true)][string]$EvidenceDir,
    [int]$StartupSeconds = 240,
    [int]$NativeSeconds = 900,
    [int]$RequestSeconds = 45,
    [switch]$InstallAndLaunchOnly
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Net.Http

function Require([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Write-Json([string]$Path, $Object) {
    $json = $Object | ConvertTo-Json -Depth 14
    [IO.File]::WriteAllText($Path, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
}

function Get-CanonicalFrontend([string]$Root) {
    Require (Test-Path -LiteralPath (Join-Path $Root 'index.html') -PathType Leaf) 'Installed frontend has no index.html'
    [string[]]$paths = @(Get-ChildItem -LiteralPath $Root -Recurse -Force -File | ForEach-Object {
        $_.FullName.Substring($Root.Length + 1).Replace('\', '/')
    })
    [Array]::Sort($paths, [StringComparer]::Ordinal)
    $manifest = [Text.StringBuilder]::new()
    foreach ($path in $paths) {
        $digest = (Get-FileHash -LiteralPath (Join-Path $Root $path) -Algorithm SHA256).Hash.ToLowerInvariant()
        [void]$manifest.Append($digest).Append('  ').Append($path).Append("`n")
    }
    $hasher = [Security.Cryptography.SHA256]::Create()
    try {
        $hash = $hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($manifest.ToString()))
        return @{ files = $paths.Count; sha256 = [BitConverter]::ToString($hash).Replace('-', '').ToLowerInvariant() }
    } finally { $hasher.Dispose() }
}

function Start-Backend([string[]]$Arguments) {
    $start = [Diagnostics.ProcessStartInfo]::new($backend)
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.RedirectStandardInput = $true
    $start.WorkingDirectory = $evidence
    $start.Arguments = ($Arguments | ForEach-Object {
        Require (-not $_.Contains('"')) 'Double quotes are unsupported in audit paths'
        '"' + $_ + '"'
    }) -join ' '
    foreach ($key in @('PYTHONHOME', 'PYTHONPATH', 'FONTCONFIG_FILE', 'WEASYPRINT_DLL_DIRECTORIES', 'PLAYWRIGHT_BROWSERS_PATH')) {
        $start.EnvironmentVariables.Remove($key)
    }
    $process = [Diagnostics.Process]::Start($start)
    return @{
        process = $process
        stdout = $process.StandardOutput.ReadToEndAsync()
        stderr = $process.StandardError.ReadToEndAsync()
    }
}

function Finish-Backend($Run, [string]$Label, [int]$Timeout, [switch]$StopServer) {
    $process = $Run.process
    if ($StopServer -and -not $process.HasExited) {
        $process.StandardInput.WriteLine('stop')
        $process.StandardInput.Close()
    }
    $cleanExit = $process.WaitForExit($Timeout * 1000)
    try {
        if (-not $cleanExit) {
            $process.Kill()
            $process.WaitForExit(5000) | Out-Null
        }
        [IO.File]::WriteAllText((Join-Path $evidence "$Label.stdout.log"), $Run.stdout.GetAwaiter().GetResult())
        [IO.File]::WriteAllText((Join-Path $evidence "$Label.stderr.log"), $Run.stderr.GetAwaiter().GetResult())
        Require $cleanExit "$Label exceeded its timeout"
        Require ($process.ExitCode -eq 0) "$Label exited $($process.ExitCode)"
    } finally {
        $process.Dispose()
    }
}

function Send-Local([string]$Path, $Body = $null, [string]$Token = '') {
    $method = [System.Net.Http.HttpMethod]::Get
    if ($null -ne $Body) { $method = [System.Net.Http.HttpMethod]::Post }
    $request = [System.Net.Http.HttpRequestMessage]::new($method, "$base$Path")
    if ($null -ne $Body) {
        $bodyJson = $Body | ConvertTo-Json -Depth 5 -Compress
        $request.Content = [System.Net.Http.StringContent]::new($bodyJson, [Text.Encoding]::UTF8, 'application/json')
    }
    if ($Token) {
        $request.Headers.Authorization = [System.Net.Http.Headers.AuthenticationHeaderValue]::new('Bearer', $Token)
    }
    try {
        $report.last_http_request = "$method $Path"
        $report.last_http_status = $null
        $response = $client.SendAsync($request).GetAwaiter().GetResult()
        try {
            $report.last_http_status = [int]$response.StatusCode
            return @{
                status = [int]$response.StatusCode
                body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            }
        } finally { $response.Dispose() }
    } finally { $request.Dispose() }
}

function Get-Api([string]$Path, $Body = $null, [string]$Token = '') {
    $response = Send-Local $Path $Body $Token
    Require ($response.status -ge 200 -and $response.status -lt 300) "$Path returned HTTP $($response.status)"
    $value = $response.body | ConvertFrom-Json
    if ($null -ne $value.PSObject.Properties['success']) {
        Require ($value.success -eq $true) "$Path returned a failed API result"
        return ,$value.data
    }
    return ,$value
}

function Wait-ForBackend($Run) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        Require (-not $Run.process.HasExited) 'The packaged backend stopped before health was ready'
        try {
            if ((Send-Local '/api/health').status -eq 200) { return }
        } catch {
            $exception = $_.Exception.GetBaseException()
            if ($exception -isnot [System.Net.Http.HttpRequestException] -and
                $exception -isnot [OperationCanceledException] -and
                $exception -isnot [TimeoutException] -and
                $exception -isnot [Net.Sockets.SocketException]) { throw }
        }
        Start-Sleep -Milliseconds 500
    } while ($timer.Elapsed.TotalSeconds -lt $StartupSeconds)
    throw 'The packaged backend did not become healthy'
}

$evidence = (New-Item -ItemType Directory -Path $EvidenceDir -ErrorAction Stop).FullName
$report = [ordered]@{ result = 'FAIL'; verification_role = 'windows11-x64-kvm' }
if ($InstallAndLaunchOnly) { $report.verification_role = 'windows11-x64-kvm-remote-only' }
try {
    $os = Get-CimInstance Win32_OperatingSystem
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
    $report.os = [ordered]@{ name = $os.Caption; version = $os.Version; build = $os.BuildNumber; product_type = [int]$os.ProductType; processor_architecture = [int]$cpu.Architecture }
    Require ($os.Caption -match 'Windows 11' -and $os.ProductType -eq 1 -and $cpu.Architecture -eq 9 -and [IntPtr]::Size -eq 8) 'This smoke run requires an x64 Windows 11 client guest'

    $externalTools = @()
    foreach ($name in @('python.exe', 'py.exe', 'node.exe', 'docker.exe')) {
        foreach ($command in @(Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) {
            if ($command.Path -notmatch '\\Microsoft\\WindowsApps\\') { $externalTools += $command.Path }
        }
    }
    $report.external_runtime_tools = $externalTools
    Require ($externalTools.Count -eq 0) 'The VM has developer runtimes on PATH'

    $resolvedInstaller = (Resolve-Path -LiteralPath $Installer).Path
    $report.installer_sha256 = (Get-FileHash -LiteralPath $resolvedInstaller -Algorithm SHA256).Hash.ToLowerInvariant()
    Require ($report.installer_sha256 -eq $InstallerSha256.ToLowerInvariant()) 'Installer SHA-256 mismatch'
    $installPath = Join-Path $env:LOCALAPPDATA "Programs\PanWatch M0 $($InstallerSha256.Substring(0, 8))"
    Require (-not (Test-Path -LiteralPath $installPath)) 'The candidate already has an install directory'
    $install = Start-Process -FilePath $resolvedInstaller -ArgumentList "/S /D=$installPath" -Wait -PassThru
    Require ($install.ExitCode -eq 0) "NSIS installer exited $($install.ExitCode)"
    $app = Join-Path $installPath 'panwatch-m0.exe'
    $backend = Join-Path $installPath 'backend\panwatch-m0.exe'
    Require ((Test-Path -LiteralPath $app -PathType Leaf) -and (Test-Path -LiteralPath $backend -PathType Leaf)) 'Installed launcher or frozen sidecar is missing'
    $identity = Get-Content -LiteralPath (Join-Path $installPath 'identity.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $report.identity = $identity
    Require ($identity.source_commit -eq $SourceCommit) 'Installed candidate identity differs from the pinned source commit'
    # The original Windows builder sorted Path objects case-insensitively. Hash
    # the installed bytes in ordinal path order for the cross-platform comparison.
    $report.canonical_frontend = Get-CanonicalFrontend (Join-Path $installPath 'backend\_internal\static')
    Require ($report.canonical_frontend.sha256 -eq $FrontendSha256) 'Installed frontend bytes differ from the common artifact'
    $report.backend_sha256 = (Get-FileHash -LiteralPath $backend -Algorithm SHA256).Hash.ToLowerInvariant()

    if (-not $InstallAndLaunchOnly) {
        $nativeEvidence = Join-Path $evidence 'native'
        $native = Start-Backend @('--data-dir', (Join-Path $evidence 'native-data'), '--self-test', $nativeEvidence)
        Finish-Backend $native 'native' $NativeSeconds
        $nativeReport = Get-Content -LiteralPath (Join-Path $nativeEvidence 'native-probe.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        Require ($nativeReport.frozen -eq $true -and $nativeReport.executable_sha256 -eq $report.backend_sha256) 'Native probe did not run from the same frozen executable'
        foreach ($check in @('v8', 'tradingagents', 'pdf', 'chart', 'tzdata')) {
            Require ($nativeReport.checks.PSObject.Properties[$check].Value.result -eq 'PASS') "Installed native probe missing or failed: $check"
        }
        $report.native_checks = @('v8', 'tradingagents', 'pdf', 'chart', 'tzdata')

        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
        $listener.Start()
        $port = $listener.LocalEndpoint.Port
        $listener.Stop()
        $base = "http://127.0.0.1:$port"
        $handler = [System.Net.Http.HttpClientHandler]::new()
        $handler.UseProxy = $false
        $client = [System.Net.Http.HttpClient]::new($handler)
        $client.Timeout = [TimeSpan]::FromSeconds($RequestSeconds)
        $argsForBackend = @('--data-dir', (Join-Path $evidence '本地数据 M0'), '--port', [string]$port, '--offline-fixture')
        $credentials = @{ username = 'PanWatch M0'; password = [Guid]::NewGuid().ToString('N') }
        try {
            $first = Start-Backend $argsForBackend
            try {
                Wait-ForBackend $first
                Require ((Get-Api '/api/version').version -eq '0.27.0-m0') 'Unexpected runtime version'
                $firstPid = $first.process.Id
                $index = Send-Local '/'
                Require ($index.status -eq 200 -and $index.body -match 'src=["''](/assets/[^"'']+\.js)["'']') 'Packaged frontend has no script asset'
                $asset = Send-Local $Matches[1]
                Require ($asset.status -eq 200 -and $asset.body.Length -gt 256) 'Packaged frontend asset cannot be read'
                Require ((Get-Api '/api/auth/status').initialized -eq $false) 'Fixture profile is not clean'
                $token = (Get-Api '/api/auth/setup' $credentials).token
                Require ((Send-Local '/api/accounts').status -eq 401) 'Unauthenticated account read unexpectedly allowed'
                $account = Get-Api '/api/accounts' @{ name = 'M0 合成测试账户'; available_funds = 0; cash_currency = 'CNY' } $token
                $stock = Get-Api '/api/stocks' @{ symbol = '600987'; name = 'M0 合成测试标的'; market = 'CN'; asset_type = 'stock' } $token
                $position = Get-Api '/api/positions' @{ account_id = $account.id; stock_id = $stock.id; quantity = 100; cost_price = 12.25 } $token
                Require ($position.account_id -eq $account.id -and $position.stock_id -eq $stock.id -and $position.quantity -eq 100 -and $position.cost_price -eq 12.25) 'Unexpected created position'
                $report.http_progress = 'position_written'
            } finally { Finish-Backend $first 'http-first' 60 -StopServer }

            $second = Start-Backend $argsForBackend
            try {
                Wait-ForBackend $second
                Require ($second.process.Id -ne $firstPid) 'Backend did not restart as a new process'
                Require ((Get-Api '/api/auth/status').initialized -eq $true) 'Profile setup was lost after restart'
                $token = (Get-Api '/api/auth/login' $credentials).token
                $rows = Get-Api "/api/positions?account_id=$($account.id)" $null $token
                Require ($rows.Count -eq 1 -and $rows[0].id -eq $position.id -and $rows[0].stock_symbol -eq '600987' -and $rows[0].quantity -eq 100 -and $rows[0].cost_price -eq 12.25) 'Reopened position differs from original'
                $report.http_restart = 'PASS'
                $report.position = $rows[0]
            } finally { Finish-Backend $second 'http-second' 60 -StopServer }
        } finally { $client.Dispose() }
    } else {
        $report.native_checks = 'NOT_RUN'
        $report.http_restart = 'NOT_RUN'
    }

    $gui = Start-Process -FilePath $app -PassThru
    $gui.WaitForInputIdle(60000) | Out-Null
    $gui.Refresh()
    Require (-not $gui.HasExited) 'The installed Tauri application exited'
    $report.visible_webview = 'PENDING_UI_CAPTURE'
    $report.gui_pid = $gui.Id
    $report.result = if ($InstallAndLaunchOnly) { 'PASS_INSTALL_AND_LAUNCH' } else { 'PASS_AUTOMATION' }
} catch {
    $report.error = $_.Exception.Message
    $report.error_line = $_.InvocationInfo.ScriptLineNumber
    throw
} finally {
    Write-Json (Join-Path $evidence 'windows-m0-result.json') $report
}
