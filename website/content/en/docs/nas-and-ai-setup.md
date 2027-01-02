---
title: "Docker, Home NAS, DeepSeek & Local Ollama Setup Guide — PanWatch"
headline: "24/7 Docker / NAS Deployment & LLM Configuration"
description: "Deploy PanWatch on Synology, Unraid, Linux VPS, or home NAS with Docker Compose, connect DeepSeek, OpenAI, Claude, OpenRouter, or local Ollama models, and configure Telegram/Webhook notifications."
keywords: "Synology Docker stock monitor,Unraid self-hosted stock AI,Ollama local stock analysis tutorial,DeepSeek PanWatch setup"
kicker: "STEP-BY-STEP GUIDE"
---

Running PanWatch on an always-on home NAS or lightweight Linux VPS unlocks automated pre-market briefings, intraday confluence alerts, and closing reports without keeping your laptop awake.

## 1. Deploy with Docker Compose

```yaml
services:
  panwatch:
    image: sunxiao0721/panwatch:latest
    container_name: panwatch
    restart: unless-stopped
    environment:
      TZ: "Asia/Shanghai" # Or America/New_York, UTC, Europe/London
    ports:
      - "8000:8000"
    volumes:
      - ./data:/app/data
```

Visit `http://<your-host-ip>:8000` to create your account. Keep `./data` mounted across image upgrades to preserve SQLite holdings, schedules, and historical memos.

## 2. Connect OpenAI-Compatible Providers or Local Ollama

Navigate to **Settings → AI Services**:

- **Cloud SOTA / Cost-Effective**: Connect OpenAI, Anthropic-compatible routers, OpenRouter, DeepSeek (`https://api.deepseek.com/v1`), or Gemini. Run a quick connection check before saving as default.
- **Local inference**: Point Base URL to `http://host.docker.internal:11434/v1` to send model requests to **Ollama** on the host when this address is reachable from the container.

## 3. Enable Notifications & HTTPS Mobile Pairing

Configure **Telegram, Webhooks, Bark, Feishu, WeCom, or DingTalk** under **Settings → Notification Channels**, and expose your instance over trusted HTTPS (via Tailscale HTTPS or Caddy/Nginx reverse proxy) whenever pairing the native iOS or Android app.
