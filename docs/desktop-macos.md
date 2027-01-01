# PanWatch desktop for macOS

[简体中文](desktop-macos.zh-CN.md)

PanWatch desktop runs on Apple Silicon Macs with macOS 14 or later. Both desktop editions open the interface from their installed files.

## Choose an installer

When a desktop release offers both editions, choose **Lite** if you already have a compatible PanWatch server. Choose **Full** to run a local service on your Mac or switch between local and remote workspaces. Full includes the local runtime and its dependencies. The single macOS installer in the 0.1.0 release includes the local service and supports both workspace modes.

To switch editions, quit PanWatch and replace the copy in **Applications** with the other edition. PanWatch keeps your workspaces, sign-in sessions, and local data. If your last workspace was local and you install Lite, the app prompts you to install Full or choose a remote workspace. Reinstalling Full lets you open your saved local workspace.

## Install and choose a workspace

1. Open the macOS arm64 DMG for your edition, drag **PanWatch** into **Applications**, and start it.
2. In Full, select **Local** to create an account and store data on this Mac. Either edition can use **Remote** to connect to an existing PanWatch server. Enter its HTTPS origin, such as `https://panwatch.example.com`, and sign in using the account on that server. Use a trusted TLS certificate and a server compatible with the PanWatch version listed in the desktop release.
3. Use **PanWatch → Workspace…** to change the connection. The app shows the current workspace and its versions in **Settings**.

In Remote mode, the selected server handles data, reports, and alerts. Its scheduled tasks can keep running while the Mac is offline or PanWatch is closed. Phone pairing and MCP connection details use the HTTPS server address in this mode.

Local mode keeps the service running while the window is closed. Reopen the window from the PanWatch menu bar icon. Choose **Quit PanWatch** to stop the local service and its scheduled tasks.

## Back up local data

Choose **PanWatch → Export Backup…** in the local workspace to save a portable ZIP. To import it, choose **PanWatch → Restore Backup…**, select the archive, and confirm the replacement. PanWatch saves the previous local data as a recovery point. Review the restored accounts, holdings, rules, and histories before you re-enable schedules and reconnect external services. Portable backups omit sign-in credentials, AI keys and notification destinations, so configure them again where needed.

Remote workspace data and backups are managed on the server.

## Internal test builds

Internal DMGs are for maintainer-provided testing. An ad hoc signature verifies bundle integrity on the test machine. A distribution build requires Developer ID signing and Apple notarization. Use the candidate checksum supplied with an internal build. Keep Gatekeeper enabled.
