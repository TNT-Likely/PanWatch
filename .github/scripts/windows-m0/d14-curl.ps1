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
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $executable
    $start.Arguments = '--disable --config -'
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = [Text.Encoding]::UTF8
    $process = [Diagnostics.Process]::Start($start)
    try {
        $output = $process.StandardOutput.ReadToEndAsync()
        $ignored = $process.StandardError.ReadToEndAsync()
        $config = [Text.Encoding]::UTF8.GetBytes(($arguments -join "`n") + "`n")
        $stream = $process.StandardInput.BaseStream
        $stream.Write($config, 0, $config.Length)
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(15000)) {
            $process.Kill()
            throw [TimeoutException]::new('The isolated curl process did not finish within 15 seconds.')
        }
        if ($process.ExitCode -ne 0) {
            throw [InvalidOperationException]::new("QA HTTPS curl exit $($process.ExitCode) for $Method")
        }
        return ($output.GetAwaiter().GetResult() | ConvertFrom-Json)
    } finally {
        $process.Dispose()
    }
}
