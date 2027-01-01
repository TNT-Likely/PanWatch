param([ValidateSet('lite','full')][string]$Edition)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -cne 'TNT-Likely/PanWatch' -or $env:GITHUB_REF_NAME -ne 'test/desktop-020-webview') {throw 'Only disposable CI runners are allowed'}
$os = Get-CimInstance Win32_OperatingSystem
if ($os.ProductType -ne 3 -or -not [Environment]::Is64BitOperatingSystem) { throw 'Not a disposable Server x64 OS' }
$versions = @{lite='b5a6a329a50a6334c10efd2f1e9c79e86da57c81e753410dbc21ff15992f49aa';full='b725d18c684cd936daa433b9d47a315af55a1fd31d792a7adda5591f3ac69976'}
$sha = 'ef2bdb00364a636bcb83472c2a407873de7a5c8e'
$ui = '45aaa05f774e6b44283ba39250ee1c310f735a6354481c9fd7377293cc412308'
$work = $env:RUNNER_TEMP
$log = [ordered]@{source_commit=$sha;frontend_sha256=$ui;version='0.2.0';edition=$Edition;os=$os.Caption;build=$os.Version;result='INCOMPLETE';run_id=$env:GITHUB_RUN_ID;build_run_id='53216451587';artifact_id=18431589140;stage='initial'}
function Snapshot {
    $id = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    $paths = @("HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$id","HKCU:\Software\Microsoft\EdgeUpdate\Clients\$id","HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$id")
    $pv = @($paths | ForEach-Object { (Get-ItemProperty -LiteralPath $_ -Name pv -ErrorAction SilentlyContinue).pv } | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' -and [version]$_ -gt [version]'0.0.0.0' })
    $roots = @(${env:ProgramFiles(x86)},$env:PROGRAMFILES,$env:LOCALAPPDATA)
    $apps = @($roots | ForEach-Object {Get-ChildItem -Path (Join-Path $_ 'Microsoft\EdgeWebView\Application\*\msedgewebview2.exe') -File -ErrorAction SilentlyContinue})
    return [ordered]@{registered=$pv.Count -gt 0;registry_versions=$pv;runtime_binary=$apps.Count -gt 0;binary_versions=@($apps | ForEach-Object {$_.VersionInfo.FileVersion});roots_checked=$roots.Count}
}
function Confirm([bool]$ok,[string]$msg){if (-not $ok){throw $msg}}
function Log-Stage([string]$stage){$log.stage=$stage; $log|ConvertTo-Json -Depth 8|Set-Content -LiteralPath "$work/webview-check.json" -Encoding utf8;Write-Host "Step $stage"}
try {
    $setup = @(Get-ChildItem -Path "$work/packages/windows-$Edition/PanWatch-$Edition-Windows-x64-setup.exe")
    Confirm ($setup.Count -eq 1) 'Installer not present'
    $installer = $setup[0].FullName
    $log.installer_sha256 = (Get-FileHash $installer -Algorithm SHA256).Hash.ToLowerInvariant()
    Confirm ($log.installer_sha256 -ceq $versions[$Edition]) 'Installer bytes differ'
    $log.authenticode=(Get-AuthenticodeSignature $installer).Status.ToString()
    Confirm ($log.authenticode -eq 'NotSigned') 'Unexpected signature'
    $receipt = Get-Content -Raw "$work/packages/windows-$Edition/windows-candidate.json" | ConvertFrom-Json
    Confirm ($receipt.source_commit -eq $sha -and $receipt.frontend_sha256 -eq $ui -and $receipt.edition -eq $Edition) 'Archive identity differs'
    $appDir=Join-Path $env:LOCALAPPDATA 'PanWatch'
    Confirm (-not (Test-Path -LiteralPath $appDir)) 'Unexpected app on CI runner'
    $log.initial = Snapshot
    Log-Stage 'prepare-prerequisite'
    if ($log.initial.runtime_binary) {
        # Only invoke the Microsoft-signed Evergreen installer for this disposable runner.
        $helper = Get-ChildItem -Path (Join-Path ${env:ProgramFiles(x86)} 'Microsoft\EdgeWebView\Application\*\Installer\setup.exe') -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        Confirm ($null -ne $helper) 'Runtime preinstalled but setup unavailable'
        $signature=Get-AuthenticodeSignature -LiteralPath $helper.FullName
        Confirm ($signature.Status -eq 'Valid' -and $signature.SignerCertificate.Subject -like '*Microsoft Corporation*') 'Microsoft installer signature required'
        $prep=Start-Process -FilePath $helper.FullName -ArgumentList '--uninstall --msedgewebview --system-level --force-uninstall' -PassThru
        Confirm ($prep.WaitForExit(120000)) 'Prerequisite preparation timeout'
        $log.preparation_exit=$prep.ExitCode
    }
    $log.webview_before=Snapshot
    Log-Stage 'before-nsis'
    Confirm (-not $log.webview_before.registered -and -not $log.webview_before.runtime_binary) 'Missing-runtime precondition unavailable'
    $started=[DateTime]::UtcNow
    $nsis=Start-Process -FilePath $installer -ArgumentList '/S' -PassThru
    Confirm ($nsis.WaitForExit(330000)) 'Installation timeout'
    $log.setup_seconds=[math]::Round(([DateTime]::UtcNow-$started).TotalSeconds,2)
    $log.setup_exit=$nsis.ExitCode
    $log.webview_after=Snapshot
    Log-Stage 'after-nsis'
    Confirm ($log.setup_exit -eq 0 -and $log.webview_after.registered -and $log.webview_after.runtime_binary) 'Runtime was not installed by the package'
    $installed=Get-Content -Raw "$appDir/identity.json" | ConvertFrom-Json
    Confirm ($installed.source_commit -eq $sha -and $installed.frontend_sha256 -eq $ui -and $installed.edition -eq $Edition) 'Installed identity mismatch'
    $app="$appDir/PanWatch.exe"
    Confirm ((Get-FileHash $app).Hash -eq $receipt.launcher_sha256) 'Launcher hash mismatch'
    Confirm ((Test-Path "$appDir/backend/panwatch-m0.exe") -eq ($Edition -eq 'full')) 'Backend payload mismatch'
    $log.installed=$true
    $p=Start-Process -FilePath $app -PassThru
    $until=[DateTime]::UtcNow.AddSeconds(70)
    do {
        $child=Get-CimInstance Win32_Process -Filter "ParentProcessId = $($p.Id) AND Name = 'msedgewebview2.exe'" | Select-Object -First 1
        if ($child -or $p.HasExited) {break}
        Start-Sleep -Milliseconds 450
    } while ([DateTime]::UtcNow -lt $until)
    Confirm ($null -ne $child -and -not $p.HasExited) 'Missing app-owned WebView2'
    $binary = Get-Item -LiteralPath $child.ExecutablePath
    $signed = Get-AuthenticodeSignature -LiteralPath $binary.FullName
    $log.webview_launch=[ordered]@{owned_process=$child.ParentProcessId -eq $p.Id;version=$binary.VersionInfo.FileVersion;publisher=$signed.SignerCertificate.GetNameInfo('SimpleName',$false);signature=$signed.Status.ToString()}
    Confirm ($signed.Status -eq 'Valid' -and $signed.SignerCertificate.Subject -like '*Microsoft Corporation*') 'Unexpected runtime publisher'
    Confirm ($log.webview_after.binary_versions -contains $log.webview_launch.version) 'Wrong runtime version'
    $log.result='PASS'
    Log-Stage 'complete'
} finally {
    $log|ConvertTo-Json -Depth 8|Set-Content -LiteralPath "$work/webview-check.json" -Encoding utf8
    $log|ConvertTo-Json -Depth 8
}
