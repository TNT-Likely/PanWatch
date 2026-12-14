"""Read-only domain MCP tools backed by PanWatch's public services and ORM models."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from src.modules.administration.mcp_market_tools import (
    _MARKET_PROP,
    _SYMBOL_PROP,
    McpToolError,
    _bounded_int,
    _resolve_market,
    normalize_instrument,
)
from src.modules.market import price_alert_service
from src.modules.market.monitoring_health import monitoring_health
from src.modules.portfolio.quantity import normalize_quantity
from src.platform.marketdata.models import MARKETS
from src.platform.persistence.models import (
    Account,
    AnalysisHistory,
    NotifyChannel,
    PaperTradingPosition,
    Position,
    Stock,
)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)).isoformat()


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or value in (None, ""):
        raise McpToolError(f"{field} 必须是正整数")
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise McpToolError(f"{field} 必须是正整数") from exc
    if n <= 0:
        raise McpToolError(f"{field} 必须是正整数")
    return n


def fetch_stock_catalog(query: str, market: str, limit: int):
    """Search the product stock list. Tests may patch this function."""
    from src.platform.marketdata.stock_list import search_stocks as _search_stocks

    return _search_stocks(query, market, limit)


def fetch_fundamentals(symbol: str, market: str):
    """Fetch fundamentals via shared marketdata client. Tests may patch this function."""
    from src.platform.marketdata.marketdata_client import get_market_data

    return get_market_data().fundamentals([symbol], market=market)


def _report_market(row: AnalysisHistory) -> str | None:
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    market = raw.get("market") or raw.get("stock_market")
    return str(market).upper() if market else None


async def search_stocks(_db: Session, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        raise McpToolError("query 不能为空")
    market = _resolve_market(args.get("market")) or ""
    limit = _bounded_int(args.get("limit"), "limit", 10, 1, 20)
    try:
        rows = await asyncio.to_thread(fetch_stock_catalog, query, market, limit)
    except Exception as exc:
        raise McpToolError("股票搜索服务暂时不可用") from exc
    items = [
        {"symbol": str(r.get("symbol") or ""), "name": str(r.get("name") or ""),
         "market": str(r.get("market") or ""), "asset_type": str(r.get("asset_type") or "stock")}
        for r in list(rows or [])[:limit]
    ]
    return {"_summary": f"找到 {len(items)} 个匹配标的（query={query}）。", "query": query, "market": market or "ALL", "count": len(items), "items": items}


async def get_market_status(_db: Session, _args: dict) -> dict:
    from src.platform.scheduling import trading_calendar

    observed_at = datetime.now(UTC).isoformat()
    markets = []
    for code, definition in MARKETS.items():
        try:
            status = trading_calendar.market_status(code)
            is_trading = status == "trading"
        except Exception:
            status, is_trading = "unknown", None
        sessions = [f"{s.start.strftime('%H:%M')}-{s.end.strftime('%H:%M')}" for s in trading_calendar.trading_sessions(code)]
        markets.append({"market": code.value, "name": definition.name, "timezone": definition.timezone, "status": status, "is_trading": is_trading, "sessions": sessions})
    summary = "；".join(f"{m['market']}({m['name']}): {m['status']}" for m in markets)
    return {"_summary": f"三地市场状态（observed_at={observed_at}）：{summary}", "observed_at": observed_at, "markets": markets}


async def get_stock_fundamentals(_db: Session, args: dict) -> dict:
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    try:
        rows = await asyncio.to_thread(fetch_fundamentals, symbol, market)
    except Exception as exc:
        raise McpToolError("基本面数据暂时不可用") from exc
    if not rows:
        raise McpToolError(f"未找到 {market}:{symbol} 的基本面数据")
    first = rows[0]
    if is_dataclass(first):
        payload = asdict(first)
    elif isinstance(first, dict):
        payload = dict(first)
    elif hasattr(first, "model_dump"):
        payload = first.model_dump()
    elif hasattr(first, "__dict__"):
        payload = {k: v for k, v in vars(first).items() if not k.startswith("_")}
    else:
        payload = {"value": str(first)}
    return {"_summary": f"已获取 {market}:{symbol} 的基本面摘要。", "symbol": symbol, "market": market, "fundamentals": payload}


async def get_monitoring_health(db: Session, args: dict) -> dict:
    limit = _bounded_int(args.get("limit"), "limit", 50, 1, 200)
    data = monitoring_health(db, limit=limit)
    scan_status = (data.get("scan") or {}).get("status", "unknown")
    return {"_summary": f"监控健康：共 {data.get('total_rules', 0)} 条提醒规则，扫描状态={scan_status}，投递统计={data.get('delivery_counts', {})}。", **data}


async def get_notification_channels(db: Session, _args: dict) -> dict:
    rows = db.query(NotifyChannel).order_by(NotifyChannel.id.asc()).all()
    items = [{"id": r.id, "name": r.name, "type": r.type, "enabled": bool(r.enabled), "is_default": bool(r.is_default)} for r in rows]
    enabled_n = sum(1 for i in items if i["enabled"])
    return {"_summary": f"已配置 {len(items)} 个通知渠道（其中 {enabled_n} 个已启用；不含密钥配置）。", "count": len(items), "items": items}


async def list_analysis_reports(db: Session, args: dict) -> dict:
    symbol, market = None, None
    if args.get("symbol") is not None and str(args.get("symbol")).strip():
        symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    elif args.get("market") is not None and str(args.get("market")).strip():
        market = _resolve_market(args.get("market"))
    agent_name = str(args.get("agent_name") or "").strip() or None
    since_days = _bounded_int(args.get("since_days"), "since_days", 30, 1, 365)
    limit = _bounded_int(args.get("limit"), "limit", 10, 1, 30)
    cutoff = (datetime.now(UTC).date() - timedelta(days=since_days)).isoformat()

    q = db.query(AnalysisHistory).filter(AnalysisHistory.analysis_date >= cutoff)
    if symbol:
        q = q.filter(AnalysisHistory.stock_symbol == symbol)
    if agent_name:
        q = q.filter(AnalysisHistory.agent_name == agent_name)
    rows = q.order_by(AnalysisHistory.analysis_date.desc(), AnalysisHistory.updated_at.desc(), AnalysisHistory.id.desc()).limit(limit * 3).all()
    items = []
    for r in rows:
        rm = _report_market(r)
        if market and rm and rm != market:
            continue
        text = str(r.content or "")
        items.append({"id": r.id, "agent_name": r.agent_name, "symbol": r.stock_symbol, "market": rm, "analysis_date": r.analysis_date, "title": r.title or "", "excerpt": text[:300], "content_length": len(text), "updated_at": _iso(r.updated_at)})
        if len(items) >= limit:
            break
    return {"_summary": f"找到 {len(items)} 份已保存的分析报告（近 {since_days} 天）。", "count": len(items), "since_days": since_days, "items": items}


async def get_analysis_report(db: Session, args: dict) -> dict:
    max_chars = _bounded_int(args.get("max_chars"), "max_chars", 8000, 200, 20000)
    row: AnalysisHistory | None = None
    if args.get("report_id") not in (None, ""):
        row = db.query(AnalysisHistory).filter(AnalysisHistory.id == _positive_int(args["report_id"], "report_id")).first()
    else:
        if not str(args.get("symbol") or "").strip():
            raise McpToolError("请提供 report_id 或 symbol")
        symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
        agent_name = str(args.get("agent_name") or "").strip() or None
        q = db.query(AnalysisHistory).filter(AnalysisHistory.stock_symbol == symbol)
        if agent_name:
            q = q.filter(AnalysisHistory.agent_name == agent_name)
        for cand in q.order_by(AnalysisHistory.analysis_date.desc(), AnalysisHistory.updated_at.desc(), AnalysisHistory.id.desc()).limit(10).all():
            cm = _report_market(cand)
            if cm is None or cm == market:
                row = cand
                break
    if row is None:
        raise McpToolError("未找到匹配的分析报告")
    full = str(row.content or "")
    truncated = len(full) > max_chars
    return {
        "_summary": f"已读取报告 #{row.id}（{row.agent_name} / {row.stock_symbol} / {row.analysis_date}）" + ("，内容已截断。" if truncated else "。"),
        "report": {"id": row.id, "agent_name": row.agent_name, "symbol": row.stock_symbol, "market": _report_market(row), "analysis_date": row.analysis_date, "title": row.title or "", "content": full[:max_chars], "content_length": len(full), "truncated": truncated, "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at)},
    }


async def list_accounts(db: Session, args: dict) -> dict:
    q = db.query(Account)
    if not bool(args.get("include_disabled", False)):
        q = q.filter(Account.enabled == True)  # noqa: E712
    items = [{"id": a.id, "name": a.name, "available_funds": float(a.available_funds or 0), "enabled": bool(a.enabled), "position_count": len(a.positions or []), "updated_at": _iso(a.updated_at)} for a in q.order_by(Account.id.asc()).all()]
    return {"_summary": f"共 {len(items)} 个实盘账户。", "count": len(items), "items": items}


async def list_positions(db: Session, args: dict) -> dict:
    scope = str(args.get("scope") or "all").strip().lower()
    if scope not in {"live", "paper", "all"}:
        raise McpToolError("scope 仅支持 live、paper 或 all")
    account_id = _positive_int(args["account_id"], "account_id") if args.get("account_id") not in (None, "") else None
    symbol_f, market_f = None, None
    if args.get("symbol") is not None and str(args.get("symbol")).strip():
        symbol_f, market_f = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    elif args.get("market") is not None and str(args.get("market")).strip():
        market_f = _resolve_market(args.get("market"))

    live_items: list[dict] = []
    if scope in {"live", "all"}:
        q = db.query(Position, Stock, Account).join(Stock, Position.stock_id == Stock.id).join(Account, Position.account_id == Account.id).order_by(Account.id.asc(), Stock.sort_order.asc(), Position.id.asc())
        if account_id is not None:
            q = q.filter(Position.account_id == account_id)
        if market_f:
            q = q.filter(Stock.market == market_f)
        if symbol_f:
            q = q.filter(Stock.symbol == symbol_f)
        live_items = [
            {"position_id": p.id, "account_id": a.id, "account_name": a.name, "stock_id": s.id, "symbol": s.symbol, "name": s.name, "market": s.market, "asset_type": s.asset_type or "stock", "quantity": normalize_quantity(p.quantity), "cost_price": float(p.cost_price), "invested_amount": float(p.invested_amount) if p.invested_amount is not None else None, "trading_style": p.trading_style or "swing", "updated_at": _iso(p.updated_at)}
            for p, s, a in q.all()
        ]

    paper_items: list[dict] = []
    if scope in {"paper", "all"} and account_id is None:
        pq = db.query(PaperTradingPosition).filter(PaperTradingPosition.status == "open")
        if market_f:
            pq = pq.filter(PaperTradingPosition.stock_market == market_f)
        if symbol_f:
            pq = pq.filter(PaperTradingPosition.stock_symbol == symbol_f)
        paper_items = [
            {"paper_position_id": pp.id, "symbol": pp.stock_symbol, "name": pp.stock_name or pp.stock_symbol, "market": pp.stock_market, "quantity": normalize_quantity(pp.quantity), "entry_price": float(pp.entry_price), "current_price": float(pp.current_price) if pp.current_price is not None else None, "stop_loss": float(pp.stop_loss) if pp.stop_loss is not None else None, "target_price": float(pp.target_price) if pp.target_price is not None else None, "unrealized_pnl": float(pp.unrealized_pnl) if pp.unrealized_pnl is not None else None, "opened_at": _iso(pp.opened_at)}
            for pp in pq.order_by(PaperTradingPosition.id.asc()).all()
        ]
    return {"_summary": f"实盘持仓 {len(live_items)} 条，模拟盘持仓 {len(paper_items)} 条（scope={scope}）。", "scope": scope, "live_positions": live_items, "paper_positions": paper_items}


async def list_price_alerts(db: Session, args: dict) -> dict:
    symbol, market = None, None
    if args.get("symbol") is not None and str(args.get("symbol")).strip():
        symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    elif args.get("market") is not None and str(args.get("market")).strip():
        market = _resolve_market(args.get("market"))
    enabled = args.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        raise McpToolError("enabled 必须是布尔值")
    limit = _bounded_int(args.get("limit"), "limit", 20, 1, 50)
    items = [price_alert_service.compact_alert_rule(r) for r in price_alert_service.list_alert_rules(db, symbol=symbol, market=market, enabled=enabled, limit=limit)]
    return {"_summary": f"共找到 {len(items)} 条价格提醒规则。", "count": len(items), "items": items}


_READ_HINT = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_EXT_HINT = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}

DOMAIN_READ_TOOLS = (
    (search_stocks, "按代码或名称搜索标的，返回精确 (market, symbol, name, asset_type)。", {"query": {"type": "string"}, "market": _MARKET_PROP, "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10}}, ["query"], {"title": "Search Stocks", **_READ_HINT}),
    (get_market_status, "查询 CN/HK/US 三地交易所当前交易日历状态、时区与时段。", {}, [], {"title": "Get Market Status", **_READ_HINT}),
    (get_stock_fundamentals, "查询个股基本面摘要（估值与财报核心指标）。", {"symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}}, ["symbol"], {"title": "Get Stock Fundamentals", **_EXT_HINT}),
    (get_monitoring_health, "只读查询价格提醒扫描心跳、规则健康、日额度与分渠道投递统计（不含密钥）。", {"limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}}, [], {"title": "Get Monitoring Health", **_READ_HINT}),
    (get_notification_channels, "只读列出通知渠道 ID、名称、类型、启用与默认状态（不含密钥或 Webhook）。", {}, [], {"title": "Get Notification Channels", **_READ_HINT}),
    (list_analysis_reports, "按标的/市场/Agent 列出近期已保存的 AI 分析报告元数据与摘要。", {"symbol": _SYMBOL_PROP, "market": _MARKET_PROP, "agent_name": {"type": "string"}, "since_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30}, "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10}}, [], {"title": "List Analysis Reports", **_READ_HINT}),
    (get_analysis_report, "按 report_id 或 symbol 读取已保存分析报告正文（自动截断与脱敏）。", {"report_id": {"type": "integer", "minimum": 1}, "symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}, "agent_name": {"type": "string"}, "max_chars": {"type": "integer", "minimum": 200, "maximum": 20000, "default": 8000}}, [], {"title": "Get Analysis Report", **_READ_HINT}),
    (list_accounts, "列出实盘交易账户列表（ID、名称、可用资金、启用状态、持仓条数）。", {"include_disabled": {"type": "boolean", "default": False}}, [], {"title": "List Accounts", **_READ_HINT}),
    (list_positions, "结构化列出实盘和/或模拟盘持仓，支持按账户、市场、代码过滤。", {"scope": {"type": "string", "enum": ["live", "paper", "all"], "default": "all"}, "account_id": {"type": "integer", "minimum": 1}, "market": _MARKET_PROP, "symbol": _SYMBOL_PROP}, [], {"title": "List Positions", **_READ_HINT}),
    (list_price_alerts, "列出已配置的价格提醒规则，支持按标的、市场、启停过滤。", {"symbol": _SYMBOL_PROP, "market": _MARKET_PROP, "enabled": {"type": "boolean"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}}, [], {"title": "List Price Alerts", **_READ_HINT}),
)
