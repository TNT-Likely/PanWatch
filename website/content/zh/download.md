---
title: "下载与自托管部署盯盘侠 PanWatch — macOS / Windows 免 Docker 桌面版、Docker 与移动 App"
headline: "下载与部署"
description: "免费获取 开源的盯盘侠 PanWatch：支持 Apple Silicon Mac 与 Windows 11 免 Docker 本地桌面版、Docker / 群晖 / 飞牛 NAS 一键容器部署，以及 iOS TestFlight、Android 与 PWA。"
keywords: "盯盘侠下载,PanWatch下载,PanWatch桌面版,Docker股票盯盘部署,Mac开源看盘AI软件,Windows本地AI炒股软件"
kicker: "DOWNLOAD & SELF-HOST"
---

## 1. 桌面客户端（macOS / Windows · 支持免 Docker 本地运行）

**PanWatch Desktop 0.2.0 预览版** 支持 **Apple 芯片 Mac（M1/M2/M3/M4）** 与 **Windows 11 x64**：

- **Full 全功能版（推荐个人单机）**：自带本地后端运行时，**无需安装 Docker**，双击即可在本机创建私有账号与 SQLite 数据库；首次截取 K 线图时按需下载缓存截图组件。
- **Lite 轻量版**：适合已在云服务器或 NAS 部署了 PanWatch 服务端（0.27.x+）的用户，通过 HTTPS 连接远端工作区。

**[前往 GitHub Releases 下载最新安装包 (macOS `.dmg` / Windows `.exe`)](https://github.com/TNT-Likely/PanWatch/releases/tag/desktop/0.2.0)**

阅读完整安装、工作区切换与数据备份说明：[macOS / Windows 桌面版使用指南](/zh/docs/desktop-macos/)

---

## 2. Docker & Docker Compose 自托管（推荐 7×24 自动盯盘推送）

如果你希望在休市之外由 **定时 Agent** 自动执行盘前展望、盘中异动监控与盘后日报，并实时推送到企业微信、飞书、钉钉或 Telegram，推荐在云服务器、群晖 Synology、飞牛 fnOS、极空间或 Unraid 上通过 Docker 常驻运行：

```bash
docker run -d \
  --name panwatch \
  --restart unless-stopped \
  -e TZ=Asia/Shanghai \
  -p 8000:8000 \
  -v panwatch_data:/app/data \
  sunxiao0721/panwatch:latest
```

或者使用 `docker-compose.yml` 编排：

```yaml
services:
  panwatch:
    image: sunxiao0721/panwatch:latest
    container_name: panwatch
    environment:
      TZ: "Asia/Shanghai"
      # 如在极简低内存机器且不需要 K 线无头浏览器截图，可取消下行注释：
      # PLAYWRIGHT_SKIP_BROWSER_INSTALL: "1"
    ports:
      - "8000:8000"
    volumes:
      - panwatch_data:/app/data
    restart: unless-stopped

volumes:
  panwatch_data:
```

启动后浏览器打开 `http://localhost:8000` 创建首个管理员账号，跟随内置的**首次配置向导**接入 DeepSeek、硅基流动、OpenRouter、OpenAI 或本机 Ollama 模型即可。

---

## 3. 移动端 App（iOS / Android）与可安装 PWA

自托管服务端配置好可信 HTTPS 域名（如 Caddy / Nginx 反代或 Tailscale HTTPS）并升级至 `0.24.2+` 后，可直连原生移动客户端：

- **iOS (iPhone / iPad)**：[点击加入 Apple TestFlight 公开测试](https://testflight.apple.com/join/9Dn9fx7A)
- **Android**：[在 GitHub Issue #307 提交 Google 账号加入封闭测试](https://github.com/TNT-Likely/PanWatch/issues/307)
- **PWA 免安装模式**：手机浏览器直接打开你的 PanWatch 网页端，点击系统分享菜单中的 **「添加到主屏幕」**，即可获得沉浸式全屏体验。

配对方式：在 Web 顶栏通知铃铛左侧点击**手机图标**（或进入 **设置 → 连接手机**）生成 3 分钟有效期的配对二维码，手机扫码并在网页端确认授权，即可颁发随时可吊销的只读设备凭证。
