# PanWatch MCP Tool & Prompt Reference

Endpoint: `POST <your-panwatch-origin>/mcp` with `Authorization: Bearer pwmcp_<token>`.

## Read-Only Tools (`mcp:read`)

### Portfolio & Watchlist
- `get_portfolio`: Compact text summary of live and open paper holdings.
- `get_watchlist`: Saved watchlist symbols across CN/HK/US.
- `list_accounts`: Structured live brokerage accounts (`id`, `name`, `available_funds`, `enabled`, `position_count`).
- `list_positions`: Structured live and/or paper holdings with account, symbol, exact quantity, cost price, and trading style.
- `get_portfolio_diagnostics`: Concentration (HHI), max single weight, market breakdown, cash exposure, risk alerts, and optional benchmark/attribution summary.

### Market Data & Research
- `search_stocks`: Resolve company names or partial codes to canonical `(market, symbol, name, asset_type)`.
- `get_market_status`: Live exchange status (`trading`, `closed`, `break`, etc.), timezones, and trading sessions for CN/HK/US.
- `get_market_overview`: Major CN/HK/US indices plus hot sectors and hot stocks (auto-falls back to latest local scan snapshot if upstream discovery is unavailable).
- `get_stock_quote`: Latest quote snapshot (price, change %, volume).
- `get_technical_analysis`: Trend, MACD, RSI, support, and resistance summary.
- `get_kline`: Daily OHLCV bars with data `source` and per-bar `completed` flag. Default returns only the latest completed bar; use it when the user asks for a close price, trading date, or data source.
- `get_stock_fundamentals`: Valuation and fundamental metrics snapshot.
- `get_capital_flow`: CN main/super/large/medium/small order capital flow (CNY).
- `get_stock_news`: Aggregated recent stock news with source, timestamp, and bounded excerpt.
- `get_stock_announcements`: CN regulatory announcement metadata (`external_id`, `title`, `published_at`, `url`).
- `get_northbound_flow`: Market-wide northbound snapshot (100M CNY).
- `list_opportunities`: PanWatch entry candidates and active strategy signals filterable by market and minimum score.

### Saved AI Research & Monitoring
- `get_stock_suggestions`: Latest AI suggestions and recent analysis excerpt for one symbol.
- `list_analysis_reports`: Discover saved reports (`tradingagents`, `daily_report`, `premarket_outlook`, etc.) with metadata and excerpts. Filter by symbol, market, agent, or one exact `analysis_date`; `symbol="*"` lists whole-instance reports (pre-market outlook, daily review) and flags degraded ones.
- `get_analysis_report`: Read bounded full text of a saved report (credential patterns automatically redacted) by `report_id` or `symbol`. `agent_name` alone returns that agent's latest whole-instance report; add `analysis_date` or `symbol` to narrow it.
- `list_price_alerts`: Use `total` and `enabled_count` for the full filtered set. `count` is the page size returned (default limit 20, maximum 50). To look up a rule, keep the same filters and pass `next_offset` as `offset` while `has_more` is true.
- `list_alert_hits`: List price alert trigger history (today's hits by default, or per `rule_id`) with delivery counts.
- `get_monitoring_health`: Price-alert scanner heartbeat, per-rule check status, daily quota usage, and delivery counts.
- `get_notification_channels`: List configured channel IDs, names, types, enabled and default flags (no secrets).

## Write Tools (`mcp:write`, explicit opt-in required)

- `add_to_watchlist`: Add a stock or ETF to the watchlist (idempotent if already present).
- `remove_from_watchlist`: Remove a symbol with no live holdings from the watchlist and clean up its alert rules.
- `create_price_alert`: Create a price alert (supports shorthand `direction` + `target_price` or full AND/OR `condition_group`).
- `update_price_alert`: Modify conditions, thresholds, enabled flag, cooldown, daily limit, expiry, or target channels.
- `delete_price_alert`: Remove an alert rule and its hit history.
- `create_account` / `update_account`: Create or update live brokerage accounts.
- `upsert_position` / `delete_position`: Create, update, or delete one live holding (positive quantities up to 8 decimal places).
- `import_positions`: Batch preview (`dry_run: true`, default) and transactional apply (`dry_run: false`) for live holdings with English/Chinese column aliases; preserves unspecified holdings.

For `upsert_position` and `import_positions`, omit `trading_style` unless the user or source supplies one. Existing holdings keep their style and new holdings default to `swing`. Apply the original rows after confirmation so preview defaults do not become explicit updates.

## Built-in MCP Prompts (`prompts/list`, `prompts/get`)

- `portfolio_daily_review` (`market?`)
- `stock_deep_brief` (`symbol`, `market?`)
- `pre_market_checklist` (`market?`)
- `alert_setup_and_audit` (`symbol?`, `market?`)

## Intentionally Excluded from MCP

Instance-wide system settings, HTTP proxy configuration, AI provider API keys, and notification channel webhooks/secrets are never exposed over MCP and remain exclusive to the PanWatch Web Settings UI.
