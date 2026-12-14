# PanWatch Growth & Product Evolution Roadmap

[简体中文](growth-roadmap.zh-CN.md)

> **Core thesis**: PanWatch's current growth bottleneck is not a lack of top-level feature modules — engineering depth already outpaces onboarding friction, product positioning, and external discovery channels. Future work stays disciplined about **not expanding top-level menus** and focuses instead on **high-leverage AI ecosystem integrations, zero-friction onboarding, retention loops, and repeatable distribution**.

---

## 1. Guiding Principles & Anti-Goals

### Principles
1. **Cut time-to-value first**: compress the path from discovering the repo to experiencing real value from 30 minutes to 30 seconds.
2. **Win through open AI Agent ecosystems**: position PanWatch not as an isolated dashboard, but as a **stateful personal investment & monitoring backend** for Claude Code, Cursor, OpenClaw, Cherry Studio, and other MCP clients.
3. **Add only high-retention or naturally shareable capabilities**: every new feature should either eliminate a major drop-off point or create shareable artifacts.

### Explicit Anti-Goals (for now)
- No new top-level navigation modules or custom strategy DSL engines;
- No live broker auto-execution, crypto, or options derivatives;
- No heavy multi-tenant SaaS architecture;
- Keep native Android development lightweight (publish APKs directly via GitHub Releases with a Cloudflare Tunnel / Tailscale HTTPS guide rather than heavy manual Play Store allowlisting);
- Keep existing README Sponsor sections in their current position.

---

## 2. Four Strategic Directions

### Direction 1: AI Agent Backend (MCP Server + Official Skill + Ecosystem Distribution)

**Status**: Core foundation merged (#344, #345, #346); compact v2 tool completion and registry submissions next.

- **Shipped**
  - Streamable HTTP `/mcp` endpoint (`POST` / `GET 405` / `DELETE 204`), tool annotations, 4 built-in Prompts, and redacted audit logs;
  - Scoped PATs (default `mcp:read`, opt-in `mcp:write`), dedicated `/mcp-access` page, and 4 client setup snippet tabs;
  - 19 read tools + 8 scoped write tools (price alerts CRUD, accounts/positions CRUD, preview-first `import_positions`);
  - Official public Agent Skill (`skills/panwatch/`), automated skill-sync test, `server.json`, and multilingual docs.
- **Next (compact v2 completion, staying within the ~33-tool LLM sweet spot)**
  - Watchlist mutations (`add_to_watchlist`, `remove_from_watchlist`) to complete the watch + alert loop;
  - Market overview & opportunities (`get_market_overview` for indices + hot sectors, `list_opportunities` exposing PanWatch entry candidates and strategy signals);
  - Portfolio diagnostics (`get_portfolio_diagnostics` combining risk diagnostics, benchmark comparison, and attribution);
  - Price alert hit history (`list_alert_hits` for today's or per-rule triggers);
  - One-click MCP connection self-test inside `/mcp-access`.
- **Ecosystem distribution checklist (post-merge)**
  - Publish `server.json` to the official MCP Registry;
  - Submit listings to Smithery, Glama, PulseMCP, mcp.so, and `awesome-mcp-servers`;
  - Verify `npx skills add TNT-Likely/PanWatch --skill panwatch` against `main` and publish to skills.sh / OpenClaw ClawHub;
  - Record a 30–60s end-to-end demo GIF/video (screenshot import -> diagnostics -> price alert creation).

---

### Direction 2: Compress Time-to-Value from 30 Minutes to 30 Seconds

**Status**: Planned.

1. **Read-Only Live Demo (`DEMO_MODE=1`)**
   - Ship a read-only demo profile preloaded with synthetic CN/HK/US holdings, pre-generated TradingAgents multi-agent debate reports, diagnostics, and paper-trading equity curves;
   - Block mutations, secret settings, and live LLM spending; point the GitHub `Homepage` and top README CTA directly to the live demo.
2. **One-Click Deployment Matrix**
   - Publish templates for **1Panel, CasaOS, and Unraid** app stores;
   - Add **Zeabur / Railway / Sealos** one-click deploy templates.
3. **Lean First Startup & Zero-Key Exploration**
   - Make Playwright Chromium on-demand so initial container boot does not stall;
   - Allow skipping initial onboarding and exploring live quotes, candlesticks, indicators, price alerts, and sample reports before entering an AI API key.

---

### Direction 3: High-Retention Loops & Shareable Artifacts

**Status**: Planned (`import_positions` backend foundation already shipped in Direction 1).

1. **Broker Screenshot OCR + CSV Holdings Import** (`#39`, `#121`)
   - Allow uploading brokerage portfolio screenshots in the Web UI, extracting structured holdings via vision models, previewing diffs, and applying atomically (plus standard CSV import).
2. **Realized P&L & Buy/Sell Transaction Ledger for Live Holdings** (`#85`, `#86`, `#89`)
   - Add lightweight buy/sell transaction records for live positions to track realized P&L across partial trims, swing trades, and closed positions.
3. **Privacy-Safe Share Cards**
   - Add a one-click privacy/redaction toggle on existing `DiagnosticsShareCard` and `BenchmarkShareCard` components (hide absolute amounts and share counts, show return curves, allocation weights, and AI summaries with a subtle repo watermark).

---

### Direction 4: First-Run Reliability & Ongoing Community Distribution

**Status**: Ongoing.

1. **First-Run Compatibility Fixes**
   - Relax/fallback `RoleReport` structured output parsing for non-flagship and proxy models (`#282`) and improve tool-calling compatibility (`#281`);
   - Improve market-data fallback messaging (`#255`, `#257`) and upgrade compatibility (`#267`).
2. **Repository Hygiene & Community Channels**
   - Triage and close already-implemented legacy issues, enable GitHub Discussions, and ship Android APKs directly via GitHub Releases with an HTTPS reverse-proxy quickstart.
3. **Repeatable Content Engine**
   - Run a transparent weekly **AI Multi-Agent Paper-Trading Challenge vs CSI 300 / S&P 500** powered directly by `PaperTrading + Evaluations + BenchmarkShareCard`;
   - Publish engineering deep-dives based on `packages/marketdata` and `packages/pan-investment-research` (resilient free multi-market data pipelines, preventing hallucinated prices and stale-data analysis) across Show HN, r/selfhosted, r/LocalLLaMA, V2EX, and developer newsletters.

---

## 3. Recommended Execution Order

| Phase | Focus | Expected Impact |
| --- | --- | --- |
| **Phase A (Current)** | Direction 1 v2 completion (6 high-value MCP tools + connection self-test) + registry submissions | Open organic AI-agent discovery channels |
| **Phase B** | Direction 4 reliability fixes + issue triage + GitHub Discussions | Improve first-run success rate |
| **Phase C** | Direction 2 (`DEMO_MODE=1` live demo + lean boot + NAS/cloud one-click templates) | Lift visitor-to-star conversion |
| **Phase D** | Direction 3 (Web screenshot/CSV import + trade ledger + privacy-safe share cards + weekly public paper-trading recap) | Strengthen retention and organic sharing |
