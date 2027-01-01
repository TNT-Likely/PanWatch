# Test-only extension for the exact registered Windows candidate guest.
function Invoke-Mcp([string]$Endpoint, [string]$Token, [string]$Method, [int]$Id, $Params) {
    $body = [Text.Encoding]::UTF8.GetBytes((@{
        jsonrpc = '2.0'; id = $Id; method = $Method; params = $Params
    } | ConvertTo-Json -Depth 5 -Compress))
    $request = [Net.HttpWebRequest]::Create($Endpoint)
    $request.Proxy = $null
    $request.Method = 'POST'
    $request.ContentType = 'application/json'
    $request.Accept = 'application/json, text/event-stream'
    $request.Timeout = 10000
    $request.AllowAutoRedirect = $false
    $request.ContentLength = $body.Length
    if ($Token) { $request.Headers['Authorization'] = "Bearer $Token" }
    $stream = $request.GetRequestStream()
    try { $stream.Write($body, 0, $body.Length) }
    finally { $stream.Dispose() }
    try { $response = $request.GetResponse() }
    catch [Net.WebException] {
        $response = $_.Exception.Response
        if ($null -eq $response) { throw }
    }
    try {
        $reader = [IO.StreamReader]::new($response.GetResponseStream())
        try { return @{status=[int]$response.StatusCode; data=($reader.ReadToEnd() | ConvertFrom-Json)} }
        finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}

function Read-McpTool([string]$Endpoint, [string]$Token) {
    $init = Invoke-Mcp $Endpoint $Token 'initialize' 1 @{
        protocolVersion = '2025-03-26'; capabilities = @{}; clientInfo = @{name='PanWatch Windows QA';version='1.0'}
    }
    Require ($init.status -eq 200 -and $init.data.id -eq 1 -and $init.data.result.protocolVersion -eq '2025-03-26') 'MCP Streamable HTTP initialization failed'
    $list = Invoke-Mcp $Endpoint $Token 'tools/list' 2 @{}
    Require ($list.status -eq 200 -and $list.data.id -eq 2 -and
        'list_positions' -in $list.data.result.tools.name) 'MCP read-only token did not expose the position tool'
    $call = Invoke-Mcp $Endpoint $Token 'tools/call' 3 @{name='list_positions';arguments=@{scope='live'}}
    Require ($call.status -eq 200 -and $call.data.id -eq 3 -and -not $call.data.result.isError -and
        @($call.data.result.content | Where-Object type -eq 'text').Count -gt 0) 'MCP position read failed'
}

function Assert-McpLifecycle([string]$Profile, [string]$Principal, [string]$Credential) {
    $initial = Launch-App
    Open-Portfolio $initial $Principal $Credential
    $space = Get-Workspace $Profile 'local'
    $address = "http://127.0.0.1:$($space.port)/mcp"
    $denied = Invoke-Mcp $address '' 'tools/list' 2 @{}
    Require ($denied.status -eq 401) 'The external MCP endpoint accepted a request without a token'
    Activate (Wait-Control $initial '^Account and settings$' 'Button')
    Activate (Wait-Control $initial '^MCP$' 'Hyperlink')
    Set-Field (Wait-Control $initial '(?i)^Purpose, for example' 'Edit') 'Windows synthetic read'
    Activate (Wait-Control $initial '^Create token$' 'Button')
    [Windows.Forms.Clipboard]::Clear()
    try {
        Activate (Wait-Control $initial '^Copy$' 'Button')
        $token = Wait-For 'synthetic MCP token clipboard transfer' {
            $text = [Windows.Forms.Clipboard]::GetText()
            if ($text -cmatch '^pwmcp_[A-Za-z0-9_-]+$') { $text }
        }
    } finally { [Windows.Forms.Clipboard]::Clear() }
    Activate (Wait-Control $initial '^Done$' 'Button')
    Read-McpTool $address $token
    $initialWorker = Wait-For 'owned local worker before MCP restart' { Get-Worker $initial }
    Quit-Normally $initial $initialWorker.ProcessId

    $restarted = Launch-App
    Open-Portfolio $restarted $Principal $Credential
    $persisted = Get-Workspace $Profile 'local'
    Require ($space.id -eq $persisted.id -and $space.port -eq $persisted.port) 'MCP loopback URL changed across normal restart'
    Read-McpTool $address $token
    Activate (Wait-Control $restarted '^Account and settings$' 'Button')
    Activate (Wait-Control $restarted '^MCP$' 'Hyperlink')
    [void](Wait-Control $restarted '^Windows synthetic read$')
    Activate (Wait-Control $restarted '^Revoke$' 'Button')
    [void](Wait-Control $restarted '^Revoke token')
    Activate (Wait-Control $restarted '^Confirm$' 'Button')
    [void](Wait-Control $restarted '^Revoked$')
    $revoked = Invoke-Mcp $address $token 'tools/list' 2 @{}
    Require ($revoked.status -eq 401) 'An external MCP client could still use the revoked PAT'
    $worker = Wait-For 'owned local worker after MCP revoke' { Get-Worker $restarted }
    Quit-Normally $restarted $worker.ProcessId
    return [ordered]@{ missing_pat = 401; streamable_http = 'PASS'; read_before_restart = 'PASS'
        stable_loopback_url = $true; read_after_restart = 'PASS'; revoked_pat = 401 }
}

function Invoke-M2([string]$Install, [string]$Installer, [string]$Profile, [string]$Principal, [string]$Credential) {
    $fixturePath = Join-Path $PSScriptRoot 'm2-inputs.json'
    $fixture = Get-Content -LiteralPath $fixturePath -Raw -Encoding UTF8 | ConvertFrom-Json
    $fixtures = Join-Path $PSScriptRoot 'm2'
    foreach ($file in $fixture.files.PSObject.Properties) {
        Assert-File (Join-Path $fixtures $file.Name) $file.Value 'Staged synthetic M2 fixture'
    }
    $report.fixture_sha256 = Hash-File $fixturePath
    $report.private_sha256 = [ordered]@{}

    Stage 'm1-mcp-pat-restart-revoke'
    try {
        $report.mcp = Assert-McpLifecycle $Profile $Principal $Credential
        $report.checks.mcp_pat_lifecycle = 'PASS'
    } catch {
        $report.checks.mcp_pat_lifecycle = 'FAIL'
        $report.mcp = @{failure=$_.Exception.GetType().Name;line=$_.InvocationInfo.ScriptLineNumber}
        if ($_.Exception -is [TimeoutException] -or $_.Exception.Message.StartsWith('QA assertion: ')) {
            $report.mcp.detail = $_.Exception.Message
        }
    }
    Require ($report.checks.mcp_pat_lifecycle -eq 'PASS') 'M1 installed MCP gate failed before M2 maintenance'
    Stage 'm1-mcp-pat-restart-revoke-pass'

    Stage 'm2-windows-ntfs-controls'
    $disk = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID = '$($env:SYSTEMDRIVE)'"
    Require ($disk.FileSystem -ceq 'NTFS') 'M2 requires actual NTFS scratch paths'
    $ntfs = Join-Path $root 'ntfs'
    & (Join-Path $PSScriptRoot 'windows-ntfs-probe.ps1') -Work $ntfs | Out-Null
    Copy-Item -LiteralPath (Join-Path $ntfs 'ntfs-results.json') -Destination $publish
    $report.checks.ntfs_observed = 'PASS'

    Stage 'm2-installed-backend-data'
    $work = Join-Path $root 'maintenance'
    $scriptPath = Join-Path $PSScriptRoot 'windows-probe.ps1'
    $command = @('-NoLogo', '-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-File', ('"' + $scriptPath + '"'))
    $inputs = [ordered]@{
        Install = $Install; Installer = $Installer; CandidateMetadata = (Join-Path $fixtures 'windows-candidate.json')
        SharedIdentity = (Join-Path $fixtures 'shared-identity.json'); ExpectedSource = $inputManifest.source_commit
        ExpectedVersion = $inputManifest.version; SeedDatabase = (Join-Path $fixtures 'seed.db')
        PriorDatabase = (Join-Path $fixtures 'prior-322.db'); MacArchive = (Join-Path $fixtures 'mac.zip')
        CorruptArchive = (Join-Path $fixtures 'mac-corrupt.zip'); LinuxArchive = (Join-Path $fixtures 'linux.zip'); Work = $work
    }
    foreach ($item in $inputs.GetEnumerator()) { $command += @(('-' + $item.Key), ('"' + $item.Value + '"')) }
    $processInfo = @{
        FilePath = 'powershell.exe'; ArgumentList = $command; PassThru = $true; Wait = $true
        RedirectStandardOutput = (Join-Path $root 'probe.stdout')
        RedirectStandardError = (Join-Path $root 'probe.stderr')
    }
    $maintenance = Start-Process @processInfo
    $report.maintenance_exit = $maintenance.ExitCode
    foreach ($name in @('windows-evidence.json','verified-active.sqlite','verified-previous.sqlite','checkpoint-active.sqlite',
        'checkpoint-previous.sqlite','verified-linux.sqlite','windows-portable.zip')) {
        $source = Join-Path $work $name
        if (Test-Path -LiteralPath $source -PathType Leaf) {
            Copy-Item -LiteralPath $source -Destination $publish
            if ($name -ne 'windows-evidence.json') { $report.private_sha256[$name] = Hash-File $source }
        }
    }
    $report.checks.installed_backend_data = if ($maintenance.ExitCode -eq 0) { 'PASS' } else { 'FAIL' }

    Require ($maintenance.ExitCode -eq 0) 'M2 maintenance checks did not all pass'
}
