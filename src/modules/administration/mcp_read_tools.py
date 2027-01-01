"""Read-only domain MCP tools backed by PanWatch's public services and ORM models."""

from __future__ import annotations

import asyncio
import re
from dataclasses import asdict, is_dataclass
from datetime import UTC, date, datetime, timedelta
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
from src.modules.portfolio.portfolio_benchmark import benchmark_options, build_attribution, build_portfolio_benchmark
from src.modules.portfolio.portfolio_diagnostics import diagnose_positions
from src.modules.portfolio.quantity import normalize_quantity
from src.modules.strategy.entry_candidates import list_entry_candidates
from src.modules.strategy.strategy_engine import list_strategy_signals
from src.modules.portfolio.valuation import diagnostic_holdings, fetch_quotes, stock_currency, value_portfolio
from src.platform.markets.registry import installed_markets
from src.platform.markets.scope import MarketScopeError, read_scope, require_enabled
from src.platform.persistence.models import (
    Account,
    AnalysisHistory,
    MarketScanSnapshot,
    NotifyChannel,
    PaperTradingPosition,
    Position,
    PriceAlertDelivery,
    PriceAlertHit,
    PriceAlertRule,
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


def _check_market(scope, market: str) -> None:
    try:
        require_enabled(scope, market)
    except MarketScopeError as exc:
        raise McpToolError(exc.message) from exc


def fetch_index_quotes(tencent_symbols: list[str]) -> list[dict]:
    """Fetch major market index quotes. Tests may patch this function."""
    from src.platform.marketdata.marketdata_client import get_market_data

    return list(get_market_data().index_quotes(tencent_symbols) or [])


def fetch_discovery_data(market: str, limit: int) -> tuple[list[dict], list[dict]]:
    """Fetch hot boards and hot stocks for a market. Tests may patch this function."""
    from src.platform.marketdata.collectors.discovery_collector import EastMoneyDiscoveryCollector

    collector = EastMoneyDiscoveryCollector()
    boards: list[dict] = []
    if market == "CN":
        for b in collector.fetch_hot_boards(market=market, mode="gainers", limit=limit) or []:
            boards.append({"code": b.code, "name": b.name, "change_pct": b.change_pct, "turnover": b.turnover})
    stocks = [
        {"symbol": s.symbol, "market": s.market, "name": s.name, "price": s.price, "change_pct": s.change_pct, "turnover": s.turnover}
        for s in (collector.fetch_hot_stocks(market=market, mode="turnover", limit=limit) or [])
    ]
    return boards, stocks


def fetch_opportunities_data(*, market: str, min_score: float, limit: int, include_signals: bool) -> dict:
    """Read entry candidates and strategy signals. Tests may patch this function."""
    cand_res = list_entry_candidates(market=market, status="active", min_score=min_score, limit=limit)
    sig_res = list_strategy_signals(market=market, status="active", min_score=min_score, limit=limit) if include_signals else {"items": []}
    return {"candidates": cand_res, "signals": sig_res}


def _report_market(row: AnalysisHistory) -> str | None:
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    market = getattr(row, "stock_market", None) or raw.get("stock_market") or raw.get("market")
    return str(market).upper() if market else None


async def search_stocks(_db: Session, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        raise McpToolError("query 不能为空")
    market = _resolve_market(args.get("market")) or ""
    scope = read_scope(_db)
    if market:
        _check_market(scope, market)
    markets = (market,) if market else scope.enabled_ids
    limit = _bounded_int(args.get("limit"), "limit", 10, 1, 20)
    try:
        results = await asyncio.gather(*(asyncio.to_thread(fetch_stock_catalog, query, code, limit) for code in markets))
        rows = [item for rows in results for item in rows or [] if item.get("market") in markets]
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
    scope = read_scope(_db)
    for definition in installed_markets():
        code = definition.id
        if code not in scope.enabled_ids:
            continue
        try:
            status = trading_calendar.market_status(code)
            is_trading = status == "trading"
        except Exception:
            status, is_trading = "unknown", None
        sessions = [f"{s.start.strftime('%H:%M')}-{s.end.strftime('%H:%M')}" for s in trading_calendar.trading_sessions(code)]
        markets.append({"market": code, "name": definition.names["zh-CN"], "timezone": definition.timezone, "status": status, "is_trading": is_trading, "sessions": sessions})
    summary = "；".join(f"{m['market']}({m['name']}): {m['status']}" for m in markets)
    return {"_summary": f"已启用市场状态（observed_at={observed_at}）：{summary}", "observed_at": observed_at, "markets": markets}


async def get_stock_fundamentals(_db: Session, args: dict) -> dict:
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    _check_market(read_scope(_db), market)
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


def _analysis_date(args: dict) -> str | None:
    """Optional exact report date; replaces the since_days window when given."""
    value = str(args.get("analysis_date") or "").strip()
    if not value:
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        date.fromisoformat(value)
    except ValueError:
        raise McpToolError("analysis_date 格式为 YYYY-MM-DD") from None
    return value


# Report text is model output and may quote notification settings or token-bearing links. The /mcp
# transport masks api_key=/Bearer/pwmcp_/sk- values; these cover webhook addresses and common
# token URLs, and run before any excerpt or content is cut so a credential is never split in half.
_REPORT_SECRET_URL_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"(?i)\b(tgram|lark|dingtalk|discord|pover|bark|barks|wecombot|serverchan)://[^\s\"'<>]+"), r"\1://***"),
    (re.compile(r"(?i)(/hook/)[A-Za-z0-9\-_]+"), r"\1***"),
    (re.compile(r"(?i)([?&](?:key|access_token|token|sendkey|secret|sign|apikey|api_key)=)[^&\s\"'<>]+"), r"\1***"),
    (re.compile(r"(?i)(api\.telegram\.org/bot)[^/\s\"'<>]+"), r"\1***"),
    (re.compile(r"(?i)(sctapi\.ftqq\.com/)[^/\s\"'<>]+?(\.send)"), r"\1***\2"),
    (re.compile(r"(?i)(discord(?:app)?\.com/api/webhooks/\d+/)[^/\s\"'<>]+"), r"\1***"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s:@\"'<>]+:[^/\s@\"'<>]+@"), r"\1***:***@"),
)


