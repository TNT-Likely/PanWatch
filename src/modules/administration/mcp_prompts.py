"""Built-in MCP Prompts exposing PanWatch's core investment workflows."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class McpPrompt:
    name: str
    description: str
    arguments: tuple[dict, ...]

    def to_list_item(self) -> dict:
        return {"name": self.name, "description": self.description, "arguments": list(self.arguments)}


_MARKET_ARG = {"name": "market", "description": "Optional market filter: CN, HK, US, or ALL.", "required": False}
_SYMBOL_OPT = {"name": "symbol", "description": "Optional stock symbol (e.g. 600519, 00700, AAPL).", "required": False}

_PROMPTS: dict[str, McpPrompt] = {
    "portfolio_daily_review": McpPrompt(
        "portfolio_daily_review",
        "Review live and paper holdings with market status, quotes, saved reports, and risk flags.",
        (_MARKET_ARG,),
    ),
    "stock_deep_brief": McpPrompt(
        "stock_deep_brief",
        "Build an evidence-grounded stock briefing combining quote, technicals, fundamentals, capital flow, filings, and saved TradingAgents reports.",
        ({"name": "symbol", "description": "Stock symbol or company name.", "required": True}, _MARKET_ARG),
    ),
    "pre_market_checklist": McpPrompt(
        "pre_market_checklist",
        "Run a pre-market checklist across exchange status, watchlist, active alerts, and saved outlooks.",
        (_MARKET_ARG,),
    ),
    "alert_setup_and_audit": McpPrompt(
        "alert_setup_and_audit",
        "Audit PanWatch price alert rules, delivery health, and notification channels, or draft a new alert.",
        (_SYMBOL_OPT, _MARKET_ARG),
    ),
}


def list_mcp_prompts() -> list[dict]:
    return [prompt.to_list_item() for prompt in _PROMPTS.values()]


def get_mcp_prompt(name: str, arguments: dict | None = None) -> dict:
    prompt = _PROMPTS.get(name)
    if prompt is None:
        raise KeyError(name)
    args = arguments or {}
    market = str(args.get("market") or "").strip().upper()
    symbol = str(args.get("symbol") or "").strip()

    if name == "portfolio_daily_review":
        scope = f"Focus on market={market}." if market and market != "ALL" else "Cover all held markets (CN/HK/US)."
        text = (
            f"Perform a PanWatch daily portfolio review. {scope}\n"
            "1. Call `get_market_status` first to confirm trading vs. closed exchanges.\n"
            "2. Call `list_accounts` and `list_positions` (scope='all') for exact holdings and costs.\n"
            "3. Fetch `get_stock_quote`, `get_technical_analysis`, `list_analysis_reports`, and `list_price_alerts`.\n"
            "4. Disclose market status/freshness clearly; summarize holdings, signals, dated AI views, and risk items."
        )
    elif name == "stock_deep_brief":
        if not symbol:
            raise ValueError("stock_deep_brief requires argument 'symbol'")
        hint = f" (market={market})" if market else ""
        text = (
            f"Build an evidence-grounded PanWatch deep brief for `{symbol}`{hint}.\n"
            "1. Call `search_stocks` if ambiguous, then `get_market_status`.\n"
            "2. Gather `get_stock_quote`, `get_technical_analysis`, `get_stock_fundamentals`, and `get_stock_news`.\n"
            "3. For CN stocks, also call `get_capital_flow` and `get_stock_announcements`.\n"
            "4. Check `list_analysis_reports` / `get_analysis_report` and `list_positions`; cite exact report dates.\n"
            "5. Separate verified facts from synthesis; disclose missing sources; list key price levels and risks."
        )
    elif name == "pre_market_checklist":
        scope = f"Focus on market={market}." if market and market != "ALL" else "Check CN, HK, and US sessions."
        text = (
            f"Run a PanWatch pre-market checklist. {scope}\n"
            "1. Call `get_market_status` for today's trading sessions and holidays.\n"
            "2. Call `get_watchlist`, `list_positions` (scope='live'), `list_analysis_reports` (agent_name='premarket_outlook'), "
            "`list_price_alerts` (enabled=true), and `get_monitoring_health`.\n"
            "3. Output open/closed markets, key watch items, active alerts, and any monitoring warnings."
        )
    else:
        focus = f"Focus on {market + ':' if market else ''}{symbol}." if symbol else "Audit all configured alerts."
        text = (
            f"Audit PanWatch price alerts and monitoring health. {focus}\n"
            "1. Call `get_monitoring_health`, `get_notification_channels`, and `list_price_alerts`.\n"
            "2. Read `total` and `enabled_count` for the full filtered set. While `has_more` is true, pass `next_offset` "
            "as `offset` with the same filters. Check all pages before declaring a rule missing.\n"
            "3. Confirm symbol, market, conditions, cooldown, expiry, and channel IDs before changing alerts. "
            "Verify the exact rule ID before editing or deleting a rule."
        )
    return {"description": prompt.description, "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
