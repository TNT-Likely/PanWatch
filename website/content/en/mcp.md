---
title: "Stock & Portfolio MCP Server — Connect PanWatch to Claude Code, Cursor & OpenClaw"
headline: "Native Stock & Portfolio MCP Server"
description: "Turn your self-hosted China A-share, Hong Kong & US stock portfolio, candlesticks, TradingAgents deep research, and price alerts into a stateful Streamable HTTP MCP backend for Claude Code and Cursor."
keywords: "stock market MCP server,portfolio MCP server,Claude Code finance MCP,Cursor stock MCP,self-hosted investment MCP,AI agent stock skill"
kicker: "MODEL CONTEXT PROTOCOL · /MCP"
---

Every PanWatch instance includes a native **Streamable HTTP `/mcp` server** paired with an official **PanWatch Agent Skill**, turning your private multi-market portfolio and monitoring engine into a stateful financial backend for **Claude Code, Cursor, OpenClaw, Cherry Studio**, and any standard MCP client.

## Connect in 30 Seconds

1. Open `/mcp-access` in your PanWatch web workspace and issue a Personal Access Token (`pwmcp_...`). Tokens default to **`mcp:read`**; opt into **`mcp:write`** only when you want agents to manage alerts or holdings.
2. Register the Streamable HTTP server and optional official skill:

```bash
# Connect Claude Code to your self-hosted PanWatch MCP endpoint
claude mcp add --transport http panwatch http://localhost:8000/mcp \
  --header "Authorization: Bearer pwmcp_YOUR_TOKEN"

# Install the official Agent Skill for market-hours freshness & preview-first guardrails
npx skills add TNT-Likely/PanWatch --skill panwatch
```

## 34 Scoped Tools & 4 Built-in Research Prompts

- **24 Read-Only Tools (`mcp:read`)**: Inspect multi-broker holdings, unrealized P&L attribution, exchange market status, OHLCV candlesticks, MACD/RSI/KDJ confluence, corporate disclosures, historical 9-Agent TradingAgents memos, and paper-trading performance.
- **10 Opt-In Write Tools (`mcp:write`)**: Create or update boolean price alerts, preview watchlist/holding imports, and trigger analysis workflows with explicit preview-first safety checks and server-side audit logging.
- **4 Built-In MCP Prompts**: Pre-market portfolio health check, single-instrument bull/bear cross-examination, concentration risk audit, and unguarded position alert scan.

Read the complete tool catalog and client JSON configs in the **[MCP & Agent Skill Documentation](/docs/mcp/)**.
