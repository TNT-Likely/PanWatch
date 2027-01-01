# Run elevated Windows PowerShell inside the isolated guest after setup.
# Captures the whole system precondition without reading keys or host accounts.
param([Parameter(Mandatory=$true)][string]$Output)
$ErrorActionPreference = 'Stop'
$os = Get-CimInstance Win32_OperatingSystem
$processor = Get-CimInstance Win32_Processor | Select-Object -First 1
$tpm = Get-Tpm
$tpmProvider = Get-CimInstance -Namespace 'root/cimv2/security/microsofttpm' -ClassName 'Win32_Tpm'
$secureBoot = Confirm-SecureBootUEFI
$report = [ordered]@{
    os = $os.Caption
    version = $os.Version
    build = $os.BuildNumber
    product_type = [int]$os.ProductType
    architecture = $processor.Architecture
    pointer_size = [IntPtr]::Size
    tpm_present = [bool]$tpm.TpmPresent
    tpm_ready = [bool]$tpm.TpmReady
    tpm_specification = $tpmProvider.SpecVersion
    secure_boot = $secureBoot
}
$report.accepted = ($report.os -match 'Windows 11') -and
    ($report.product_type -eq 1) -and
    ($report.architecture -eq 9) -and
    ($report.pointer_size -eq 8) -and
    $report.tpm_present -and
    ($report.tpm_specification -match '^2[.]0(?:,|$)') -and
    $report.secure_boot
$report | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath $Output
if (-not $report.accepted) { throw 'Windows 11 x64 TPM 2.0/Secure Boot gate failed' }