def _mask_report_text(text) -> str:
    value = str(text or "")
    for pattern, replacement in _REPORT_SECRET_URL_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


async def list_analysis_reports(db: Session, args: dict) -> dict:
    raw_symbol = str(args.get("symbol") or "").strip()
    symbol, market = None, None
    market_wide = raw_symbol == "*"
    if not market_wide and raw_symbol:
        symbol, market = normalize_instrument(raw_symbol, args.get("market"), default_market="CN")
    elif str(args.get("market") or "").strip():
        market = _resolve_market(args.get("market"))
    agent_name = str(args.get("agent_name") or "").strip() or None
    day = _analysis_date(args)
    since_days = _bounded_int(args.get("since_days"), "since_days", 30, 1, 365)
    limit = _bounded_int(args.get("limit"), "limit", 10, 1, 30)
    cutoff = (datetime.now(UTC).date() - timedelta(days=since_days)).isoformat()

    q = db.query(AnalysisHistory)
    q = q.filter(AnalysisHistory.analysis_date == day) if day else q.filter(AnalysisHistory.analysis_date >= cutoff)
    if market_wide:
        q = q.filter(AnalysisHistory.stock_symbol.like("*%"))
    elif symbol:
        q = q.filter(AnalysisHistory.stock_symbol == symbol)
    if agent_name:
        q = q.filter(AnalysisHistory.agent_name == agent_name)
    rows = q.order_by(AnalysisHistory.analysis_date.desc(), AnalysisHistory.updated_at.desc(), AnalysisHistory.id.desc()).limit(limit * 3).all()
    items = []
    for r in rows:
        rm = _report_market(r)
        if market and rm and rm != market:
            continue
        text = _mask_report_text(r.content)
        items.append({"id": r.id, "agent_name": r.agent_name, "symbol": r.stock_symbol, "market": rm, "analysis_date": r.analysis_date, "degraded": r.stock_symbol == "*:degraded", "title": _mask_report_text(r.title), "excerpt": text[:300], "content_length": len(text), "updated_at": _iso(r.updated_at)})
        if len(items) >= limit:
            break
    window = day or f"近 {since_days} 天"
    return {"_summary": f"找到 {len(items)} 份已保存的分析报告（{window}）。", "count": len(items), "analysis_date": day, "since_days": since_days, "items": items}


