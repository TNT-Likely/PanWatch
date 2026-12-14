"""Built-in MCP Prompts exposing PanWatch's core investment workflows."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class McpPrompt:
    name: str
    description: str
    arguments: tuple[dict, ...]

    def to_list_item(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "arguments": list(self.arguments),
        }


_PROMPTS: dict[str, McpPrompt] = {
    "portfolio_daily_review": McpPrompt(
        name="portfolio_daily_review",
        description="Review live and paper holdings with market status, live quotes, saved reports, and risk flags.",
        arguments=(
            {
                "name": "market",
                "description": "Optional market filter: CN, HK, US, or ALL (default ALL).",
                "required": False,
            },
        ),
    ),
    "stock_deep_brief": McpPrompt(
        name="stock_deep_brief",
        description="Build an evidence-grounded stock briefing combining quote, technicals, fundamentals, capital flow, news/announcements, and saved TradingAgents reports.",
        arguments=(
            {
                "name": "symbol",
                "description": "Stock symbol or name (e.g. 600519, 00700, AAPL, or company name).",
                "required": True,
            },
            {
                "name": "market",
                "description": "Optional market code: CN, HK, or US.",
                "required": False,
            },
        ),
    ),
    "pre_market_checklist": McpPrompt(
        name="pre_market_checklist",
        description="Run a pre-market checklist across exchange status, watchlist, active alerts, and latest saved outlook reports.",
        arguments=(
            {
                "name": "market",
                "description": "Optional market focus: CN, HK, US, or ALL (default ALL).",
                "required": False,
            },
        ),
    ),
    "alert_setup_and_audit": McpPrompt(
        name="alert_setup_and_audit",
        description="Audit PanWatch price alert rules, delivery health, and notification channels, or safely draft a new alert.",
        arguments=(
            {
                "name": "symbol",
                "description": "Optional stock symbol to focus alert review or creation.",
                "required": False,
            },
            {
                "name": "market",
                "description": "Optional market code: CN, HK, or US.",
                "required": False,
            },
        ),
    ),
}


def list_mcp_prompts() -> list[dict]:
    return [prompt.to_list_item() for prompt in _PROMPTS.values()]


def get_mcp_prompt(name: str, arguments: dict | None = None) -> dict:
    prompt = _PROMPTS.get(name)
    if prompt is None:
        raise KeyError(name)
    args = arguments or {}

    if name == "portfolio_daily_review":
        market = str(args.get("market") or "ALL").strip().upper()
        scope_note = f"Focus on market={market}." if market and market != "ALL" else "Cover all held markets (CN/HK/US)."
        text = (
            "Perform a PanWatch daily portfolio review.\n"
            f"{scope_note}\n\n"
            "Required tool steps:\n"
            "1. Call `get_market_status` first to confirm which exchanges are currently trading or closed.\n"
            "2. Call `list_positions` (scope='all') and `list_accounts` to inspect exact accounts, quantities, and cost prices.\n"
            "3. For key live holdings, call `get_stock_quote` and `get_technical_analysis`, plus `list_analysis_reports` for recent PanWatch/TradingAgents conclusions.\n"
            "4. Call `list_price_alerts` to note active risk guardrails.\n\n"
            "Output rules:\n"
            "- Clearly disclose market status and quote freshness; never describe closed-market snapshots as live intraday moves.\n"
            "- Summarize: (a) portfolio snapshot & concentration, (b) top movers / technical anomalies, (c) latest saved AI viewpoints with dates, (d) concrete watch/risk items."
        )
    elif name == "stock_deep_brief":
        symbol = str(args.get("symbol") or "").strip()
        if not symbol:
            raise ValueError("stock_deep_brief requires argument 'symbol'")
        market = str(args.get("market") or "").strip().upper()
        market_hint = f" (market={market})" if market else ""
        text = (
            f"Build an evidence-grounded PanWatch deep brief for `{symbol}`{market_hint}.\n\n"
            "Required tool steps:\n"
            "1. If the input might be a company name or ambiguous ticker, call `search_stocks` first to resolve exact `(market, symbol)`.\n"
            "2. Call `get_market_status` to check whether the target exchange is trading or closed.\n"
            "3. Gather facts with `get_stock_quote`, `get_technical_analysis`, `get_stock_fundamentals`, and `get_stock_news`.\n"
            "4. If market is CN, also call `get_capital_flow` and `get_stock_announcements` (and `get_northbound_flow` if macro context helps).\n"
            "5. Call `list_analysis_reports` for this symbol; if a saved TradingAgents or daily report exists, call `get_analysis_report` to review it and state its exact analysis date.\n"
            "6. Call `list_positions` filtered by this symbol to reflect the user's current position and cost basis if held.\n\n"
            "Output rules:\n"
            "- Separate verified facts (with dates/sources) from synthesis.\n"
            "- Explicitly call out any unavailable data source instead of guessing.\n"
            "- End with key price levels (support/resistance), catalysts/risks, and suggested alert conditions (do not create alerts unless asked)."
        )
    elif name == "pre_market_checklist":
        market = str(args.get("market") or "ALL").strip().upper()
        scope_note = f"Focus on market={market}." if market and market != "ALL" else "Check CN, HK, and US sessions."
        text = (
            "Run a PanWatch pre-market checklist.\n"
            f"{scope_note}\n\n"
            "Required tool steps:\n"
            "1. Call `get_market_status` to check today's session windows and holiday status.\n"
            "2. Call `get_watchlist` and `list_positions` (scope='live') to identify tracked instruments.\n"
            "3. Call `list_analysis_reports` (agent_name='premarket_outlook' or all recent) to surface existing pre-market outlooks.\n"
            "4. Call `list_price_alerts` (enabled=true) and `get_monitoring_health` to confirm alerts are active and healthy.\n\n"
            "Output a concise action list: open/closed exchanges, key holdings/watchlist to watch at open, active alerts, and any monitoring warnings."
        )
    else:  # alert_setup_and_audit
        symbol = str(args.get("symbol") or "").strip()
        market = str(args.get("market") or "").strip().upper()
        focus = f"Focus on {market + ':' if market else ''}{symbol}." if symbol else "Audit all configured alerts."
        text = (
            "Audit PanWatch price alerts and monitoring health.\n"
            f"{focus}\n\n"
            "Required tool steps:\n"
            "1. Call `get_monitoring_health` to inspect scanner heartbeat, failed checks, exhausted daily quotas, and delivery states.\n"
            "2. Call `get_notification_channels` to see enabled channels (IDs and defaults).\n"
            "3. Call `list_price_alerts` to review active/disabled rules.\n"
            "4. If the user asks to create, edit, or delete an alert, confirm the exact symbol, market, conditions, cooldown, expiry, and channel IDs before calling write tools."
        )

    return {
        "description": prompt.description,
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": text},
            }
        ],
    }
