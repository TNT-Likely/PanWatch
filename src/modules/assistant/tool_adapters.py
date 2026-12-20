"""Shared business tool adapters used by the assistant and MCP adapter.

The MCP transport and assistant integrations expose the same business
capabilities. Their schema and dispatch live here instead of in an HTTP router,
so another host can reuse the adapters without depending on the assistant
transport.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy.orm import Session

from src.modules.portfolio import build_portfolio_service
from src.platform.markets.scope import MarketScopeError, active_scope, require_enabled
from src.platform.persistence.models import AnalysisHistory, Stock, StockSuggestion


logger = logging.getLogger(__name__)

ASSISTANT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_portfolio",
            "description": "获取用户的实盘持仓和模拟盘持仓。用于回答持仓相关问题（持仓健康吗、该调仓吗、盈亏情况等）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_stock_quote",
            "description": "获取某只股票的实时行情（价格、涨跌幅、成交量等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码，如 600519"},
                    "market": {"type": "string", "description": "市场代码：CN/HK/US", "default": "CN"},
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_technical_analysis",
            "description": "获取股票的技术面分析（趋势、MACD、RSI、支撑位、压力位等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码"},
                    "market": {"type": "string", "description": "市场代码：CN/HK/US", "default": "CN"},
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_stock_suggestions",
            "description": "获取某只股票最近的 AI 建议和分析报告。",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码"},
                    "market": {"type": "string", "description": "市场代码：CN/HK/US", "default": "CN"},
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_watchlist",
            "description": "获取用户的自选股（关注列表）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def build_watchlist_context(db: Session) -> str:
    """Return the user's watchlist in a text form suitable for a tool result."""
    stocks = db.query(Stock).order_by(Stock.sort_order.asc()).all()
    if not stocks:
        return "用户暂无自选股。"
    lines = [f"- {stock.name}({stock.market}:{stock.symbol})" for stock in stocks]
    return "自选股列表：\n" + "\n".join(lines)


def build_stock_context(db: Session, symbol: str, market: str) -> str:
    """Return the latest persisted suggestions and analysis for one stock."""
    parts: list[str] = []
    suggestions = (
        db.query(StockSuggestion)
        .filter(
            StockSuggestion.stock_symbol == symbol,
            StockSuggestion.stock_market == market,
        )
        .order_by(StockSuggestion.created_at.desc())
        .limit(3)
        .all()
    )
    if suggestions:
        lines = [
            f"- [{item.agent_label or item.agent_name}] {item.action_label}: {item.signal or item.reason or ''}"
            for item in suggestions
        ]
        parts.append("最近 AI 建议：\n" + "\n".join(lines))

    histories = (
        db.query(AnalysisHistory)
        .filter(AnalysisHistory.stock_symbol == symbol, AnalysisHistory.stock_market == market)
        .order_by(AnalysisHistory.created_at.desc())
        .limit(1)
        .all()
    )
    if histories:
        history = histories[0]
        parts.append(
            f"最近分析（{history.agent_name}, {history.analysis_date}）：\n{(history.content or '')[:500]}"
        )
    return "\n\n".join(parts)


def build_portfolio_context(db: Session) -> str:
    """Return the portfolio module's public assistant summary."""
    return build_portfolio_service(db).build_assistant_summary()


async def fetch_realtime_context(symbol: str, market: str, *, quotes=None) -> str:
    """Return a compact quote summary; failures degrade to an empty context."""
    try:
        from src.platform.marketdata.marketdata_client import md_quote_rows
        from src.platform.marketdata.models import MarketCode

        code = MarketCode(market) if market in ("CN", "HK", "US") else MarketCode.CN
        rows = quotes if quotes is not None else await asyncio.to_thread(md_quote_rows, [symbol], code.value)
        if not rows:
            return ""
        quote = rows[0]
        return (
            f"实时行情：{quote.get('name', symbol)}（{market}:{symbol}）价格 "
            f"{quote.get('current_price', '--')}，涨跌幅 {quote.get('change_pct', '--')}%，"
            f"成交量 {quote.get('volume', '--')}"
        )
    except Exception as exc:  # noqa: BLE001 - a missing quote must not fail chat
        logger.debug("获取实时行情失败: %s", exc)
        return ""


async def fetch_technical_context(symbol: str, market: str) -> str:
    """Return a compact technical summary; failures degrade to an empty context."""
    try:
        from src.platform.marketdata.collectors.kline_collector import KlineCollector
        from src.platform.marketdata.models import MarketCode

        code = MarketCode(market)
        data = await asyncio.to_thread(KlineCollector(code).get_kline_summary, symbol)
        if not data or data.get("error"):
            return ""

        def fmt(value) -> str:
            if value is None or value == "":
                return "--"
            return f"{value:.2f}" if isinstance(value, float) else str(value)

        rsi = fmt(data.get("rsi6"))
        if data.get("rsi_status"):
            rsi += f"（{data['rsi_status']}）"
        lines = [
            f"技术面（日K，截至 {fmt(data.get('asof'))}，收盘 {fmt(data.get('last_close'))}）：",
            f"趋势 {fmt(data.get('trend'))}，MACD {fmt(data.get('macd_status'))}，RSI6 {rsi}，"
            f"KDJ {fmt(data.get('kdj_status'))}，布林 {fmt(data.get('boll_status'))}",
            f"均线 MA5 {fmt(data.get('ma5'))} / MA10 {fmt(data.get('ma10'))} / "
            f"MA20 {fmt(data.get('ma20'))} / MA60 {fmt(data.get('ma60'))}",
            f"支撑位 {fmt(data.get('support'))}，压力位 {fmt(data.get('resistance'))}，"
            f"ATR {fmt(data.get('atr'))}（{fmt(data.get('atr_pct'))}%）",
            f"5日涨跌 {fmt(data.get('change_5d'))}%，20日涨跌 {fmt(data.get('change_20d'))}%，"
            f"量比 {fmt(data.get('volume_ratio'))}，K线形态 {fmt(data.get('kline_pattern'))}",
        ]
        return "\n".join(lines)
    except Exception as exc:  # noqa: BLE001 - a missing indicator must not fail chat
        logger.warning("获取技术面失败 %s:%s: %s", market, symbol, exc)
        return ""


async def execute_tool(db: Session, name: str, arguments: dict) -> str:
    """Dispatch one declared read-only assistant tool."""
    try:
        if name == "get_portfolio":
            return build_portfolio_context(db) or "用户暂无持仓。"
        if name == "get_stock_quote":
            symbol, market = arguments.get("symbol", ""), arguments.get("market", "CN")
            return await fetch_realtime_context(symbol, market) or f"未能获取 {market}:{symbol} 的行情数据。"
        if name == "get_technical_analysis":
            symbol, market = arguments.get("symbol", ""), arguments.get("market", "CN")
            if not isinstance(market, str):
                return "工具执行出错: 市场代码必须是字符串。"
            market = require_enabled(active_scope(db), market)
            return await fetch_technical_context(symbol, market) or f"未能获取 {market}:{symbol} 的技术面数据。"
        if name == "get_stock_suggestions":
            symbol, market = arguments.get("symbol", ""), arguments.get("market", "CN")
            return build_stock_context(db, symbol, market) or f"暂无 {market}:{symbol} 的 AI 建议。"
        if name == "get_watchlist":
            return build_watchlist_context(db)
        return f"未知工具: {name}"
    except MarketScopeError as exc:
        return f"工具执行出错: {exc.message}"
    except Exception as exc:  # noqa: BLE001 - preserve the user-facing error contract
        logger.error("工具执行失败 %s: %s", name, exc)
        return f"工具执行出错: {exc}"
