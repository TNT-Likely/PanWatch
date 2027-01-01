# First-logon bootstrap. Release COM1 before the acceptance script owns it.
$ErrorActionPreference = 'Stop'

function Write-BootFrame([string]$Stage) {
    $port = [IO.Ports.SerialPort]::new('COM1', 115200)
    try {
        $port.WriteTimeout = 2000
        $port.Open()
        $port.WriteLine("PANWATCH_BOOT1 $Stage")
        return $true
    } catch {
        return $false
    } finally {
        $port.Dispose()
    }
}

[void](Write-BootFrame 'media-found')
$scriptPath = Join-Path $PSScriptRoot 'run-candidate-guest.ps1'
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    [void](Write-BootFrame 'candidate-script-missing')
    exit 1
}
try {
    if (-not (Write-BootFrame 'candidate-invoking')) { exit 1 }
    & $scriptPath
    if (-not $?) { exit 1 }
    [void](Write-BootFrame 'candidate-returned')
} catch {
    # Only exception type and source line. The guest may be handling secrets.
    $kind = $_.Exception.GetType().Name
    $line = [int]$_.InvocationInfo.ScriptLineNumber
    [void](Write-BootFrame "candidate-startup-failed $kind $line")
    exit 1
}
