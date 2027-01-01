param([string]$Backend, [string]$Seeds, [string]$Work, [string]$Receipt)
$ErrorActionPreference = 'Stop'
$script:output = New-Item -ItemType Directory -Path $Work
$utf8 = [Text.UTF8Encoding]::new($false)

function Require([bool]$Condition, [string]$Reason) {
    if (-not $Condition) { throw $Reason }
}
function Hash-File([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Attributes([string]$Path) {
    $attributes = [IO.File]::GetAttributes($Path)
    return [ordered]@{
        flags = [int]$attributes
        read_only = [bool]($attributes -band [IO.FileAttributes]::ReadOnly)
    }
}
function Set-ReadOnly([string]$Path, [bool]$ReadOnly) {
    $file = Get-Item -LiteralPath $Path
    $file.IsReadOnly = $ReadOnly
}
function New-Profile([string]$Path, [string]$Database) {
    [void][IO.Directory]::CreateDirectory($Path)
    [IO.File]::Copy($Database, (Join-Path $Path 'panwatch.db'))
}
function Invoke-Maintenance([string]$Data, [string]$Flag, [string]$Argument = '') {
    $nativeArguments = @('--data-dir', ('"' + $Data + '"'), $Flag)
    if ($Argument) { $nativeArguments += ('"' + $Argument + '"') }
    $stdio = [Guid]::NewGuid().ToString('N')
    $stdout = Join-Path $Work "$stdio.stdout"
    $stderr = Join-Path $Work "$stdio.stderr"
    $process = Start-Process -FilePath $Backend -ArgumentList $nativeArguments -PassThru -Wait `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    $lines = @(Get-Content -LiteralPath $stdout -Encoding UTF8)
    $payload = if ($lines.Count) { $lines[-1] | ConvertFrom-Json }
    $message = if ($payload.message -ceq 'The backup file or data directory could not be used.') {
        $payload.message
    } elseif ($payload.message) { 'Other bounded backup message' }
    return @{
        exit_code = $process.ExitCode
        message = $message
        json_present = $null -ne $payload
        stderr_present = (Get-Item -LiteralPath $stderr).Length -gt 0
        recovery_directory = $payload.recovery_directory
    }
}
function Public-Maintenance($Run) {
    return [ordered]@{
        exit_code = $Run.exit_code; message = $Run.message
        json_present = $Run.json_present; stderr_present = $Run.stderr_present
    }
}
function Invoke-Overwrite([string]$From, [string]$To) {
    try {
        [IO.File]::Copy($From, $To, $true)
        return @{ passed = $true }
    } catch {
        $exception = $_.Exception
        $inner = if ($exception.InnerException) { $exception.InnerException } else { $exception }
        return @{
            passed = $false; error = $exception.GetType().FullName
            inner_error = $inner.GetType().FullName; inner_hresult = $inner.HResult
        }
    }
}

$report = [ordered]@{ cases = [ordered]@{} }
foreach ($readOnly in @($false, $true)) {
    $case = if ($readOnly) { 'readonly' } else { 'writable' }
    $directory = Join-Path $Work $case
    [void][IO.Directory]::CreateDirectory($directory)
    $seed = Join-Path $directory 'seed.db'
    $prior = Join-Path $directory 'prior.db'
    [IO.File]::Copy((Join-Path $Seeds 'seed.db'), $seed)
    [IO.File]::Copy((Join-Path $Seeds 'prior.db'), $prior)
    Set-ReadOnly $seed $readOnly
    Set-ReadOnly $prior $readOnly
    $seedHash = Hash-File $seed
    $priorHash = Hash-File $prior
    $observed = [ordered]@{
        seed = (Attributes $seed); prior_seed = (Attributes $prior)
        seed_sha256 = $seedHash; prior_seed_sha256 = $priorHash
    }
    $report.cases[$case] = $observed
    $localized = [string][char]0x7d44 + [string][char]0x5408
    $name = "$localized rollback"
    $tx = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
    $rollback = Join-Path $directory $name
    $staged = Join-Path $directory ".$name.restore-$tx"
    $previous = Join-Path $directory "$name.before-restore-$tx"
    $intent = Join-Path $directory ".$name.restore.json"
    $activeDb = Join-Path $rollback 'panwatch.db'
    $stagedDb = Join-Path $staged 'panwatch.db'
    New-Profile $rollback $prior
    New-Profile $staged $seed
    $observed.rollback_original = Attributes $activeDb
    $observed.staged = Attributes $stagedDb
    [IO.Directory]::Move($rollback, $previous)
    [IO.File]::WriteAllText($intent, ('{"transaction":"' + $tx + '","had_data":true}'), $utf8)
    $recovered = Invoke-Maintenance $rollback '--checkpoint'
    $observed.interrupted_checkpoint = Public-Maintenance $recovered
    $observed.original_restored = (Test-Path -LiteralPath $activeDb -PathType Leaf) -and ((Hash-File $activeDb) -ceq $priorHash)
    $observed.intent_left = Test-Path -LiteralPath $intent
    $observed.stage_left = Test-Path -LiteralPath $staged
    if ($readOnly -and $observed.stage_left) {
        Set-ReadOnly $stagedDb $false
        $observed.normalized_stage = Attributes $stagedDb
        $observed.normalized_interrupted_checkpoint = Public-Maintenance (Invoke-Maintenance $rollback '--checkpoint')
        $observed.normalized_original_restored = (Hash-File $activeDb) -ceq $priorHash
        $observed.normalized_intent_cleaned = (-not (Test-Path -LiteralPath $intent)) -and (-not (Test-Path -LiteralPath $staged))
    }

    $checkpoint = Join-Path $directory "$localized checkpoint"
    New-Profile $checkpoint $seed
    $activeDb = Join-Path $checkpoint 'panwatch.db'
    $observed.checkpoint_active = Attributes $activeDb
    $made = Invoke-Maintenance $checkpoint '--checkpoint'
    $observed.same_device_checkpoint = Public-Maintenance $made
    if ($made.exit_code -eq 0 -and $made.recovery_directory) {
        $checkpointValue = Hash-File (Join-Path $made.recovery_directory 'data/panwatch.db')
        $observed.overwrite = Invoke-Overwrite $prior $activeDb
        $observed.bytes_after_overwrite = Hash-File $activeDb
        if ($readOnly -and -not $observed.overwrite.passed) {
            Set-ReadOnly $activeDb $false
            $observed.normalized_checkpoint_active = Attributes $activeDb
            $observed.normalized_overwrite = Invoke-Overwrite $prior $activeDb
        }
        if ($observed.overwrite.passed -or $observed.normalized_overwrite.passed) {
            $restored = Invoke-Maintenance $checkpoint '--restore-checkpoint' $made.recovery_directory
            $observed.restore_checkpoint = Public-Maintenance $restored
            $observed.checkpoint_content_restored = (Hash-File $activeDb) -ceq $checkpointValue
            $observed.prior_content_retained = $restored.recovery_directory -and
                (Hash-File (Join-Path $restored.recovery_directory 'panwatch.db')) -ceq $priorHash
        }
    }
}

$a = $report.cases.writable
$b = $report.cases.readonly
$report.hypothesis_reproduced = (
    $a.seed_sha256 -ceq $b.seed_sha256 -and $a.prior_seed_sha256 -ceq $b.prior_seed_sha256 -and
    -not $a.staged.read_only -and $b.staged.read_only -and
    -not $a.checkpoint_active.read_only -and $b.checkpoint_active.read_only -and
    $a.interrupted_checkpoint.exit_code -eq 0 -and $a.original_restored -and -not $a.intent_left -and -not $a.stage_left -and
    $b.interrupted_checkpoint.exit_code -eq 1 -and $b.original_restored -and $b.intent_left -and $b.stage_left -and
    $b.normalized_interrupted_checkpoint.exit_code -eq 0 -and $b.normalized_original_restored -and $b.normalized_intent_cleaned -and
    $a.same_device_checkpoint.exit_code -eq 0 -and $b.same_device_checkpoint.exit_code -eq 0 -and
    $a.overwrite.passed -and -not $b.overwrite.passed -and $b.overwrite.inner_error -eq 'System.UnauthorizedAccessException' -and
    $b.bytes_after_overwrite -ceq $b.seed_sha256 -and $b.normalized_overwrite.passed -and
    $a.restore_checkpoint.exit_code -eq 0 -and $b.restore_checkpoint.exit_code -eq 0 -and
    $a.checkpoint_content_restored -and $b.checkpoint_content_restored -and $a.prior_content_retained -and $b.prior_content_retained
)
[IO.File]::WriteAllText($Receipt, (($report | ConvertTo-Json -Depth 8) + "`n"), $utf8)
Require $report.hypothesis_reproduced 'ReadOnly controlled A/B observations differed from the proposed mechanism'
