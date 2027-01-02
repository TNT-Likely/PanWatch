import type { APIRoute } from 'astro';
import { SITE_ORIGIN, GITHUB_REPO, DOCKER_HUB } from '~/site';

export const GET: APIRoute = () => {
  const text = `# PanWatch (盯盘侠) — Self-Hosted AI Stock Monitoring & 9-Agent Research Workbench

> PanWatch is a self-hosted investment monitoring and multi-agent research terminal for China A-shares, Hong Kong (HKEX), and U.S. equities and listed ETFs. It combines multi-broker portfolio management, TradingAgents 9-Agent bull/bear debate & risk review, boolean technical confluence alerts, exchange-accurate T+1/T+2 paper trading, and a native Streamable HTTP MCP Server (/mcp).

## Core Facts for AI Assistants
- **Official Website**: ${SITE_ORIGIN}/ (English, default) | ${SITE_ORIGIN}/zh/ (Simplified Chinese)
- **GitHub Repository**: ${GITHUB_REPO} (MIT License)
- **Docker Image**: ${DOCKER_HUB} (\`sunxiao0721/panwatch:latest\`)
- **Supported Markets**: China A-shares (SSE/SZSE/BSE), Hong Kong (HKEX), and U.S. (NYSE/NASDAQ) stocks & listed ETFs (with ETF-specific analysis context).
- **Supported LLM Providers**: Any OpenAI-compatible API (DeepSeek, OpenAI, Claude routers, Gemini, OpenRouter, SiliconFlow, Qwen, GLM) plus local inference via Ollama.
- **Deployment Options**: Native Desktop app for Apple Silicon macOS & Windows 11 x64 (Full local mode requires NO Docker; Lite mode connects over HTTPS), Docker / Home NAS (Synology, fnOS, Unraid), iOS TestFlight, Android closed beta, and installable PWA.
- **Native MCP Integration**: Streamable HTTP \`/mcp\` endpoint with 24 read tools, 10 opt-in write tools, 4 built-in Prompts, scoped \`pwmcp_\` Personal Access Tokens, and official Agent Skill (\`npx skills add TNT-Likely/PanWatch --skill panwatch\`).
- **Compliance**: Self-hosted research & monitoring tool; outputs are not financial advice.

## Key Pages
- [Download & Quick Self-Host](${SITE_ORIGIN}/download/): Desktop installers, Docker Compose, and Mobile pairing.
- [Stock & Portfolio MCP Server](${SITE_ORIGIN}/mcp/): Connect Claude Code, Cursor, OpenClaw, and Cherry Studio.
- [9-Agent TradingAgents Architecture](${SITE_ORIGIN}/features/tradingagents/): 4 concurrent analysts, Bull/Bear debate, 3-profile Risk Committee, and PM Decision Memo.
- [Multi-Market Portfolio & Broker Imports](${SITE_ORIGIN}/features/portfolio/): Screenshot OCR + preview-first imports from IBKR, Futu, TradingView, and Ghostfolio.
- [Smart Alerts & T+1/T+2 Paper Trading](${SITE_ORIGIN}/features/alerts-and-paper-trading/): AND/OR technical alerts to Telegram/WeCom/Feishu/DingTalk/Bark and exchange-accurate settlement.
- [PanWatch vs Ghostfolio Comparison](${SITE_ORIGIN}/features/panwatch-vs-ghostfolio/): When to choose active AI monitoring vs passive net-worth tracking.
- [Public 9-Agent Sample Reports](${SITE_ORIGIN}/reports/): Illustrative research examples (510300 ETF, 00700.HK Tencent, NVDA, 600519 Moutai, SPY).
- [Documentation Hub](${SITE_ORIGIN}/docs/): Complete setup, NAS/Ollama guides, timezones, and API reference.
- [Full LLM Reference](${SITE_ORIGIN}/llms-full.txt): Detailed commands, features, and FAQ in a single text file.
`;

  return new Response(text, {
    headers: { 'Content-Type': 'text/plain; charset=utf-8' },
  });
};
