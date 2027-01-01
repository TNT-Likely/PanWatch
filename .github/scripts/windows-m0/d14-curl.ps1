# Test-only HTTPS transport using the Windows inbox binary and only the pinned QA endpoint.
function ConvertTo-D14CurlValue([string]$Value) {
    return '"' + $Value.Replace('\', '\\').Replace('"', '\"').Replace([string][char]13, '\r').Replace([string][char]10, '\n') + '"'
}

function Invoke-D14CurlJson(
    [string]$Origin, [string]$CaFile, [string]$PublicKeyPin, [string]$Path,
    [ValidateSet('GET', 'POST')] [string]$Method = 'GET', $Data = $null, [string]$Token = '', [string]$Control = ''
) {
    $originUri = [Uri]$Origin
    if ($originUri.Scheme -cne 'https' -or $originUri.Host -notin @('10.0.2.100', '127.0.0.1', 'localhost') -or
        $originUri.UserInfo -or $originUri.AbsolutePath -ne '/' -or $originUri.Query -or $originUri.Fragment -or
        -not $Path.StartsWith('/') -or $Path.StartsWith('//') -or
        $PublicKeyPin -cnotmatch '^sha256//[A-Za-z0-9+/]{43}=$' -or
        -not (Test-Path -LiteralPath $CaFile -PathType Leaf)) {
        throw 'Invalid synthetic HTTPS transport inputs.'
    }
    $executable = Join-Path $env:SystemRoot 'System32\curl.exe'
    $arguments = @(
        'silent', 'show-error', 'fail', 'no-location', 'tlsv1.2',
        'proto = "=https"', 'noproxy = "*"', 'max-time = 10', 'connect-timeout = 5'
        ('cacert = ' + (ConvertTo-D14CurlValue $CaFile))
        ('pinnedpubkey = ' + (ConvertTo-D14CurlValue $PublicKeyPin))
        ('request = ' + (ConvertTo-D14CurlValue $Method))
        ('url = ' + (ConvertTo-D14CurlValue ($Origin + $Path)))
    )
    if ($Token) { $arguments += 'header = ' + (ConvertTo-D14CurlValue "Authorization: Bearer $Token") }
    if ($Control) { $arguments += 'header = ' + (ConvertTo-D14CurlValue "X-PanWatch-QA-Key: $Control") }
    if ($null -ne $Data) {
        $arguments += 'header = "Content-Type: application/json"'
        $arguments += 'data-binary = ' + (ConvertTo-D14CurlValue ($Data | ConvertTo-Json -Depth 8 -Compress))
    }
    # Use a private per-call file with UTF-8 and no BOM. PowerShell's console encoding does not apply.
    $directory = Join-Path $env:LOCALAPPDATA 'PanWatch-Windows-Candidate-QA'
    [void][IO.Directory]::CreateDirectory($directory)
    $configPath = Join-Path $directory ("curl-" + [Guid]::NewGuid().ToString('N') + '.txt')
    $process = $null
    try {
        [IO.File]::WriteAllLines($configPath, [string[]]$arguments, [Text.UTF8Encoding]::new($false))
        $start = [Diagnostics.ProcessStartInfo]::new()
        $start.FileName = $executable
        $start.Arguments = '--disable --config "' + $configPath + '"'
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.StandardOutputEncoding = [Text.Encoding]::UTF8
        $process = [Diagnostics.Process]::Start($start)
        $output = $process.StandardOutput.ReadToEndAsync()
        $diagnostics = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(15000)) {
            $process.Kill()
            throw [TimeoutException]::new('The isolated curl process did not finish within 15 seconds.')
        }
        if ($process.ExitCode -ne 0) {
            $detail = $diagnostics.GetAwaiter().GetResult()
            $group = 'transport'
            if ($detail -match '(?i)unknown option|option .* is unknown') { $group = 'unknown option' }
            elseif ($detail -match '(?i)failed to read config|error in config|config file') { $group = 'config file' }
            elseif ($detail -match '(?i)SEC_E_WRONG_PRINCIPAL|CERT_E_CN_NO_MATCH|name mismatch|does not match target hostname') { $group = 'TLS hostname mismatch' }
            elseif ($detail -match '(?i)UNTRUSTED_ROOT|UNTRUSTEDROOT|unable to get local issuer') { $group = 'TLS untrusted authority' }
            elseif ($detail -match '(?i)NO_REVOCATION_CHECK|revocation') { $group = 'TLS revocation check' }
            elseif ($detail -match '(?i)close.notify|not properly terminated') { $group = 'TLS incomplete close' }
            elseif ($detail -match '(?i)certificate|schannel') { $group = 'TLS identity' }
            throw [InvalidOperationException]::new("QA HTTPS curl exit $($process.ExitCode) for $Method ($group)")
        }
        return ($output.GetAwaiter().GetResult() | ConvertFrom-Json)
    } finally {
        if ($null -ne $process) { $process.Dispose() }
        [IO.File]::Delete($configPath)
    }
}
