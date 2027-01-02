---
title: "Download & Self-Host PanWatch — macOS / Windows Desktop, Docker & Mobile App"
headline: "Download PanWatch"
description: "Download PanWatch for Mac or Windows, run your own server with Docker, or connect from your phone."
keywords: "download PanWatch,self-hosted stock tracker Docker,macOS AI stock app,Windows local AI portfolio app"
kicker: "DOWNLOAD & SELF-HOST"
---

## 2. Docker & Docker Compose (Recommended for 24/7 Scheduled Agents)

For continuous intraday price alerts and automated pre-market / closing briefings delivered to Telegram, WeCom, Feishu, DingTalk, Bark, or webhooks, deploy the single official container:

```bash
docker run -d \
  --name panwatch \
  --restart unless-stopped \
  -e TZ=Asia/Shanghai \
  -p 8000:8000 \
  -v panwatch_data:/app/data \
  sunxiao0721/panwatch:latest
```

Open `http://localhost:8000` to create your local admin credentials and connect any OpenAI-compatible provider or local Ollama model. Set `-e TZ=America/New_York` or `-e TZ=UTC` to match your preferred schedule timezone.

---

## 3. Native Mobile Apps (iOS / Android) & Installable PWA

Connect mobile devices directly to your HTTPS-enabled PanWatch instance (`0.24.2+` recommended):

- **iOS**: [Join via Apple TestFlight](https://testflight.apple.com/join/9Dn9fx7A)
- **Android**: [Request closed testing access in Issue #307](https://github.com/TNT-Likely/PanWatch/issues/307)
- **Installable PWA**: Open your PanWatch URL on mobile Safari or Chrome and select **Add to Home Screen**.
