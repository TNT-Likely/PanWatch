param([Parameter(Mandatory=$true)][string]$Work)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($Work)
if (Test-Path -LiteralPath $root) { throw 'Use a new synthetic probe directory' }
[IO.Directory]::CreateDirectory($root) | Out-Null
Add-Type @'
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class PanWatchQaNtfs {
  [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
  private static extern bool CreateHardLink(string link, string existing, IntPtr securityAttributes);
  [DllImport("kernel32.dll", SetLastError=true)]
  private static extern bool FlushFileBuffers(SafeFileHandle handle);
  public static int Link(string link, string source) {
    return CreateHardLink(link, source, IntPtr.Zero) ? 0 : Marshal.GetLastWin32Error();
  }
  public static int Flush(SafeFileHandle handle) {
    return FlushFileBuffers(handle) ? 0 : Marshal.GetLastWin32Error();
  }
}
'@
$deletePath = Join-Path $root 'open-delete-on-close.bin'
$deleteLink = Join-Path $root 'open-delete-created-link.bin'
$share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
$stream = [IO.FileStream]::new(
    $deletePath, [IO.FileMode]::CreateNew, [IO.FileAccess]::ReadWrite, $share,
    4096, [IO.FileOptions]::DeleteOnClose
)
try {
    $stream.WriteByte(37)
    $stream.Flush()
    $openDeleteLink = [PanWatchQaNtfs]::Link($deleteLink, $deletePath)
} finally {
    $stream.Dispose()
}
$regular = Join-Path $root 'regular.bin'
[IO.File]::WriteAllBytes($regular, [byte[]]@(37))
$closedLink = [PanWatchQaNtfs]::Link((Join-Path $root 'closed-created-link.bin'), $regular)
$reader = [IO.File]::OpenRead($regular)
try {
    $readOnlyFlush = [PanWatchQaNtfs]::Flush($reader.SafeFileHandle)
} finally {
    $reader.Dispose()
}
$writer = [IO.File]::Open($regular, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite)
try {
    $readWriteFlush = [PanWatchQaNtfs]::Flush($writer.SafeFileHandle)
} finally {
    $writer.Dispose()
}
$result = [ordered]@{
    link_while_delete_on_close_win32_error = $openDeleteLink
    link_regular_closed_win32_error = $closedLink
    flush_readonly_win32_error = $readOnlyFlush
    flush_readwrite_win32_error = $readWriteFlush
}
$json = $result | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $root 'ntfs-results.json'), $json, (New-Object Text.UTF8Encoding($false)))
$json
