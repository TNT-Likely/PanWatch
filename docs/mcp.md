# PanWatch MCP Server & Agent Skill Guide

[English](mcp.md) | [简体中文](mcp.zh-CN.md)

PanWatch exposes a built-in **Model Context Protocol (MCP)** Streamable HTTP server at `POST /mcp`, turning your self-hosted PanWatch instance into a stateful personal investment backend for **Claude Code, Cursor, OpenClaw, Cherry Studio, Windsurf, Codex CLI**, and any Streamable HTTP MCP client.

## 1. Create an Access Token (PAT)

1. Sign in to your PanWatch Web UI and open the **MCP** page (`/mcp-access`).
2. Enter a descriptive name (e.g. `Claude Code`), choose an expiration window, and decide permissions:
   - **Read-only (`mcp:read`, default)**: Inspect holdings, accounts, watchlists, quotes, technicals, fundamentals, capital flow, news, CN announcements, saved TradingAgents reports, price alerts, monitoring health, and channel metadata.
   - **Read + Write (`mcp:read` + `mcp:write`, explicit opt-in)**: Additionally create/update/delete price alerts, manage live accounts and holdings, and run preview-first batch holding imports.
3. Click **Create token**. Copy the `pwmcp_...` token or any of the prefilled client snippets shown immediately below it.

> **Security boundaries:**
> - Login JWTs are rejected by `/mcp`, and PATs are rejected by regular Web `/api/*` endpoints.
> - Read-only PATs never see write tools in `tools/list` and are rejected if they attempt write calls.
> - Instance-wide system settings, HTTP proxy settings, AI provider API keys, and notification channel secrets/webhooks are **never exposed over MCP**.
> - Every MCP call writes a sanitized audit entry viewable on the **MCP** page (`/mcp-access`).

## 2. Connect Your Client

Replace `http://localhost:8000` with your HTTPS PanWatch URL if connecting remotely.

### Claude Code

```bash
claude mcp add --transport http panwatch http://localhost:8000/mcp \
  --header "Authorization: Bearer pwmcp_YOUR_TOKEN"
```

### Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "panwatch": {
      "url": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer pwmcp_YOUR_TOKEN"
      }
    }
  }
}
```

### Cherry Studio / Windsurf / Generic Streamable HTTP

- **Transport**: Streamable HTTP
- **URL**: `http://localhost:8000/mcp` (or `https://your-domain/mcp`)
- **Headers**: `Authorization: Bearer pwmcp_YOUR_TOKEN`

### Install the Official PanWatch Agent Skill (Optional, Recommended)

Pair the MCP server with the official PanWatch skill ([`skills/panwatch/SKILL.md`](../skills/panwatch/SKILL.md)) so your agent automatically disambiguates company names, checks exchange trading hours before discussing live prices, discloses report dates, and previews batch imports before writing:

```bash
npx skills add TNT-Likely/PanWatch --skill panwatch
```

## 3. Built-in MCP Prompts

Clients supporting MCP Prompts (`prompts/list`, `prompts/get`) immediately get four structured workflows:

| Prompt | Arguments | What it runs |
| --- | --- | --- |
| `portfolio_daily_review` | `market?` (`CN`/`HK`/`US`/`ALL`) | Exchange clock check + accounts/positions + live quotes/technicals + saved AI reports + active alerts |
| `stock_deep_brief` | `symbol`, `market?` | Ticker resolution + market status + quote/technicals/fundamentals/news (+ CN flow & filings) + saved TradingAgents report |
| `pre_market_checklist` | `market?` | Trading calendar + watchlist/holdings + latest pre-market outlook + alert monitoring health |
| `alert_setup_and_audit` | `symbol?`, `market?` | Monitoring health + notification channels + existing rules audit or safe alert drafting |

## 4. Available Tools

### Read-Only Tools (`mcp:read`)

