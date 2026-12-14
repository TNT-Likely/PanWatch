# PanWatch Agent Workflows

## 1. Daily Portfolio Review (`portfolio_daily_review`)

1. Call `get_market_status` to establish which markets (`CN`, `HK`, `US`) are currently open vs. closed.
2. Call `list_accounts` and `list_positions(scope="all")`.
3. For each major live holding, gather `get_stock_quote` and `get_technical_analysis`.
4. Call `list_analysis_reports(since_days=14)` to surface recent TradingAgents or daily reports for held tickers.
5. Call `list_price_alerts(enabled=true)` to check existing stop-loss / target alerts.
6. Present the review in four concise blocks:
   - **Market Clock**: Open/closed state per market + snapshot disclaimer if closed.
   - **Holdings & Concentration**: Account breakdown, largest positions, cost basis vs. latest quote.
   - **Signals & Saved Research**: Notable technical levels (MACD/RSI/support/resistance) and dated AI conclusions.
   - **Watchlist / Action Items**: Missing risk alerts or positions requiring user attention.

## 2. Single-Stock Deep Brief (`stock_deep_brief`)

1. Disambiguate ticker via `search_stocks` if user provided a company name or non-canonical symbol.
2. Call `get_market_status`.
3. Fetch `get_stock_quote`, `get_technical_analysis`, `get_stock_fundamentals`, and `get_stock_news`.
4. For `CN` instruments, additionally call `get_capital_flow` and `get_stock_announcements`.
5. Check `list_analysis_reports(symbol=...)`; if a TradingAgents or recent daily report exists, call `get_analysis_report` and cite its exact `analysis_date`.
6. Check `list_positions(symbol=...)` to contextualize cost basis and trading style if the user holds it.
7. Separate **Verified Facts (with dates/sources)** from **Synthesis**, then list key support/resistance levels and potential alert ideas (do not create alerts without consent).

## 3. Safe Batch Holdings Import (`import_positions`)

1. When the user pastes CSV rows, Markdown tables, or broker screenshot transcriptions:
   - Normalize fields (`symbol`, `market`, `name`, `quantity`, `cost_price`, `account`, `trading_style`).
   - Call `list_accounts` to map onto existing account names whenever possible.
2. Always call `import_positions` with `dry_run: true` first.
3. Show the user a clear table summarizing:
   - Positions to create vs. update (including previous quantity/cost vs. new quantity/cost)
   - New accounts or stocks that will be created
   - Any row validation errors
   - Explicit confirmation that unlisted existing holdings will remain untouched
4. Only after user approval, call `import_positions` with `dry_run: false`.

## 4. Alert Setup & Monitoring Audit (`alert_setup_and_audit`)

1. Call `get_monitoring_health` to check scan heartbeat, consecutive failures, exhausted daily quotas, and delivery states.
2. Call `get_notification_channels` to discover enabled channel IDs and which channel is default (no secrets are exposed).
3. Call `list_price_alerts` to avoid duplicating existing rules.
4. Before calling `create_price_alert` or `update_price_alert`, confirm:
   - Instrument `(market, symbol)`
   - Trigger condition (`direction` + `target_price` or `condition_group`)
   - Cooldown, daily cap, `repeat_mode` (`once` vs. `repeat`), `market_hours_mode`, optional `expire_at` (ISO 8601 with timezone offset), and `notify_channel_ids`.