async def get_analysis_report(db: Session, args: dict) -> dict:
    max_chars = _bounded_int(args.get("max_chars"), "max_chars", 8000, 200, 100000)
    row: AnalysisHistory | None = None
    if args.get("report_id") not in (None, ""):
        row = db.query(AnalysisHistory).filter(AnalysisHistory.id == _positive_int(args["report_id"], "report_id")).first()
    else:
        agent_name = str(args.get("agent_name") or "").strip() or None
        raw_symbol = str(args.get("symbol") or "").strip()
        if not raw_symbol and not agent_name:
            raise McpToolError("请提供 report_id、symbol 或 agent_name")
        # An agent name alone asks for its latest whole-instance report, so no report_id lookup is needed first.
        market_wide = raw_symbol == "*" or not raw_symbol
        symbol, market = None, None
        if not market_wide:
            symbol, market = normalize_instrument(raw_symbol, args.get("market"), default_market="CN")
        elif str(args.get("market") or "").strip():
            market = _resolve_market(args.get("market"))
        day = _analysis_date(args)
        q = db.query(AnalysisHistory).filter(AnalysisHistory.stock_symbol.like("*%") if market_wide else AnalysisHistory.stock_symbol == symbol)
        if agent_name:
            q = q.filter(AnalysisHistory.agent_name == agent_name)
        if day:
            q = q.filter(AnalysisHistory.analysis_date == day)
        for cand in q.order_by(AnalysisHistory.analysis_date.desc(), AnalysisHistory.updated_at.desc(), AnalysisHistory.id.desc()).limit(10).all():
            cm = _report_market(cand)
            if cm is None or cm == market:
                row = cand
                break
    if row is None:
        raise McpToolError("未找到匹配的分析报告")
    full = _mask_report_text(row.content)
    truncated = len(full) > max_chars
    return {
        "_summary": f"已读取报告 #{row.id}（{row.agent_name} / {row.stock_symbol} / {row.analysis_date}）" + ("，内容已截断。" if truncated else "。"),
        "report": {"id": row.id, "agent_name": row.agent_name, "symbol": row.stock_symbol, "market": _report_market(row), "analysis_date": row.analysis_date, "degraded": row.stock_symbol == "*:degraded", "title": _mask_report_text(row.title), "content": full[:max_chars], "content_length": len(full), "truncated": truncated, "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at)},
    }


async def list_accounts(db: Session, args: dict) -> dict:
    q = db.query(Account)
    if not bool(args.get("include_disabled", False)):
        q = q.filter(Account.enabled == True)  # noqa: E712
    scope = read_scope(db)
    items = [
        {"id": a.id, "name": a.name, "available_funds": float(a.available_funds or 0),
         "cash_currency": a.cash_currency, "enabled": bool(a.enabled),
         "position_count": sum(1 for p in a.positions if a.enabled and p.stock and p.stock.market in scope.enabled_ids),
         "updated_at": _iso(a.updated_at)}
        for a in q.order_by(Account.id.asc()).all()
    ]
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

    markets = read_scope(db)
    if market_f:
        _check_market(markets, market_f)
    live_items: list[dict] = []
    if scope in {"live", "all"}:
        q = db.query(Position, Stock, Account).join(Stock, Position.stock_id == Stock.id).join(Account, Position.account_id == Account.id).filter(Account.enabled.is_(True), Stock.market.in_(markets.enabled_ids)).order_by(Account.id.asc(), Stock.sort_order.asc(), Position.id.asc())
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
        pq = db.query(PaperTradingPosition).filter(
            PaperTradingPosition.status == "open", PaperTradingPosition.stock_market.in_(markets.enabled_ids))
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
    offset = args.get("offset", 0)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise McpToolError("offset 必须是非负整数")
    rows, total, enabled_count = price_alert_service.list_alert_rules_page(
        db, symbol=symbol, market=market, enabled=enabled, limit=limit, offset=offset,
    )
    items = [price_alert_service.compact_alert_rule(r) for r in rows]
    count = len(items)
    has_more = count > 0 and offset + count < total
    next_offset = offset + count if has_more else None
    summary = f"共 {total} 条价格提醒规则，已启用 {enabled_count} 条，本页返回 {count} 条。"
    if has_more:
        summary += f"下一页请传 offset={next_offset}。"
    return {
        "_summary": summary, "total": total, "enabled_count": enabled_count,
        "count": count, "limit": limit, "offset": offset,
        "has_more": has_more, "next_offset": next_offset, "items": items,
    }


async def get_market_overview(db: Session, args: dict) -> dict:
    market = _resolve_market(args.get("market")) if args.get("market") not in (None, "") else None
    hot_limit = _bounded_int(args.get("hot_limit"), "hot_limit", 6, 1, 15)
    scope = read_scope(db)
    if market:
        _check_market(scope, market)
    market_ids = (market,) if market else scope.enabled_ids
    targets = [
        {"symbol": index.symbol, "name": index.names["zh-CN"], "market": definition.id,
         "tencent_symbol": index.vendor_symbols["tencent"], "response_symbol": index.response_symbol or index.symbol}
        for definition in installed_markets() if definition.id in market_ids
        for index in definition.indices if index.show_on_home and index.vendor_symbols.get("tencent")
    ]
    observed_at = datetime.now(UTC).isoformat()

    indices: list[dict] = []
    try:
        raw_quotes = await asyncio.to_thread(fetch_index_quotes, [idx["tencent_symbol"] for idx in targets]) if targets else []
        qmap = {str(q.get("symbol") or ""): q for q in raw_quotes if isinstance(q, dict)}
        for idx in targets:
            q = qmap.get(idx["response_symbol"]) or qmap.get(idx["symbol"]) or {}
            indices.append({"symbol": idx["symbol"], "name": idx["name"], "market": idx["market"], "price": q.get("current_price"), "change_pct": q.get("change_pct"), "change_amount": q.get("change_amount")})
    except Exception:
        indices = []

    hot_market = market or next(iter(market_ids), None)
    hot_boards: list[dict] = []
    hot_stocks: list[dict] = []
    discovery_source = "live"
    try:
        if hot_market:
            hot_boards, hot_stocks = await asyncio.to_thread(fetch_discovery_data, hot_market, hot_limit)
    except Exception:
        discovery_source = "snapshot"
    if not hot_stocks:
        discovery_source = "snapshot"
        latest = db.query(MarketScanSnapshot.snapshot_date).filter(MarketScanSnapshot.stock_market == hot_market).order_by(MarketScanSnapshot.snapshot_date.desc()).first()
        if latest:
            snaps = db.query(MarketScanSnapshot).filter(MarketScanSnapshot.stock_market == hot_market, MarketScanSnapshot.snapshot_date == latest[0]).order_by(MarketScanSnapshot.score_seed.desc()).limit(hot_limit).all()
            hot_stocks = [{"symbol": s.stock_symbol, "market": s.stock_market, "name": s.stock_name or s.stock_symbol, "price": (s.quote or {}).get("price") or (s.quote or {}).get("current_price"), "change_pct": (s.quote or {}).get("change_pct")} for s in snaps]

    idx_preview = "，".join(f"{i['name']} {i['change_pct']:+.2f}%" for i in indices if isinstance(i.get("change_pct"), (int, float))) or "指数行情暂不可用"
    return {
        "_summary": f"市场总览（{market or '/'.join(market_ids)}）：{idx_preview}；热门板块 {len(hot_boards)} 个，热点股 {len(hot_stocks)} 只（source={discovery_source}）。",
        "observed_at": observed_at, "market": market or "ALL", "hot_market": hot_market,
        "discovery_source": discovery_source, "indices": indices, "hot_boards": hot_boards[:hot_limit], "hot_stocks": hot_stocks[:hot_limit],
    }


async def list_opportunities(_db: Session, args: dict) -> dict:
    market = _resolve_market(args.get("market")) or "" if args.get("market") not in (None, "") else ""
    min_score_raw = args.get("min_score", 0)
    if isinstance(min_score_raw, bool):
        raise McpToolError("min_score 必须是 0 到 100 的数字")
    try:
        min_score = float(min_score_raw)
    except (TypeError, ValueError) as exc:
        raise McpToolError("min_score 必须是 0 到 100 的数字") from exc
    if not (0 <= min_score <= 100):
        raise McpToolError("min_score 必须在 0 到 100 之间")
    limit = _bounded_int(args.get("limit"), "limit", 10, 1, 30)
    include_signals = bool(args.get("include_signals", True))

    markets = read_scope(_db)
    if market:
        _check_market(markets, market)
    market_ids = (market,) if market else markets.enabled_ids
    groups = await asyncio.gather(*(asyncio.to_thread(
        fetch_opportunities_data, market=code, min_score=min_score, limit=limit, include_signals=include_signals,
    ) for code in market_ids))

    def ranked(section):
        return sorted((row for group in groups for row in (group.get(section) or {}).get("items", [])
                       if (row.get("stock_market") or row.get("market")) in market_ids),
                      key=lambda row: float(row.get("score") or 0), reverse=True)

    cand_raw, sig_raw = ranked("candidates"), ranked("signals")
    candidates = [
        {"symbol": c.get("stock_symbol") or c.get("symbol"), "market": c.get("stock_market") or c.get("market"), "name": c.get("stock_name") or c.get("name"), "score": c.get("score"), "strategy": c.get("strategy") or c.get("strategy_code"), "action": c.get("action") or c.get("signal"), "status": c.get("status"), "snapshot_date": c.get("snapshot_date"), "reason": str(c.get("reason") or c.get("summary") or "")[:200]}
        for c in cand_raw[:limit]
    ]
    signals = [
        {"symbol": s.get("stock_symbol") or s.get("symbol"), "market": s.get("stock_market") or s.get("market"), "name": s.get("stock_name") or s.get("name"), "score": s.get("score"), "strategy_code": s.get("strategy_code"), "signal": s.get("signal") or s.get("action"), "risk_level": s.get("risk_level"), "snapshot_date": s.get("snapshot_date")}
        for s in sig_raw[:limit]
    ]
    return {
        "_summary": f"机会候选池共 {len(candidates)} 条，策略信号 {len(signals)} 条（market={market or 'ALL'}, min_score={min_score}）。",
        "market": market or "ALL", "min_score": min_score, "candidate_count": len(candidates), "signal_count": len(signals),
        "candidates": candidates, "signals": signals,
    }


async def get_portfolio_diagnostics(db: Session, args: dict) -> dict:
    scope = str(args.get("scope") or "live").strip().lower()
    if scope not in {"live", "paper"}:
        raise McpToolError("scope 仅支持 live 或 paper")
    include_benchmark = bool(args.get("include_benchmark", False))
    markets = read_scope(db)
    options = benchmark_options(markets.enabled_ids)
    benchmark_code = str(args.get("benchmark") or next(iter(options), "")).strip()
    if include_benchmark and benchmark_code not in options:
        raise McpToolError("所选基准在当前市场范围不可用")
    days = _bounded_int(args.get("days"), "days", 60, 20, 250)
    currency = markets.base_currency if scope == "live" else None
    cash = None
    if scope == "live":
        def load_summary(bind):
            with Session(bind) as worker_db:
                return value_portfolio(worker_db, markets, target=currency, quote_loader=fetch_quotes)[0]

        summary = await asyncio.to_thread(load_summary, db.get_bind())
        holdings = diagnostic_holdings(summary)
        cash = summary["total"]["cash"]["value"]
        if holdings is None:
            return {"_summary": "组合估值不完整，无法生成诊断。", "scope": scope, "currency": currency,
                    "reason": "valuation_unavailable", "total": summary["total"], "diagnostics": None}
    else:
        holdings = [
            {"symbol": pp.stock_symbol, "market": pp.stock_market, "name": pp.stock_name or pp.stock_symbol,
             "quantity": normalize_quantity(pp.quantity), "fx": 1.0,
             "market_value": float(pp.current_price if pp.current_price is not None else pp.entry_price) * pp.quantity,
             "unrealized_pnl": float(pp.unrealized_pnl or 0.0), "strategy_code": pp.strategy_code or ""}
            for pp in db.query(PaperTradingPosition).filter(
                PaperTradingPosition.status == "open", PaperTradingPosition.stock_market.in_(markets.enabled_ids))
        ]

    diag = diagnose_positions(holdings)
    total_mv = float(diag.get("total_market_value") or 0.0)
    total_equity = round(total_mv + cash, 2) if cash is not None else total_mv if scope == "paper" else None
    exposure_pct = round(total_mv / total_equity * 100, 2) if total_equity is not None and total_equity > 0 else None

    benchmark_summary = None
    attribution_items: list[dict] = []
    if include_benchmark and holdings:
        try:
            bench = await asyncio.to_thread(build_portfolio_benchmark, holdings, days=days, benchmark_code=benchmark_code)
            if isinstance(bench, dict):
                benchmark_summary = {k: v for k, v in bench.items() if k != "curve"}
            attribution_items = (await asyncio.to_thread(build_attribution, holdings, days=days, benchmark_code=benchmark_code) or [])[:10]
        except Exception:
            benchmark_summary = None

    return {
        "_summary": f"组合诊断（scope={scope}）：共 {diag['position_count']} 只持仓，总市值 {total_mv:.2f} {currency or '模拟资金'}，HHI={diag['hhi']:.2f}，最大单仓 {diag['max_weight'] * 100:.1f}%，风险提示 {len(diag['alerts'])} 条。",
        "scope": scope, "diagnostics": diag,
        "currency": currency, "cash": cash, "total_equity": total_equity, "exposure_pct": exposure_pct,
        "cash_cny": cash if currency == "CNY" else None,
        "total_equity_cny": total_equity if currency == "CNY" else None,
        "benchmark": benchmark_summary, "attribution": attribution_items,
    }


async def list_alert_hits(db: Session, args: dict) -> dict:
    rule_id = _positive_int(args["rule_id"], "rule_id") if args.get("rule_id") not in (None, "") else None
    today_only_raw = args.get("today_only")
    if today_only_raw is not None and not isinstance(today_only_raw, bool):
        raise McpToolError("today_only 必须是布尔值")
    today_only = (rule_id is None) if today_only_raw is None else today_only_raw
    limit = _bounded_int(args.get("limit"), "limit", 20, 1, 100)

    q = db.query(PriceAlertHit)
    if rule_id is not None:
        q = q.filter(PriceAlertHit.rule_id == rule_id)
    if today_only:
        start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        q = q.filter(PriceAlertHit.trigger_time >= start)
    hits = q.order_by(PriceAlertHit.trigger_time.desc(), PriceAlertHit.id.desc()).limit(limit).all()
    rule_ids = {h.rule_id for h in hits if h.rule_id is not None}
    stock_ids = {h.stock_id for h in hits if h.stock_id is not None}
    hit_ids = [h.id for h in hits]
    rule_map = {r.id: r for r in db.query(PriceAlertRule).filter(PriceAlertRule.id.in_(rule_ids)).all()} if rule_ids else {}
    stock_map = {s.id: s for s in db.query(Stock).filter(Stock.id.in_(stock_ids)).all()} if stock_ids else {}
    delivery_counts: dict[int, int] = {}
    if hit_ids:
        for d in db.query(PriceAlertDelivery.hit_id).filter(PriceAlertDelivery.hit_id.in_(hit_ids)).all():
            delivery_counts[d[0]] = delivery_counts.get(d[0], 0) + 1

    items = []
    for h in hits:
        rule, stock = rule_map.get(h.rule_id), stock_map.get(h.stock_id)
        items.append({
            "id": h.id, "rule_id": h.rule_id, "rule_name": (rule.name if rule else "") or "提醒",
            "symbol": stock.symbol if stock else "", "name": stock.name if stock else "", "market": stock.market if stock else "CN",
            "trigger_time": _iso(h.trigger_time), "trigger_snapshot": h.trigger_snapshot or {},
            "notify_success": bool(h.notify_success), "notify_error": h.notify_error or "",
            "delivery_count": delivery_counts.get(h.id, 0),
        })
    return {"_summary": f"共找到 {len(items)} 条价格提醒命中记录（today_only={today_only}）。", "count": len(items), "today_only": today_only, "rule_id": rule_id, "items": items}


_READ_HINT = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_EXT_HINT = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}

