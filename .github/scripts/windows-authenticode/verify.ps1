[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$Installer,
    [Parameter(Mandatory)] [ValidatePattern('\A[0-9a-fA-F]{64}\z')] [string]$ExpectedInstallerSha256,
    [Parameter(Mandatory)] [ValidatePattern('\A[0-9a-fA-F]{64}\z')] [string]$ExpectedSignerSha256,
    [Parameter(Mandatory)] [string]$Receipt
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

$file = Get-Item -LiteralPath $Installer
if ($file -isnot [IO.FileInfo] -or $file.Extension -ine '.exe' -or
    ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Authenticode verification requires an ordinary installer EXE.'
}

$lock = [IO.File]::Open($file.FullName, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
try {
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -ine $ExpectedInstallerSha256) { throw 'Installer SHA-256 differs from the release asset.' }
    $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
    $signerHash = $null
    if ($null -ne $signature.SignerCertificate) {
        $sha256 = [Security.Cryptography.SHA256]::Create()
        try {
            $signerHash = [BitConverter]::ToString($sha256.ComputeHash($signature.SignerCertificate.RawData)).Replace('-', '').ToLowerInvariant()
        } finally { $sha256.Dispose() }
    }

    $sdk = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
    $sdkVersions = Get-ChildItem -LiteralPath $sdk -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^10\.0\.\d+\.\d+$' } | Sort-Object { [version]$_.Name } -Descending
    $tool = $null
    foreach ($version in $sdkVersions) {
        $candidate = Join-Path $version.FullName 'x64\signtool.exe'
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $tool = Get-Item -LiteralPath $candidate
            break
        }
    }
    $toolExit = $null
    $toolVersion = $null
    $toolReportedUnsigned = $false
    if ($null -ne $tool) {
        # /pa uses Authenticode policy. /tw treats a missing timestamp as a warning.
        $toolOutput = & $tool.FullName verify /pa /all /tw $file.FullName 2>&1
        $toolExit = $LASTEXITCODE
        $toolVersion = $tool.Directory.Parent.Name
        $toolReportedUnsigned = ($toolOutput -join [Environment]::NewLine) -match '(?i)no signature found'
    }

    $embedded = [string]$signature.SignatureType -ceq 'Authenticode'
    $pinnedSigner = $null -ne $signerHash -and $signerHash -ieq $ExpectedSignerSha256
    $timestamp = $null -ne $signature.TimeStamperCertificate
    $accepted = [string]$signature.Status -ceq 'Valid' -and $embedded -and $pinnedSigner -and
        $timestamp -and $null -ne $toolExit -and $toolExit -eq 0
    [ordered]@{
        installer_sha256 = $hash
        powershell_status = [string]$signature.Status
        powershell_signature_type = [string]$signature.SignatureType
        embedded_signature = $embedded
        signer_leaf_sha256_matches = $pinnedSigner
        timestamp_certificate_present = $timestamp
        sdk_signtool_version = $toolVersion
        sdk_signtool_exit_code = $toolExit
        sdk_signtool_reported_unsigned = $toolReportedUnsigned
        accepted = $accepted
    } | ConvertTo-Json | Set-Content -LiteralPath $Receipt -Encoding utf8
    if (-not $accepted) { throw 'The installer does not pass Windows Authenticode verification.' }
} finally { $lock.Dispose() }
