# PanWatch 桌面版安装指南（macOS 与 Windows）

[English](desktop-macos.md)

## 选择安装包

[PanWatch 桌面版 0.3.0](https://github.com/TNT-Likely/PanWatch/releases/tag/desktop/0.3.0) 的两个版本都从本机加载界面。需要在电脑上运行服务，或在本机和远端工作区之间切换，选 **Full 完整版**，无需安装 Docker 或 Python。如果只需通过 HTTPS 连接已有的 PanWatch Cloud 0.27.x 服务，选 **Lite 轻量版**。

- **macOS 14+ · Apple 芯片** · [Full](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Full-macOS-arm64.dmg) · [Lite](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Lite-macOS-arm64.dmg)
- **Windows 11 x64** · [Full](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Full-Windows-x64-setup.exe) · [Lite](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/PanWatch-Lite-Windows-x64-setup.exe)

## 安装和连接

1. 核对安装包的 [SHA-256 校验值](https://github.com/TNT-Likely/PanWatch/releases/download/desktop/0.3.0/SHA256SUMS.txt)。Mac 用户打开已签名并通过 Apple 公证的 DMG，把 **PanWatch** 拖进**应用程序**。Windows 用户用当前账号运行安装程序。**Windows 安装包未签名**，SmartScreen 可能提示风险，设备策略也可能阻止安装。缺少 WebView2 时需要联网补装。
2. 在 Full 中选择**使用本机**，创建账号并把数据保存在这台电脑上。要连接已有服务，在 Full 中选择**连接远端**，或直接打开 Lite。填入 `https://panwatch.example.com` 这样的 HTTPS 地址，使用服务器上的账号登录。服务器需要可信的 TLS 证书。
3. 通过 **PanWatch → 工作区…** 切换连接。在**设置 → 工作区**中查看当前连接和版本。

本机模式下，关闭窗口后服务继续运行。可通过 Mac 菜单栏或 Windows 系统托盘中的 PanWatch 图标重新打开窗口。选择**退出 PanWatch**会停止本机服务及其计划任务。

远端模式下，由服务器保存数据、生成报告并执行提醒。只要服务器在线，电脑关机后仍会执行计划任务。手机配对和 MCP 连接都使用服务器的 HTTPS 地址。

## 准备 K 线截图组件

Full 启动本机工作区和导出 PDF 时无需下载截图组件。首次在本机截取 K 线图时，应用会下载组件，Mac 约 129 MiB，Windows 约 142 MiB。文件校验通过后会缓存在当前工作区。

如需提前准备，打开**设置 → 工作区 → K 线截图组件**，选择**提前下载**。保持 PanWatch 运行即可切换到其他页面。下载失败时，请检查磁盘空间以及能否访问 `files.pythonhosted.org` 和 `cdn.playwright.dev`，再回到原页面重试。远端工作区由服务器处理截图。

## 升级或切换版本

两个版本都需手动升级。如果有本机工作区，先在 Full 中导出备份。选择**退出 PanWatch**，然后在原位置覆盖安装。Mac 用户替换**应用程序**里的 PanWatch。Windows 用户使用原来的系统账号运行安装程序，安装程序会自动清理可核实的旧版界面文件。

切换版本会保留工作区、登录会话和本机数据。Lite 只能连接远端，装回 Full 后就能再次打开已保存的本机工作区。

## 备份本机数据

在 Full 的本机工作区中选择 **PanWatch → 导出备份…**，保存便携 ZIP。恢复时选择 **PanWatch → 恢复备份…**，选中归档并确认替换。PanWatch 会保留恢复前的本机数据。恢复后先核对账号、持仓、规则和历史，再按需重新开启调度。

便携备份不包含登录凭据、AI 密钥、通知目的地和截图组件缓存。请按需重新配置外部服务。截图组件可提前下载，也可在恢复后首次截图时自动下载。远端工作区的数据备份由服务器管理。

## Mac 内部试装包

如需试用维护者提供的内部 DMG，请核对随包提供的 SHA-256。内部试装包的临时签名仅用于核对完整性，请保持 Gatekeeper 开启。