DOMAIN_READ_TOOLS = (
    (search_stocks, "按代码或名称搜索标的，返回精确 (market, symbol, name, asset_type)。", {"query": {"type": "string"}, "market": _MARKET_PROP, "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10}}, ["query"], {"title": "Search Stocks", **_READ_HINT}),
    (get_market_status, "查询 CN/HK/US 三地交易所当前交易日历状态、时区与时段。", {}, [], {"title": "Get Market Status", **_READ_HINT}),
    (get_market_overview, "聚合查询 CN/HK/US 核心大盘指数与热门板块/热点股（实时失败时自动回退本地扫描快照）。", {"market": _MARKET_PROP, "hot_limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 6}}, [], {"title": "Get Market Overview", **_EXT_HINT}),
    (get_stock_fundamentals, "查询个股基本面摘要（估值与财报核心指标）。", {"symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}}, ["symbol"], {"title": "Get Stock Fundamentals", **_EXT_HINT}),
    (list_opportunities, "查询 PanWatch 机会候选池与活跃策略信号（支持按市场和最低评分过滤）。", {"market": _MARKET_PROP, "min_score": {"type": "number", "minimum": 0, "maximum": 100, "default": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10}, "include_signals": {"type": "boolean", "default": True}}, [], {"title": "List Opportunities", **_READ_HINT}),
    (get_portfolio_diagnostics, "只读诊断实盘或模拟盘组合的集中度（HHI）、最大单仓、市场分布、仓位占比与风险提示，可选附加基准对比与归因。", {"scope": {"type": "string", "enum": ["live", "paper"], "default": "live"}, "include_benchmark": {"type": "boolean", "default": False}, "benchmark": {"type": "string", "description": "已启用市场的基准指数代码"}, "days": {"type": "integer", "minimum": 20, "maximum": 250, "default": 60}}, [], {"title": "Get Portfolio Diagnostics", **_EXT_HINT}),
    (get_monitoring_health, "只读查询价格提醒扫描心跳、规则健康、日额度与分渠道投递统计（不含密钥）。", {"limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}}, [], {"title": "Get Monitoring Health", **_READ_HINT}),
    (get_notification_channels, "只读列出通知渠道 ID、名称、类型、启用与默认状态（不含密钥或 Webhook）。", {}, [], {"title": "Get Notification Channels", **_READ_HINT}),
    (list_analysis_reports, "按标的/市场/Agent 列出已保存的 AI 分析报告元数据与摘要；传 analysis_date 看某一天，symbol 传 * 只看整份市场报告（盘前展望、每日复盘等）。", {"symbol": {**_SYMBOL_PROP, "description": "证券代码，如 600519、00700、AAPL；传 * 表示整份市场报告"}, "market": _MARKET_PROP, "agent_name": {"type": "string"}, "analysis_date": {"type": "string", "description": "YYYY-MM-DD；给出时只看这一天，不再按 since_days 回溯"}, "since_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30}, "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10}}, [], {"title": "List Analysis Reports", **_READ_HINT}),
    (get_analysis_report, "读取一份已保存的分析报告正文（自动截断并脱敏凭据）。传 report_id；或传 agent_name 读取该 Agent 最新一份，只给 agent_name 时取整份市场报告，可再加 analysis_date、symbol 缩小范围。", {"report_id": {"type": "integer", "minimum": 1}, "symbol": {**_SYMBOL_PROP, "description": "证券代码；传 * 表示整份市场报告"}, "market": {**_MARKET_PROP, "default": "CN"}, "agent_name": {"type": "string"}, "analysis_date": {"type": "string", "description": "YYYY-MM-DD"}, "max_chars": {"type": "integer", "minimum": 200, "maximum": 100000, "default": 8000}}, [], {"title": "Get Analysis Report", **_READ_HINT}),
    (list_accounts, "列出实盘交易账户列表（ID、名称、可用资金、启用状态、持仓条数）。", {"include_disabled": {"type": "boolean", "default": False}}, [], {"title": "List Accounts", **_READ_HINT}),
    (list_positions, "结构化列出实盘和/或模拟盘持仓，支持按账户、市场、代码过滤。", {"scope": {"type": "string", "enum": ["live", "paper", "all"], "default": "all"}, "account_id": {"type": "integer", "minimum": 1}, "market": _MARKET_PROP, "symbol": _SYMBOL_PROP}, [], {"title": "List Positions", **_READ_HINT}),
    (list_price_alerts, "按标的、市场、启停状态筛选价格提醒。total 和 enabled_count 统计全部匹配规则，count 仅为本页条数。has_more 为真时，保持筛选条件并用 next_offset 继续查询。", {
        "symbol": _SYMBOL_PROP, "market": _MARKET_PROP, "enabled": {"type": "boolean"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
        "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "跳过的匹配规则数，按最近更新时间倒序分页"},
    }, [], {"title": "List Price Alerts", **_READ_HINT}),
    (list_alert_hits, "查询价格提醒命中历史（默认今日命中；传 rule_id 可查看指定规则历史与推送结果）。", {"rule_id": {"type": "integer", "minimum": 1}, "today_only": {"type": "boolean"}, "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}}, [], {"title": "List Alert Hits", **_READ_HINT}),
)
