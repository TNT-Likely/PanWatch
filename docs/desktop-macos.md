# PanWatch Desktop for macOS and Windows

[简体中文](desktop-macos.zh-CN.md)

## Choose an installer

[PanWatch Desktop 0.3.0](https://github.com/TNT-Likely/PanWatch/releases/tag/desktop/0.3.0) loads the interface from your computer in both editions. Choose **Full** for a local workspace without Docker or Python, or to switch between local and remote workspaces. Choose **Lite** if you only need an existing PanWatch Cloud 0.27.x server over HTTPS.

- **macOS 14+ · Apple silicon** · [Full](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Full-macOS-arm64.dmg) · [Lite](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Lite-macOS-arm64.dmg)
- **Windows 11 x64** · [Full](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Full-Windows-x64-setup.exe) · [Lite](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Lite-Windows-x64-setup.exe)

## Install and choose a workspace

1. Compare your installer with the [SHA-256 checksums](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/SHA256SUMS.txt). On a Mac, open the signed and notarized DMG and drag **PanWatch** to **Applications**. On Windows, run the installer as your current user. **Windows installers are unsigned.** SmartScreen may show a warning or your device policy may block installation. If WebView2 is missing, the installer needs internet access to download it.
2. To use Full locally, select **This computer** and create an account. For a remote workspace, choose **Remote server** in Full or open Lite. Enter your server address, such as `https://panwatch.example.com`, and sign in with your server account. The server needs a trusted TLS certificate.
3. Use **PanWatch → Workspace…** to switch connections. **Settings → Workspace** shows the current connection and version.

In a local workspace, closing the window keeps the service running. Reopen it from the menu bar on macOS or the system tray on Windows. **Quit PanWatch** stops the local service and scheduled tasks.

In a remote workspace, your server stores data, generates reports, and runs alerts. Scheduled tasks continue while your computer is off as long as the server stays online. Phone pairing and MCP connections use the server's HTTPS address.

## Prepare chart capture tools

Full can start a local workspace and export PDFs without downloading chart tools. The first local chart capture downloads about 129 MiB on macOS or 142 MiB on Windows. PanWatch verifies the files and caches them in that workspace.

To prepare ahead of time, open **Settings → Workspace → Chart capture tools → Download now**. You can leave Settings while the download runs. Keep PanWatch running. If the download fails, check free space and connectivity to `files.pythonhosted.org` and `cdn.playwright.dev`, then retry on the same page. Remote workspaces use the server's capture tools.

## Upgrade or switch editions

Both editions require a manual upgrade. If you have a local workspace, export a backup in Full first. Choose **Quit PanWatch** and install the new version in the same location. On macOS, replace the copy in **Applications**. On Windows, run the installer under the same user account. Setup automatically cleans up obsolete interface files it can verify against earlier versions.

Changing editions preserves workspaces, sessions and local data. Lite can only open remote workspaces. If you switch back to Full, you can open the saved local workspace again.

## Back up local data

In Full's local workspace, choose **PanWatch → Export Backup…** to save a portable ZIP. Choose **PanWatch → Restore Backup…**, select the archive, and confirm the replacement. PanWatch keeps the previous local data as a recovery point. Review accounts, holdings, rules and history before re-enabling schedules.

Portable backups omit sign-in credentials, AI keys, notification destinations and the chart cache. Reconfigure external services as needed. After a restore, download the chart tools again or let the first capture do it. Manage remote workspace backups on the server.

## Internal Mac builds

If a maintainer gives you a test DMG, compare it with the SHA-256 checksum supplied for that build. An ad hoc signature on a test build only verifies bundle integrity. Keep Gatekeeper enabled.
