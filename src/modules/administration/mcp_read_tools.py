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
from src.modules.portfolio.portfolio_benchmark import DEFAULT_BENCHMARK, INDEX_TENCENT, build_attribution, build_portfolio_benchmark
from src.modules.portfolio.portfolio_diagnostics import diagnose_positions
from src.modules.portfolio.quantity import normalize_quantity
from src.modules.strategy.entry_candidates import list_entry_candidates
from src.modules.strategy.strategy_engine import list_strategy_signals
from src.platform.marketdata.models import MARKETS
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


_OVERVIEW_INDICES = (
    {"symbol": "000001", "name": "上证指数", "market": "CN", "tencent_symbol": "sh000001", "response_symbol": "000001"},
    {"symbol": "399001", "name": "深证成指", "market": "CN", "tencent_symbol": "sz399001", "response_symbol": "399001"},
    {"symbol": "399006", "name": "创业板指", "market": "CN", "tencent_symbol": "sz399006", "response_symbol": "399006"},
    {"symbol": "HSI", "name": "恒生指数", "market": "HK", "tencent_symbol": "hkHSI", "response_symbol": "HSI"},
    {"symbol": "IXIC", "name": "纳斯达克", "market": "US", "tencent_symbol": "usIXIC", "response_symbol": ".IXIC"},
    {"symbol": "DJI", "name": "道琼斯", "market": "US", "tencent_symbol": "usDJI", "response_symbol": ".DJI"},
)
_FX_DEFAULTS = {"CN": 1.0, "HK": 0.92, "US": 7.25}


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


def fetch_position_quotes(stocks: list[Stock]) -> dict[tuple[str, str], float]:
    """Fetch latest prices for held stocks grouped by market. Tests may patch this function."""
    from src.platform.marketdata.marketdata_client import md_quote_rows

    grouped: dict[str, list[str]] = {}
    for s in stocks:
        grouped.setdefault(s.market, []).append(s.symbol)
    prices: dict[tuple[str, str], float] = {}
    for market, syms in grouped.items():
        try:
            for item in md_quote_rows(syms, market) or []:
                price = item.get("current_price")
                if price is not None:
                    prices[(market, str(item.get("symbol") or "").upper())] = float(price)
        except Exception:
            continue
    return prices


def fetch_opportunities_data(*, market: str, min_score: float, limit: int, include_signals: bool) -> dict:
    """Read entry candidates and strategy signals. Tests may patch this function."""
    cand_res = list_entry_candidates(market=market, status="active", min_score=min_score, limit=limit)
    sig_res = list_strategy_signals(market=market, status="active", min_score=min_score, limit=limit) if include_signals else {"items": []}
    return {"candidates": cand_res, "signals": sig_res}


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


