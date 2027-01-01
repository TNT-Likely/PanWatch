# Child script of the Windows KVM wrapper. Uses its guest-only UI receipts.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Launcher,
    [Parameter(Mandatory=$true)][string]$ReceiptDir,
    [Parameter(Mandatory=$true)][string]$Baseline,
    [ValidateSet('windows11-x64-kvm', 'windows11-x64-kvm-remote-only')]
    [string]$VerificationRole = 'windows11-x64-kvm',
    [int]$WaitSeconds = 90
)

$ErrorActionPreference = 'Stop'
$fixtureOrigin = 'https://10.0.2.100:8443'
$serviceVersion = '0.27.0-m0-remote'
$accountName = 'PanWatch Windows M0 remote synthetic'
$historyTitle = 'PanWatch Windows M0 synthetic history'
$historyBody = 'Synthetic historical note for Windows M0 HTTPS verification.'
$desktopProfile = Join-Path $env:LOCALAPPDATA 'com.tntlikely.panwatch.desktop-m0'
$remoteData = Join-Path $desktopProfile 'remote-qa\data'
$localDbFolder = Join-Path $desktopProfile 'data'
$localIndex = Join-Path (Split-Path -Parent $Launcher) 'backend\_internal\static\index.html'
$identity = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'remote-endpoint.json') | ConvertFrom-Json
$qaCa = Join-Path $PSScriptRoot 'qa-ca.pem'
$caSha = (Get-FileHash -LiteralPath $qaCa -Algorithm SHA256).Hash.ToLowerInvariant()
Require ($identity.origin -eq $fixtureOrigin -and $identity.service_version -eq $serviceVersion -and $identity.ca_sha256 -eq $caSha) 'Unexpected fixture endpoint or public CA'
Require (-not (Test-Path -LiteralPath $remoteData)) 'Remote profile already contains business data'
Require ((Test-Path -LiteralPath $localIndex -PathType Leaf)) 'Installed static index.html is missing'

