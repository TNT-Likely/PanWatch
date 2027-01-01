param(
    [Parameter(Mandatory=$true)][string]$Install,
    [Parameter(Mandatory=$true)][string]$Installer,
    [Parameter(Mandatory=$true)][string]$CandidateMetadata,
    [Parameter(Mandatory=$true)][string]$SharedIdentity,
    [Parameter(Mandatory=$true)][string]$ExpectedSource,
    [Parameter(Mandatory=$true)][string]$ExpectedVersion,
    [Parameter(Mandatory=$true)][string]$SeedDatabase,
    [Parameter(Mandatory=$true)][string]$PriorDatabase,
    [Parameter(Mandatory=$true)][string]$MacArchive,
    [Parameter(Mandatory=$true)][string]$CorruptArchive,
    [Parameter(Mandatory=$true)][string]$LinuxArchive,
    [Parameter(Mandatory=$true)][string]$Work
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$utf8 = New-Object Text.UTF8Encoding($false)
function Require($Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}
function Hash-File([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Read-Json([string]$Path) {
    return Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
}
function Write-Json([string]$Path, $Value) {
    [IO.File]::WriteAllText($Path, ($Value | ConvertTo-Json -Depth 8) + "`n", $utf8)
}
function Copy-WorkspaceDatabase([string]$Source, [string]$Destination, [bool]$Overwrite = $false) {
    [IO.File]::Copy($Source, $Destination, $Overwrite)
    # The installation media's readonly bit belongs to the input fixture.
    $database = Get-Item -LiteralPath $Destination
    $database.IsReadOnly = $false
    Require (-not $database.IsReadOnly) 'The isolated workspace database must be writable'
}
function New-Profile([string]$Name, [string]$Database) {
    $path = Join-Path $script:output $Name
    [IO.Directory]::CreateDirectory($path) | Out-Null
    Copy-WorkspaceDatabase $Database (Join-Path $path 'panwatch.db')
    return $path
}
function Invoke-Maintenance([string]$Data, [string]$Flag, [string]$Argument = '', [int]$Expected = 0) {
    $nativeArguments = @('--data-dir', ('"' + $Data + '"'), $Flag)
    if ($Argument) { $nativeArguments += ('"' + $Argument + '"') }
    $stdio = [Guid]::NewGuid().ToString('N')
    $stdout = Join-Path $script:output "$stdio.stdout"
    $stderr = Join-Path $script:output "$stdio.stderr"
    $process = Start-Process -FilePath $script:backend -ArgumentList $nativeArguments -PassThru -Wait -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    $lines = @(Get-Content -LiteralPath $stdout -Encoding UTF8)
    if ($process.ExitCode -ne $Expected) {
        $diagnostic = ($lines + @(Get-Content -LiteralPath $stderr -Encoding UTF8)) -join ' '
        $category = if ($diagnostic -match 'PermissionError|Access is denied|\[WinError 5\]') {
            'access_denied'
        } else {
            'other'
        }
        throw "$Flag exit $($process.ExitCode), expected $Expected ($category)"
    }
    Require ($lines.Count -gt 0) "$Flag did not produce a receipt"
    return ($lines[-1] | ConvertFrom-Json)
}
function Same-Parent([string]$Child, [string]$Parent) {
    return [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($Child)) -ieq [IO.Path]::GetFullPath($Parent)
}
function Run-Case([string]$Id, [scriptblock]$Body) {
    try {
        & $Body | Out-Null
        $script:report.checks[$Id] = 'PASS'
    } catch {
        $script:report.checks[$Id] = 'FAIL'
        $script:report.details[$Id] = $_.Exception.GetType().Name
        if ($_.Exception.InnerException -is [UnauthorizedAccessException]) {
            $script:report.details[$Id] = 'UnauthorizedAccessException'
        }
        if ($_.Exception.Message -match '^(--[\w-]+ exit \d+, expected \d+ \((?:access_denied|other)\)|[a-zA-Z -]+ did not produce a receipt)$') {
            $script:report.details[$Id] = $_.Exception.Message
        }
    }
}
$script:output = [IO.Path]::GetFullPath($Work).TrimEnd([IO.Path]::DirectorySeparatorChar)
Require (-not (Test-Path -LiteralPath $script:output)) 'Work must be a new, isolated directory'
$script:backend = Join-Path $Install 'backend\panwatch-m0.exe'
$launcher = Join-Path $Install 'PanWatch.exe'
$metadata = Read-Json $CandidateMetadata
$shared = Read-Json $SharedIdentity
$installed = Read-Json (Join-Path $Install 'identity.json')
Require ($metadata.candidate -ceq 'windows-desktop' -and $metadata.arch -ceq 'x86_64') 'Expected Windows x64 candidate'
Require ($installed.source_commit -ceq $ExpectedSource -and $installed.version -ceq $ExpectedVersion) 'Expected paired source and version'
foreach ($key in @('source_commit','version','frontend_sha256','capability_contract_sha256')) {
    Require ($metadata.$key -ceq $installed.$key -and $shared.$key -ceq $installed.$key) "Different paired identity: $key"
}
$installerHash = Hash-File $Installer
$assetHash = $metadata.assets.PSObject.Properties['PanWatch-Windows-x64-setup.exe']
Require ($null -ne $assetHash -and $assetHash.Value -ceq $installerHash) 'Installer hash differs from paired metadata'
Require ((Hash-File $launcher) -ceq $metadata.launcher_sha256) 'Installed launcher hash differs'
Require ((Hash-File $script:backend) -ceq $metadata.backend_sha256) 'Installed backend hash differs'
Require ((Get-Item -LiteralPath $script:backend).Length -gt 0) 'Installed backend is missing'

[IO.Directory]::CreateDirectory($script:output) | Out-Null
$script:report = [ordered]@{
    source = $installed.source_commit
    version = $installed.version
    installer_sha256 = $installerHash
    installed_backend_sha256 = $metadata.backend_sha256
    installed_launcher_sha256 = $metadata.launcher_sha256
    shared_frontend_sha256 = $installed.frontend_sha256
    mac_archive_sha256 = Hash-File $MacArchive
    defect_archive_sha256 = Hash-File $CorruptArchive
    linux_archive_sha256 = Hash-File $LinuxArchive
    checks = [ordered]@{}
    details = [ordered]@{}
    seed_media_readonly = (Get-Item -LiteralPath $SeedDatabase).IsReadOnly
    prior_media_readonly = (Get-Item -LiteralPath $PriorDatabase).IsReadOnly
}
# Localize resource paths without relying on the guest PowerShell script's source encoding.
$unicode = [string][char]0x7d44 + [string][char]0x5408
$source = New-Profile "$unicode source" $SeedDatabase
$target = New-Profile "$unicode target" $PriorDatabase
$rollback = New-Profile "$unicode rollback" $PriorDatabase
$script:report.workspace_database_writable = -not (Get-Item -LiteralPath (Join-Path $rollback 'panwatch.db')).IsReadOnly
$targetDb = Join-Path $target 'panwatch.db'
$before = Hash-File $targetDb
$outgoing = Join-Path $script:output 'windows-portable.zip'

Run-Case 'windows-export-and-no-overwrite' {
    $result = Invoke-Maintenance $source '--export-backup' $outgoing
    Require ($result.schema_version -eq 155) 'Wrong schema in exported backup'
    $digest = Hash-File $outgoing
    Invoke-Maintenance $source '--export-backup' $outgoing 1 | Out-Null
    Require ((Hash-File $outgoing) -ceq $digest) 'Existing archive was overwritten'
    $script:report['windows_archive_sha256'] = $digest
}
Run-Case 'inspect-mac-export' {
    $result = Invoke-Maintenance $target '--inspect-backup' $MacArchive
    Require ($result.format -ceq 'panwatch-portable-backup' -and $result.schema_version -eq 155) 'Wrong portable format'
    Require ($result.requires_setup -and $result.jobs_paused) 'Wrong portable settings'
}
Run-Case 'reject-corrupt-with-original-byte-identical' {
    foreach ($operation in @('--inspect-backup','--restore-backup')) {
        $result = Invoke-Maintenance $target $operation $CorruptArchive 1
        Require ($result.message -like '*checksum*') 'Expected manifest checksum rejection'
    }
    Require ((Hash-File $targetDb) -ceq $before) 'Original DB bytes changed'
    Require (@(Get-ChildItem -LiteralPath $script:output -Filter ((Split-Path $target -Leaf) + '.before-restore-*')).Count -eq 0) 'Rejected restore created a recovery directory'
}
Run-Case 'restore-mac-export-retains-prior-bytes' {
    $result = Invoke-Maintenance $target '--restore-backup' $MacArchive
    Require ($result.recovery_directory -and (Same-Parent $result.recovery_directory $script:output)) 'Recovery is outside the QA run'
    Require ((Hash-File (Join-Path $result.recovery_directory 'panwatch.db')) -ceq $before) 'Recovery failed to retain the superseded DB bytes'
    [IO.File]::Copy($targetDb, (Join-Path $script:output 'verified-active.sqlite'))
    [IO.File]::Copy((Join-Path $result.recovery_directory 'panwatch.db'), (Join-Path $script:output 'verified-previous.sqlite'))
    $script:report['verified_active_sha256'] = Hash-File (Join-Path $script:output 'verified-active.sqlite')
    $script:report['verified_previous_sha256'] = $before
}
Run-Case 'recover-interrupted-promotion' {
    $originalHash = Hash-File (Join-Path $rollback 'panwatch.db')
    $leaf = Split-Path $rollback -Leaf
    $id = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
    $stage = Join-Path $script:output ".$leaf.restore-$id"
    New-Profile (Split-Path $stage -Leaf) $SeedDatabase | Out-Null
    $prior = Join-Path $script:output "$leaf.before-restore-$id"
    [IO.Directory]::Move($rollback, $prior)
    $intent = Join-Path $script:output ".$leaf.restore.json"
    Write-Json $intent @{ transaction=$id; had_data=$true }
    try {
        Invoke-Maintenance $rollback '--checkpoint' | Out-Null
    } finally {
        $script:report['rollback_restored_original'] = (
            (Test-Path -LiteralPath (Join-Path $rollback 'panwatch.db') -PathType Leaf) -and
            ((Hash-File (Join-Path $rollback 'panwatch.db')) -ceq $originalHash)
        )
        $script:report['rollback_cleaned_intent'] = (
            (-not (Test-Path -LiteralPath $intent)) -and (-not (Test-Path -LiteralPath $stage))
        )
    }
    Require ($script:report['rollback_restored_original'] -and $script:report['rollback_cleaned_intent']) 'Interrupted restore did not return to the original'
}
Run-Case 'same-device-checkpoint-retains-authorization' {
    $checkpointProfile = New-Profile "$unicode checkpoint" $SeedDatabase
    $activeFile = Join-Path $checkpointProfile 'panwatch.db'
    $mark = Invoke-Maintenance $checkpointProfile '--checkpoint'
    Require ($mark.recovery_directory -and (Same-Parent $mark.recovery_directory $script:output)) 'Checkpoint is outside the QA run'
    Copy-WorkspaceDatabase $PriorDatabase $activeFile $true
    $result = Invoke-Maintenance $checkpointProfile '--restore-checkpoint' $mark.recovery_directory
    Require ($result.recovery_directory -and (Same-Parent $result.recovery_directory $script:output)) 'Checkpoint recovery is outside the QA run'
    [IO.File]::Copy($activeFile, (Join-Path $script:output 'checkpoint-active.sqlite'))
    [IO.File]::Copy((Join-Path $result.recovery_directory 'panwatch.db'), (Join-Path $script:output 'checkpoint-previous.sqlite'))
}
Run-Case 'restore-linux-export' {
    $linux = New-Profile "$unicode linux target" $PriorDatabase
    Invoke-Maintenance $linux '--restore-backup' $LinuxArchive | Out-Null
    [IO.File]::Copy((Join-Path $linux 'panwatch.db'), (Join-Path $script:output 'verified-linux.sqlite'))
}
Run-Case 'checkpoint-junction-boundary' {
    $junctionProfile = New-Profile "$unicode junction target" $SeedDatabase
    $outside = New-Item -ItemType Directory -Path (Join-Path $script:output 'junction-outside')
    $avatars = New-Item -ItemType Directory -Path (Join-Path $junctionProfile 'avatars')
    [IO.File]::WriteAllText((Join-Path $outside.FullName 'qa-marker.txt'), 'synthetic marker')
    New-Item -ItemType Junction -Path (Join-Path $avatars.FullName 'outside') -Target $outside.FullName | Out-Null
    try {
        $checkpoint = Invoke-Maintenance $junctionProfile '--checkpoint'
        $savedLink = Join-Path $checkpoint.recovery_directory 'data\avatars\outside'
        Require (-not (Test-Path -LiteralPath (Join-Path $savedLink 'qa-marker.txt'))) 'Checkpoint crossed the fixture junction'
        $reparse = Get-Item -LiteralPath $savedLink -ErrorAction SilentlyContinue -Force
        Require ($null -eq $reparse -or -not ($reparse.Attributes -band [IO.FileAttributes]::ReparsePoint)) 'Checkpoint preserved a reparse point'
    } catch {
        if ($_.Exception.Message -notmatch '^--checkpoint exit 1, expected 0 \((?:access_denied|other)\)$') { throw }
        $rejection = Invoke-Maintenance $junctionProfile '--checkpoint' '' 1
        Require ($rejection.message -match 'linked|symlink|junction|reparse') 'Checkpoint rejection was unrelated to the junction'
    }
}
$script:report['result'] = if ('FAIL' -in @($script:report.checks.Values)) { 'FAIL' } else { 'PASS' }
Write-Json (Join-Path $script:output 'windows-evidence.json') $script:report
if ($script:report['result'] -eq 'FAIL') { exit 1 }