| Category | Tool | Purpose & Coverage |
| --- | --- | --- |
| **Portfolio & Watchlist** | `get_portfolio` | Compact text summary of live and open paper holdings. |
| | `get_watchlist` | Saved watchlist instruments across CN, HK, and US. |
| | `list_accounts` | Structured live brokerage accounts (`id`, `name`, `available_funds`, `enabled`, `position_count`). |
| | `list_positions` | Structured live and/or open paper holdings filterable by `scope`, `account_id`, `market`, `symbol`. |
| | `get_portfolio_diagnostics` | Concentration (HHI), max single weight, market split, cash exposure, risk alerts, and optional benchmark/attribution summary. |
| **Market Data** | `search_stocks` | Resolve company names or partial codes to canonical `(market, symbol, name, asset_type)`. |
| | `get_market_status` | Live CN/HK/US exchange status (`trading`/`closed`/`break`), timezone, and trading sessions. |
| | `get_market_overview` | Major CN/HK/US indices plus hot sectors and hot stocks (auto-falls back to local scan snapshots). |
| | `get_stock_quote` | Latest quote snapshot (price, change %, volume). |
| | `get_technical_analysis` | Trend, MACD, RSI, support, and resistance summary. |
| | `get_kline` | Daily OHLCV bars with data `source` and a `completed` flag per bar (`limit` 1–250, default 1 = latest completed bar; `include_unfinished` adds today's live bar). |
| | `get_stock_fundamentals` | Valuation and fundamental metrics snapshot. |
| | `get_capital_flow` | CN individual stock capital flow in CNY (main/super/large/medium/small orders). |
| | `get_stock_news` | Aggregated stock news (`limit` 1–20, `since_hours` 1–720). |
| | `get_stock_announcements` | CN regulatory announcement metadata (`since_days` 1–365, `limit` 1–20). |
| | `get_northbound_flow` | Market-wide northbound snapshot in 100M CNY. |
| | `list_opportunities` | PanWatch entry candidates and active strategy signals filterable by market and minimum score. |
| **Research & Monitoring** | `get_stock_suggestions` | Recent AI suggestions and analysis excerpt for one stock. |
| | `list_analysis_reports` | Discover saved reports (`tradingagents`, `daily_report`, `premarket_outlook`) with excerpts. Filter by symbol, market, agent, or one `analysis_date`; `symbol: "*"` lists whole-instance reports only. |
| | `get_analysis_report` | Read bounded full text of a saved report (`report_id` or `symbol`), with automatic secret redaction. `agent_name` alone returns that agent's latest whole-instance report; add `analysis_date` or `symbol` to narrow it. |
| | `list_price_alerts` | Filter by symbol, market or enabled status. `total` and `enabled_count` cover all matching rules. `count` covers this page (default 20, maximum 50). While `has_more` is true, use `next_offset` as `offset` with the same filters. |
| | `list_alert_hits` | Query price alert trigger history (today's hits or per `rule_id`) with delivery counts. |
| | `get_monitoring_health` | Alert scanner heartbeat, per-rule status, daily quota usage, and delivery counts. |
| | `get_notification_channels` | Enabled/default notification channel IDs and types (no credentials or webhooks). |

### Business Write Tools (`mcp:write`, opt-in)

| Tool | Purpose & Safeguards |
| --- | --- |
| `add_to_watchlist` / `remove_from_watchlist` | Add stocks/ETFs to the watchlist (idempotent) or remove symbols without live holdings (cleans up associated alerts). |
| `create_price_alert` | Create a price alert using shorthand (`direction` + `target_price`) or full AND/OR `condition_group`. |
| `update_price_alert` | Update thresholds, conditions, enabled state, cooldown, daily limit, expiry, or channel IDs. |
| `delete_price_alert` | Delete an alert rule and its hit history. |
| `create_account` / `update_account` | Create or update live brokerage accounts. |
| `upsert_position` / `delete_position` | Create, update, or remove a single live holding (positive quantities up to 8 decimals; HK codes zero-padded). |
| `import_positions` | Batch import live holdings supporting English and Chinese keys. Defaults to `dry_run: true` preview; transactional apply on `dry_run: false`; unspecified existing holdings are preserved. |

For `upsert_position` and `import_positions`, omit `trading_style` to keep an existing holding's style. New holdings default to `swing`. To change a style, send `short`, `swing`, or `long`. The import preview shows both `previous_trading_style` and the resulting `trading_style`.

## 5. Symbol Conventions & Protocol Notes

- Use canonical symbols like `600519` (`CN`), `00700` (`HK`), and `AAPL` (`US`). Prefixed/suffixed inputs such as `SH600519`, `600519.SH`, and `700.HK` are normalized automatically.
- `/.well-known/oauth-protected-resource` advertises static Bearer PAT support (`authorization_servers: []`, `bearer_methods_supported: ["header"]`) for RFC 9728 discovery.
- `GET /mcp` returns `405 Method Not Allowed` (`Allow: POST, DELETE`), and `DELETE /mcp` validates the PAT and returns `204 No Content`.
- Registry metadata for MCP directories is shipped in [`server.json`](../server.json).
