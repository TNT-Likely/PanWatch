# Data-only validation for the exact registered Windows candidate.
function Invoke-M2([string]$Install, [string]$Installer) {
    $fixturePath = Join-Path $PSScriptRoot 'm2-inputs.json'
    $fixture = Get-Content -LiteralPath $fixturePath -Raw -Encoding UTF8 | ConvertFrom-Json
    $fixtures = Join-Path $PSScriptRoot 'm2'
    foreach ($file in $fixture.files.PSObject.Properties) {
        Assert-File (Join-Path $fixtures $file.Name) $file.Value 'Staged synthetic M2 fixture'
    }
    $report.fixture_sha256 = Hash-File $fixturePath
    $report.private_sha256 = [ordered]@{}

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
