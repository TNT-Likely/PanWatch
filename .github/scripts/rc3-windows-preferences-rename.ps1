param([Parameter(Mandatory)][string]$Probe)
$ErrorActionPreference = 'Stop'
$root = Join-Path ([IO.Path]::GetTempPath()) ('panwatch-pref-probe-' + [Guid]::NewGuid())
$destination = Join-Path $root 'workspaces.json'
$old = '{"mode":"local"}'
$results = [ordered]@{
  powershell = $PSVersionTable.PSVersion.ToString()
  os = [Environment]::OSVersion.Version.ToString()
}
function Reset-Target {
  [IO.File]::WriteAllText($destination, $old)
}
function Run-Rename {
  $output = & $Probe $destination
  if ($LASTEXITCODE -ne 0 -or $output -notmatch '^-?\d+$') { throw 'Rust probe returned invalid result' }
  [int]$output
}
function Read-Mode {
  ([IO.File]::ReadAllText($destination) | ConvertFrom-Json).mode
}
function Test-Sharing([IO.FileShare]$Share) {
  Reset-Target
  $reader = [IO.File]::Open($destination, 'Open', 'Read', $Share)
  try {
    $code = Run-Rename
  } finally { $reader.Dispose() }
  [ordered]@{ win32 = $code; mode = Read-Mode }
}
try {
  New-Item -ItemType Directory -Path $root | Out-Null
  Reset-Target
  $results.no_reader = [ordered]@{ win32 = Run-Rename; mode = Read-Mode }

  $results.explicit_read_write_share = Test-Sharing ([IO.FileShare]::ReadWrite)
  $results.explicit_read_write_delete_share = Test-Sharing ([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete)

  Reset-Target
  $code = @(Get-Content -LiteralPath $destination -Raw | ForEach-Object {
    if ($_ -ne $old) { throw 'Get-Content returned unexpected fixture' }
    Run-Rename
  })
  if ($code.Count -ne 1) { throw 'Expected one raw content item' }
  $results.during_get_content_raw = [ordered]@{ win32 = $code[0]; mode = Read-Mode }

  Reset-Target
  $read = Get-Content -LiteralPath $destination -Raw
  if ($read -ne $old) { throw 'Get-Content returned unexpected fixture' }
  $results.after_get_content_raw = [ordered]@{ win32 = Run-Rename; mode = Read-Mode }
  $results | ConvertTo-Json -Depth 4 -Compress
  if ($results.no_reader.win32 -ne 0 -or $results.no_reader.mode -ne 'remote' -or $results.after_get_content_raw.win32 -ne 0) {
    throw 'Rename control failed'
  }
} finally {
  if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