function Get-DatabaseFingerprint {
    if (-not (Test-Path -LiteralPath $localDbFolder)) { return '' }
    $dbFiles = @(Get-ChildItem -LiteralPath $localDbFolder -File | Where-Object {
        $_.Name -match '^panwatch[.]db(?:-wal|-shm)?$'
    } | Sort-Object Name)
    return (($dbFiles | ForEach-Object {
        $_.Name + ':' + (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash
    }) -join ',')
}

function Send-Gateway($Gateway, [string]$Route, $Payload = $null, [string]$Token = '') {
    $verb = [System.Net.Http.HttpMethod]::Get
    if ($null -ne $Payload) { $verb = [System.Net.Http.HttpMethod]::Post }
    $request = [System.Net.Http.HttpRequestMessage]::new($verb, $Gateway.origin + $Route)
    try {
        if ($null -ne $Payload) {
            $request.Content = [System.Net.Http.StringContent]::new(
                ($Payload | ConvertTo-Json -Depth 5 -Compress), [Text.Encoding]::UTF8, 'application/json'
            )
        }
        if ($Token) {
            $request.Headers.Authorization = [System.Net.Http.Headers.AuthenticationHeaderValue]::new('Bearer', $Token)
        }
        $response = $http.SendAsync($request).GetAwaiter().GetResult()
        try {
            return @{ status = [int]$response.StatusCode; bytes = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult() }
        } finally { $response.Dispose() }
    } finally { $request.Dispose() }
}

function Get-GatewayJson($Gateway, [string]$Route, $Payload = $null, [string]$Token = '') {
    $response = Send-Gateway $Gateway $Route $Payload $Token
    Require ($response.status -ge 200 -and $response.status -lt 300) "Remote API $Route returned HTTP $($response.status)"
    $body = [Text.Encoding]::UTF8.GetString($response.bytes) | ConvertFrom-Json
    if ($null -ne $body.PSObject.Properties['success']) {
        Require ($body.success -eq $true) "Remote API $Route returned a failed result"
        return ,$body.data
    }
    return ,$body
}

function Stop-RemoteShell($Gateway) {
    $app = $Gateway.application
    if (-not $app.HasExited) {
        Require ($app.CloseMainWindow() -and $app.WaitForExit(30000)) 'Remote launcher did not exit normally'
    }
    if ($Gateway.worker) {
        Require ($null -eq (Get-Process -Id $Gateway.worker -ErrorAction SilentlyContinue)) 'Desktop left its gateway worker running'
    }
    Require (-not (Test-Path -LiteralPath $remoteData)) 'Remote workspace created a local business directory'
}

function Start-RemoteShell([string]$CaPath = '') {
    $start = [Diagnostics.ProcessStartInfo]::new($Launcher)
    $start.UseShellExecute = $false
    $start.WorkingDirectory = Split-Path -Parent $Launcher
    $start.EnvironmentVariables['PANWATCH_M0_REMOTE_ORIGIN'] = $fixtureOrigin
    foreach ($key in @('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
                       'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE', 'PYTHONHOME', 'PYTHONPATH')) {
        $start.EnvironmentVariables.Remove($key)
    }
    if ($CaPath) { $start.EnvironmentVariables['SSL_CERT_FILE'] = $CaPath }

    $gateway = @{ application = [Diagnostics.Process]::Start($start); worker = $null }
    try {
        $deadline = [DateTime]::UtcNow.AddSeconds($WaitSeconds)
        do {
            Require (-not $gateway.application.HasExited) 'Remote shell exited before its gateway was ready'
            $owned = @(Get-Children $gateway.application.Id | Where-Object {
                $_.Name -eq 'panwatch-m0.exe' -and $_.CommandLine.Contains('--remote-origin') -and $_.CommandLine.Contains($fixtureOrigin)
            })
            if ($owned.Count -eq 1) {
                $gateway.worker = [int]$owned[0].ProcessId
                $expectedWorker = Join-Path (Split-Path -Parent $Launcher) 'backend\panwatch-m0.exe'
                Require ($owned[0].ExecutablePath -eq $expectedWorker) 'Owned gateway worker is not the packaged backend'
                $bound = @(Get-NetTCPConnection -OwningProcess $gateway.worker -State Listen -LocalAddress '127.0.0.1' -ErrorAction SilentlyContinue)
                if ($bound.Count -eq 1) {
                    $gateway.origin = 'http://127.0.0.1:' + $bound[0].LocalPort
                    try {
                        if ((Send-Gateway $gateway '/_desktop/health').status -eq 200) { return $gateway }
                    } catch [System.Net.Http.HttpRequestException] {} catch [System.Threading.Tasks.TaskCanceledException] {}
                }
            }
            Start-Sleep -Milliseconds 500
        } while ([DateTime]::UtcNow -lt $deadline)
        throw 'Owned remote gateway did not become ready on guest loopback'
    } catch {
        if (-not $gateway.application.HasExited -and $gateway.application.CloseMainWindow()) {
            [void]$gateway.application.WaitForExit(10000)
        }
        throw
    }
}

function Observe-RemoteWindow($Gateway, $Report) {
    $deadline = [DateTime]::UtcNow.AddSeconds([Math]::Min(25, $WaitSeconds))
    do {
        $observation = $null
        Focus-InstalledWindow $Gateway.application
        try { $observation = Get-WindowObservation $Gateway.application }
        catch [Windows.Automation.ElementNotAvailableException] {}
        if ($null -ne $observation) {
            $path = Join-Path $ReceiptDir 'remote-window.png'
            Save-WindowPng $observation $path
            [void]$observation.Remove('crop')
            $observation.screenshot_sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
            $Report.visible_remote_gui = $observation
            return
        }
        Start-Sleep -Seconds 1
    } while ([DateTime]::UtcNow -lt $deadline)
}

$handler = [System.Net.Http.HttpClientHandler]::new()
$handler.UseProxy = $false
$http = [System.Net.Http.HttpClient]::new($handler)
$http.Timeout = [TimeSpan]::FromSeconds(20)
$beforeLocal = Get-DatabaseFingerprint
$reported = [ordered]@{
    result = 'FAIL'; verification_role = $VerificationRole; source_commit = $Baseline; origin = $fixtureOrigin; ca_sha256 = $caSha
    visible_remote_gui = 'NOT_OBSERVED'
}

try {
    Start-Stage 'remote-rejects-untrusted-ca'
    $untrusted = Start-RemoteShell
    try {
        $reported.untrusted_ca_http_status = (Send-Gateway $untrusted '/api/version').status
        Require ($reported.untrusted_ca_http_status -eq 502) 'The gateway did not reject the untrusted CA'
    } finally { Stop-RemoteShell $untrusted }

    Start-Stage 'remote-auth-history-and-write'
    $caCopy = Join-Path ([IO.Path]::GetTempPath()) ('panwatch-qa-' + [Guid]::NewGuid().ToString('N') + '.pem')
    Copy-Item -LiteralPath $qaCa -Destination $caCopy
    try {
        $first = Start-RemoteShell $caCopy
        $firstId = $first.application.Id
        try {
            $reported.service_version = (Get-GatewayJson $first '/api/version').version
            Require ($reported.service_version -eq $serviceVersion) 'Unexpected HTTPS upstream version'
            $asset = Send-Gateway $first '/'
            $digest = [Security.Cryptography.SHA256]::Create()
            try {
                $reported.local_index_sha256 = [BitConverter]::ToString($digest.ComputeHash([byte[]]$asset.bytes)).Replace('-', '').ToLowerInvariant()
            } finally { $digest.Dispose() }
            $expectedIndex = (Get-FileHash -LiteralPath $localIndex -Algorithm SHA256).Hash.ToLowerInvariant()
            Require ($asset.status -eq 200 -and $reported.local_index_sha256 -eq $expectedIndex) 'Remote gateway root differs from the installed frontend'
            Observe-RemoteWindow $first $reported
            Require (-not (Get-GatewayJson $first '/api/auth/status').initialized) 'Expected a pristine remote account'
            $credentials = @{ username = 'remote-win-m0'; password = [Guid]::NewGuid().ToString('N') }
            $token = (Get-GatewayJson $first '/api/auth/setup' $credentials).token
            Require (-not [string]::IsNullOrWhiteSpace($token)) 'Remote setup did not return a usable session'
            $reported.anonymous_accounts_http_status = (Send-Gateway $first '/api/accounts').status
            Require ($reported.anonymous_accounts_http_status -eq 401) 'Remote gateway allowed anonymous account read'
            $account = Get-GatewayJson $first '/api/accounts' @{ name = $accountName; available_funds = 0; cash_currency = 'CNY' } $token
            $stock = Get-GatewayJson $first '/api/stocks' @{ symbol = '600987'; market = 'CN'; name = 'M0 remote synthetic equity'; asset_type = 'stock' } $token
            $position = Get-GatewayJson $first '/api/positions' @{
                account_id = $account.id; stock_id = $stock.id; quantity = 100; cost_price = 12.25
            } $token
            Require ($position.account_id -eq $account.id -and $position.stock_id -eq $stock.id -and $position.quantity -eq 100 -and $position.cost_price -eq 12.25) 'Unexpected created remote holding'
            $history = Get-GatewayJson $first '/api/history?agent_name=windows-m0-kvm-fixture&limit=1' $null $token
            Require ($history.Count -eq 1 -and $history[0].title -eq $historyTitle -and $history[0].content -eq $historyBody) 'History API did not return the seeded synthetic record'
        } finally { Stop-RemoteShell $first }

        Start-Stage 'remote-reopen-and-readback'
        $second = Start-RemoteShell $caCopy
        try {
            Require ($second.application.Id -ne $firstId) 'The desktop remote shell did not start as a new process'
            $token = (Get-GatewayJson $second '/api/auth/login' $credentials).token
            $positions = Get-GatewayJson $second "/api/positions?account_id=$($account.id)" $null $token
            Require ($positions.Count -eq 1 -and $positions[0].id -eq $position.id -and $positions[0].stock_symbol -eq '600987' -and $positions[0].quantity -eq 100 -and $positions[0].cost_price -eq 12.25) 'Remote holding changed after restart'
            $detail = Get-GatewayJson $second "/api/history/$($history[0].id)" $null $token
            Require ($detail.id -eq $history[0].id -and $detail.content -eq $historyBody) 'History detail changed after reconnect'
            if ($reported.visible_remote_gui -eq 'NOT_OBSERVED') { Observe-RemoteWindow $second $reported }
        } finally { Stop-RemoteShell $second }
    } finally { Remove-Item -LiteralPath $caCopy -ErrorAction SilentlyContinue }

    Require ((Get-DatabaseFingerprint) -eq $beforeLocal) 'Remote mode altered the existing local database'
    $reported.host_history_seeded = $true
    $reported.history_id = $detail.id
    $reported.local_database_unchanged = $true
    $reported.remote_local_business_data = $false
    $reported.owned_gui_and_gateway_exited = $true
    $reported.persisted_position = @{
        id = $positions[0].id; symbol = $positions[0].stock_symbol
        quantity = $positions[0].quantity; cost_price = $positions[0].cost_price
    }
    if ($VerificationRole -eq 'windows11-x64-kvm-remote-only') {
        Require ($reported.visible_remote_gui -is [System.Collections.IDictionary]) 'Targeted run did not observe the trusted remote WebView2 window'
    }
    $reported.result = 'PASS'
} catch {
    $reported.error = $_.Exception.Message
    throw
} finally {
    Write-Json (Join-Path $ReceiptDir 'windows-kvm-remote.json') $reported
    $http.Dispose()
}
return $reported.result
