---
title: "群晖 / 飞牛 fnOS Docker 部署盯盘侠与 DeepSeek、Ollama 接入教程 — PanWatch"
headline: "NAS / Docker 常驻部署与高性价比大模型配置指南"
description: "在群晖 Synology、飞牛 fnOS、极空间、Unraid 或 Linux 云服务器上通过 Docker Compose 部署盯盘侠 PanWatch，并一步配通 DeepSeek、硅基流动、OpenRouter、本地 Ollama 与企业微信/飞书/Telegram 推送。"
keywords: "群晖Docker股票盯盘,飞牛fnOS部署PanWatch,极空间Docker投研,DeepSeek接入股票分析,Ollama本地大模型炒股,企业微信飞书股票推送教程"
kicker: "STEP-BY-STEP GUIDE"
---

把盯盘侠部署在 24 小时开机的家庭 NAS（群晖、飞牛 fnOS、极空间、绿联、Unraid）或轻量云服务器上，是最理想的**盘前早报 + 盘中指标共振告警 + 盘后自动复盘**形态。

## 第一步：在 NAS 或 Linux 创建 Compose 项目

在飞牛 fnOS「Docker → Compose」或群晖「Container Manager → 项目」中新建 `panwatch`，填入以下配置（将 `./data` 替换为你 NAS 上的实际持久化文件夹路径）：

```yaml
services:
  panwatch:
    image: sunxiao0721/panwatch:latest
    container_name: panwatch
    restart: unless-stopped
    environment:
      TZ: "Asia/Shanghai"
    ports:
      - "8000:8000"
    volumes:
      - ./data:/app/data
```

启动容器后，访问 `http://你的NAS局域网IP:8000` 设置管理员用户名与强密码。升级版本时始终保留 `./data` 挂载目录即可无缝继承全部持仓、研报历史与提醒规则。

---

## 第二步：接入高性价比 AI 大模型（支持公有云 API 与本地 Ollama）

进入 **设置 → AI 服务商**，按需选择以下任意方案并点击 **「测试连接」**：

| 场景推荐 | Base URL 示例 | 推荐模型配置 | 特点 |
|---|---|---|---|
| **日常主力高性价比** | `https://api.deepseek.com/v1` | `deepseek-chat` / `deepseek-reasoner` | 中文财报与技术面理解扎实，单次分析仅需几分钱 |
| **多模型聚合网关** | 硅基流动 / OpenRouter | 按节点分配快模型与深度推理模型 | 一个 Key 混搭 Claude、GPT、Gemini、Qwen |
| **本地推理** | `http://host.docker.internal:11434/v1` | Ollama 本地 `qwen2.5:14b` / `deepseek-r1:14b` | 使用本机算力处理提示词 |

---

## 第三步：打通随身 IM 消息推送与 HTTPS 手机连接

1. **配置通知渠道**：进入 **设置 → 通知渠道**，粘贴企业微信群机器人 Webhook、飞书/钉钉自定义机器人地址、Telegram Bot Token + Chat ID 或 iOS Bark 推送链接，点击「发送测试消息」确认秒达。
2. **远程手机安全直连**：如需在户外使用原生 iOS / Android 客户端扫码配对，请通过 **Tailscale (`tailscale serve --https=443 8000`)**、Cloudflare Tunnel 或 Caddy/Nginx 为实例启用受信任的 HTTPS 证书（切勿将无密码或弱口令 HTTP 端口直接裸露公网）。