async def get_market_overview(db: Session, args: dict) -> dict:
    market = _resolve_market(args.get("market")) if args.get("market") not in (None, "") else None
    hot_limit = _bounded_int(args.get("hot_limit"), "hot_limit", 6, 1, 15)
    targets = [idx for idx in _OVERVIEW_INDICES if not market or idx["market"] == market]
    observed_at = datetime.now(UTC).isoformat()

    indices: list[dict] = []
    try:
        raw_quotes = await asyncio.to_thread(fetch_index_quotes, [idx["tencent_symbol"] for idx in targets])
        qmap = {str(q.get("symbol") or ""): q for q in raw_quotes if isinstance(q, dict)}
        for idx in targets:
            q = qmap.get(idx["response_symbol"]) or qmap.get(idx["symbol"]) or {}
            indices.append({"symbol": idx["symbol"], "name": idx["name"], "market": idx["market"], "price": q.get("current_price"), "change_pct": q.get("change_pct"), "change_amount": q.get("change_amount")})
    except Exception:
        indices = []

    hot_market = market or "CN"
    hot_boards: list[dict] = []
    hot_stocks: list[dict] = []
    discovery_source = "live"
    try:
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
        "_summary": f"市场总览（{market or 'CN/HK/US'}）：{idx_preview}；热门板块 {len(hot_boards)} 个，热点股 {len(hot_stocks)} 只（source={discovery_source}）。",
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

    data = await asyncio.to_thread(fetch_opportunities_data, market=market, min_score=min_score, limit=limit, include_signals=include_signals)
    cand_raw = (data.get("candidates") or {}).get("items") or []
    sig_raw = (data.get("signals") or {}).get("items") or []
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
    benchmark_code = str(args.get("benchmark") or DEFAULT_BENCHMARK).strip()
    if benchmark_code not in INDEX_TENCENT:
        raise McpToolError(f"benchmark 仅支持 {', '.join(INDEX_TENCENT.keys())}")
    days = _bounded_int(args.get("days"), "days", 60, 20, 250)

    holdings: list[dict] = []
    cash_cny = 0.0
    if scope == "live":
        accounts = db.query(Account).filter(Account.enabled == True).all()  # noqa: E712
        cash_cny = round(sum(float(a.available_funds or 0.0) for a in accounts), 2)
        stock_ids = {p.stock_id for a in accounts for p in (a.positions or [])}
        stocks = db.query(Stock).filter(Stock.id.in_(stock_ids)).all() if stock_ids else []
        stock_map = {s.id: s for s in stocks}
        prices = await asyncio.to_thread(fetch_position_quotes, stocks) if stocks else {}
        seen: dict[tuple[str, str], dict] = {}
        for acc in accounts:
            for pos in acc.positions or []:
                stock = stock_map.get(pos.stock_id)
                if not stock:
                    continue
                fx = _FX_DEFAULTS.get(stock.market, 1.0)
                qty = normalize_quantity(pos.quantity)
                cost_cny = float(pos.cost_price) * qty * fx
                live_px = prices.get((stock.market, stock.symbol.upper()))
                mv_cny = (live_px * qty * fx) if live_px is not None else cost_cny
                pnl_cny = (mv_cny - cost_cny) if live_px is not None else 0.0
                key = (stock.market, stock.symbol)
                if key in seen:
                    seen[key]["quantity"] = round(seen[key]["quantity"] + qty, 8)
                    seen[key]["market_value"] += mv_cny
                    seen[key]["unrealized_pnl"] += pnl_cny
                else:
                    row = {"symbol": stock.symbol, "market": stock.market, "name": stock.name, "quantity": qty, "fx": fx, "market_value": mv_cny, "unrealized_pnl": pnl_cny, "strategy_code": pos.trading_style or "swing"}
                    seen[key] = row
                    holdings.append(row)
    else:
        for pp in db.query(PaperTradingPosition).filter(PaperTradingPosition.status == "open").all():
            fx = _FX_DEFAULTS.get(pp.stock_market, 1.0)
            px = float(pp.current_price if pp.current_price is not None else pp.entry_price or 0.0)
            qty = normalize_quantity(pp.quantity)
            holdings.append({"symbol": pp.stock_symbol, "market": pp.stock_market, "name": pp.stock_name or pp.stock_symbol, "quantity": qty, "fx": fx, "market_value": px * qty * fx, "unrealized_pnl": float(pp.unrealized_pnl or 0.0), "strategy_code": pp.strategy_code or ""})

    diag = diagnose_positions(holdings)
    total_mv = float(diag.get("total_market_value") or 0.0)
    total_equity = round(total_mv + cash_cny, 2) if scope == "live" else total_mv
    exposure_pct = round(total_mv / total_equity * 100, 2) if total_equity > 0 else None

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
        "_summary": f"组合诊断（scope={scope}）：共 {diag['position_count']} 只持仓，总市值 {total_mv:.2f} CNY，HHI={diag['hhi']:.2f}，最大单仓 {diag['max_weight'] * 100:.1f}%，风险提示 {len(diag['alerts'])} 条。",
        "scope": scope, "diagnostics": diag,
        "cash_cny": cash_cny if scope == "live" else None, "total_equity_cny": total_equity, "exposure_pct": exposure_pct,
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
    (get_portfolio_diagnostics, "只读诊断实盘或模拟盘组合的集中度（HHI）、最大单仓、市场分布、仓位占比与风险提示，可选附加基准对比与归因。", {"scope": {"type": "string", "enum": ["live", "paper"], "default": "live"}, "include_benchmark": {"type": "boolean", "default": False}, "benchmark": {"type": "string", "enum": ["000300", "000905", "000016", "399006", "000001"], "default": "000300"}, "days": {"type": "integer", "minimum": 20, "maximum": 250, "default": 60}}, [], {"title": "Get Portfolio Diagnostics", **_EXT_HINT}),
    (get_monitoring_health, "只读查询价格提醒扫描心跳、规则健康、日额度与分渠道投递统计（不含密钥）。", {"limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}}, [], {"title": "Get Monitoring Health", **_READ_HINT}),
    (get_notification_channels, "只读列出通知渠道 ID、名称、类型、启用与默认状态（不含密钥或 Webhook）。", {}, [], {"title": "Get Notification Channels", **_READ_HINT}),
    (list_analysis_reports, "按标的/市场/Agent 列出近期已保存的 AI 分析报告元数据与摘要。", {"symbol": _SYMBOL_PROP, "market": _MARKET_PROP, "agent_name": {"type": "string"}, "since_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30}, "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10}}, [], {"title": "List Analysis Reports", **_READ_HINT}),
    (get_analysis_report, "按 report_id 或 symbol 读取已保存分析报告正文（自动截断与脱敏）。", {"report_id": {"type": "integer", "minimum": 1}, "symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}, "agent_name": {"type": "string"}, "max_chars": {"type": "integer", "minimum": 200, "maximum": 20000, "default": 8000}}, [], {"title": "Get Analysis Report", **_READ_HINT}),
    (list_accounts, "列出实盘交易账户列表（ID、名称、可用资金、启用状态、持仓条数）。", {"include_disabled": {"type": "boolean", "default": False}}, [], {"title": "List Accounts", **_READ_HINT}),
    (list_positions, "结构化列出实盘和/或模拟盘持仓，支持按账户、市场、代码过滤。", {"scope": {"type": "string", "enum": ["live", "paper", "all"], "default": "all"}, "account_id": {"type": "integer", "minimum": 1}, "market": _MARKET_PROP, "symbol": _SYMBOL_PROP}, [], {"title": "List Positions", **_READ_HINT}),
    (list_price_alerts, "列出已配置的价格提醒规则，支持按标的、市场、启停过滤。", {"symbol": _SYMBOL_PROP, "market": _MARKET_PROP, "enabled": {"type": "boolean"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}}, [], {"title": "List Price Alerts", **_READ_HINT}),
    (list_alert_hits, "查询价格提醒命中历史（默认今日命中；传 rule_id 可查看指定规则历史与推送结果）。", {"rule_id": {"type": "integer", "minimum": 1}, "today_only": {"type": "boolean"}, "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}}, [], {"title": "List Alert Hits", **_READ_HINT}),
)
