"""Domain read/write MCP tools backed by PanWatch's public services and models.

Strict scope boundary:
- ``DOMAIN_READ_TOOLS`` require only ``mcp:read``.
- ``DOMAIN_WRITE_TOOLS`` require ``mcp:write`` (explicitly opted in alongside ``mcp:read``).
- System settings, AI provider API keys, and notification channel secrets are never exposed.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime, timedelta
import math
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
from src.modules.market.watchlist import add_stock
from src.modules.portfolio.quantity import normalize_quantity, validate_position_quantity
from src.platform.marketdata.instruments import infer_asset_type
from src.platform.marketdata.models import MARKETS
from src.platform.persistence.models import (
    Account,
    AnalysisHistory,
    NotifyChannel,
    PaperTradingPosition,
    Position,
    Stock,
)

_TRADING_STYLES = {"short", "swing", "long"}
_TRADING_STYLE_ALIASES = {
    "short": "short",
    "短线": "short",
    "swing": "swing",
    "波段": "swing",
    "long": "long",
    "长线": "long",
}


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return aware.isoformat()


def _finite_number(value: Any, field: str, *, allow_zero: bool = True, allow_negative: bool = False) -> float:
    if isinstance(value, bool) or value is None or value == "":
        raise McpToolError(f"{field} 必须是数字")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise McpToolError(f"{field} 必须是数字") from exc
    if not math.isfinite(number):
        raise McpToolError(f"{field} 必须是有限数字")
    if not allow_negative and number < 0:
        raise McpToolError(f"{field} 不能为负数")
    if not allow_zero and number == 0:
        raise McpToolError(f"{field} 必须大于 0")
    return number


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or value is None or value == "":
        raise McpToolError(f"{field} 必须是正整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise McpToolError(f"{field} 必须是正整数") from exc
    if number <= 0:
        raise McpToolError(f"{field} 必须是正整数")
    return number


def _normalize_trading_style(value: Any, default: str = "swing") -> str:
    if value is None or str(value).strip() == "":
        return default
    raw = str(value).strip()
    resolved = _TRADING_STYLE_ALIASES.get(raw.lower()) or _TRADING_STYLE_ALIASES.get(raw)
    if resolved not in _TRADING_STYLES:
        raise McpToolError("trading_style 仅支持 short/swing/long（或 短线/波段/长线）")
    return resolved


def _normalize_quantity_checked(value: Any) -> float:
    if isinstance(value, bool) or value is None or value == "":
        raise McpToolError("quantity 必须是大于 0 的数字")
    try:
        return validate_position_quantity(value)
    except Exception as exc:
        raise McpToolError(str(exc)) from exc


def fetch_stock_catalog(query: str, market: str, limit: int):
    """Search the product stock list. Tests may patch this function."""
    from src.platform.marketdata.stock_list import search_stocks as _search_stocks

    return _search_stocks(query, market, limit)


def fetch_fundamentals(symbol: str, market: str):
    """Fetch fundamentals from the shared marketdata client. Tests may patch this function."""
    from src.platform.marketdata.marketdata_client import get_market_data

    return get_market_data().fundamentals([symbol], market=market)


def _ensure_stock(
    db: Session,
    *,
    symbol: str,
    market: str,
    stock_name: str | None = None,
    asset_type: str | None = None,
) -> Stock:
    stock = db.query(Stock).filter(Stock.market == market, Stock.symbol == symbol).first()
    if stock is not None:
        return stock

    resolved_name = str(stock_name or "").strip()
    if not resolved_name:
        try:
            candidates = fetch_stock_catalog(symbol, market, 5) or []
            exact = next(
                (
                    item
                    for item in candidates
                    if str(item.get("symbol") or "").upper() == symbol
                    and str(item.get("market") or "").upper() == market
                ),
                None,
            )
            if exact and exact.get("name"):
                resolved_name = str(exact["name"]).strip()
        except Exception:
            resolved_name = ""
    if not resolved_name:
        resolved_name = symbol

    created = add_stock(
        db,
        symbol=symbol,
        name=resolved_name,
        market=market,
        asset_type=infer_asset_type(resolved_name, asset_type),
    )
    if created is not None:
        return created
    existing = db.query(Stock).filter(Stock.market == market, Stock.symbol == symbol).first()
    if existing is None:
        raise McpToolError(f"无法创建标的 {market}:{symbol}")
    return existing


# ──────────────── Read Tools (mcp:read) ────────────────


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
        {
            "symbol": str(item.get("symbol") or ""),
            "name": str(item.get("name") or ""),
            "market": str(item.get("market") or ""),
            "asset_type": str(item.get("asset_type") or "stock"),
        }
        for item in list(rows or [])[:limit]
    ]
    return {
        "_summary": f"找到 {len(items)} 个匹配标的（query={query}）。",
        "query": query,
        "market": market or "ALL",
        "count": len(items),
        "items": items,
    }


async def get_market_status(_db: Session, _args: dict) -> dict:
    from src.platform.scheduling import trading_calendar

    observed_at = datetime.now(UTC).isoformat()
    markets = []
    for code, definition in MARKETS.items():
        try:
            status = trading_calendar.market_status(code)
            is_trading = status == "trading"
        except Exception:
            status = "unknown"
            is_trading = None
        sessions = [
            f"{item.start.strftime('%H:%M')}-{item.end.strftime('%H:%M')}"
            for item in trading_calendar.trading_sessions(code)
        ]
        markets.append(
            {
                "market": code.value,
                "name": definition.name,
                "timezone": definition.timezone,
                "status": status,
                "is_trading": is_trading,
                "sessions": sessions,
            }
        )
    summary = "；".join(
        f"{item['market']}({item['name']}): {item['status']}" for item in markets
    )
    return {
        "_summary": f"三地市场状态（observed_at={observed_at}）：{summary}",
        "observed_at": observed_at,
        "markets": markets,
    }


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
    return {
        "_summary": f"已获取 {market}:{symbol} 的基本面摘要。",
        "symbol": symbol,
        "market": market,
        "fundamentals": payload,
    }


async def get_monitoring_health(db: Session, args: dict) -> dict:
    limit = _bounded_int(args.get("limit"), "limit", 50, 1, 200)
    data = monitoring_health(db, limit=limit)
    scan_status = (data.get("scan") or {}).get("status", "unknown")
    return {
        "_summary": (
            f"监控健康：共 {data.get('total_rules', 0)} 条提醒规则，"
            f"扫描状态={scan_status}，投递统计={data.get('delivery_counts', {})}。"
        ),
        **data,
    }


async def get_notification_channels(db: Session, _args: dict) -> dict:
    rows = db.query(NotifyChannel).order_by(NotifyChannel.id.asc()).all()
    items = [
        {
            "id": row.id,
            "name": row.name,
            "type": row.type,
            "enabled": bool(row.enabled),
            "is_default": bool(row.is_default),
        }
        for row in rows
    ]
    enabled_count = sum(1 for item in items if item["enabled"])
    return {
        "_summary": f"已配置 {len(items)} 个通知渠道（其中 {enabled_count} 个已启用；不含密钥配置）。",
        "count": len(items),
        "items": items,
    }


def _report_market(row: AnalysisHistory) -> str | None:
    raw = row.raw_data if isinstance(row.raw_data, dict) else {}
    market = raw.get("market") or raw.get("stock_market")
    return str(market).upper() if market else None


async def list_analysis_reports(db: Session, args: dict) -> dict:
    symbol_arg = args.get("symbol")
    market_arg = args.get("market")
    symbol: str | None = None
    market: str | None = None
    if symbol_arg is not None and str(symbol_arg).strip():
        symbol, market = normalize_instrument(symbol_arg, market_arg, default_market="CN")
    elif market_arg is not None and str(market_arg).strip():
        market = _resolve_market(market_arg)

    agent_name = str(args.get("agent_name") or "").strip() or None
    since_days = _bounded_int(args.get("since_days"), "since_days", 30, 1, 365)
    limit = _bounded_int(args.get("limit"), "limit", 10, 1, 30)
    cutoff = (datetime.now(UTC).date() - timedelta(days=since_days)).isoformat()

    query = db.query(AnalysisHistory).filter(AnalysisHistory.analysis_date >= cutoff)
    if symbol:
        query = query.filter(AnalysisHistory.stock_symbol == symbol)
    if agent_name:
        query = query.filter(AnalysisHistory.agent_name == agent_name)
    rows = (
        query.order_by(
            AnalysisHistory.analysis_date.desc(),
            AnalysisHistory.updated_at.desc(),
            AnalysisHistory.id.desc(),
        )
        .limit(limit * 3)
        .all()
    )
    items = []
    for row in rows:
        row_market = _report_market(row)
        if market and row_market and row_market != market:
            continue
        content = str(row.content or "")
        items.append(
            {
                "id": row.id,
                "agent_name": row.agent_name,
                "symbol": row.stock_symbol,
                "market": row_market,
                "analysis_date": row.analysis_date,
                "title": row.title or "",
                "excerpt": content[:300],
                "content_length": len(content),
                "updated_at": _iso(row.updated_at),
            }
        )
        if len(items) >= limit:
            break
    return {
        "_summary": f"找到 {len(items)} 份已保存的分析报告（近 {since_days} 天）。",
        "count": len(items),
        "since_days": since_days,
        "items": items,
    }


async def get_analysis_report(db: Session, args: dict) -> dict:
    report_id = args.get("report_id")
    max_chars = _bounded_int(args.get("max_chars"), "max_chars", 8000, 200, 20000)

    row: AnalysisHistory | None = None
    if report_id is not None and report_id != "":
        rid = _positive_int(report_id, "report_id")
        row = db.query(AnalysisHistory).filter(AnalysisHistory.id == rid).first()
    else:
        symbol_arg = args.get("symbol")
        if not symbol_arg or not str(symbol_arg).strip():
            raise McpToolError("请提供 report_id 或 symbol")
        symbol, market = normalize_instrument(symbol_arg, args.get("market"), default_market="CN")
        agent_name = str(args.get("agent_name") or "").strip() or None
        query = db.query(AnalysisHistory).filter(AnalysisHistory.stock_symbol == symbol)
        if agent_name:
            query = query.filter(AnalysisHistory.agent_name == agent_name)
        candidates = (
            query.order_by(
                AnalysisHistory.analysis_date.desc(),
                AnalysisHistory.updated_at.desc(),
                AnalysisHistory.id.desc(),
            )
            .limit(10)
            .all()
        )
        for cand in candidates:
            cand_market = _report_market(cand)
            if cand_market is None or cand_market == market:
                row = cand
                break

    if row is None:
        raise McpToolError("未找到匹配的分析报告")
    full_text = str(row.content or "")
    content = full_text[:max_chars]
    truncated = len(full_text) > max_chars
    return {
        "_summary": (
            f"已读取报告 #{row.id}（{row.agent_name} / {row.stock_symbol} / {row.analysis_date}）"
            + ("，内容已截断。" if truncated else "。")
        ),
        "report": {
            "id": row.id,
            "agent_name": row.agent_name,
            "symbol": row.stock_symbol,
            "market": _report_market(row),
            "analysis_date": row.analysis_date,
            "title": row.title or "",
            "content": content,
            "content_length": len(full_text),
            "truncated": truncated,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        },
    }


async def list_accounts(db: Session, args: dict) -> dict:
    include_disabled = bool(args.get("include_disabled", False))
    query = db.query(Account)
    if not include_disabled:
        query = query.filter(Account.enabled == True)  # noqa: E712
    accounts = query.order_by(Account.id.asc()).all()
    items = [
        {
            "id": acc.id,
            "name": acc.name,
            "available_funds": float(acc.available_funds or 0),
            "enabled": bool(acc.enabled),
            "position_count": len(acc.positions or []),
            "updated_at": _iso(acc.updated_at),
        }
        for acc in accounts
    ]
    return {
        "_summary": f"共 {len(items)} 个实盘账户。",
        "count": len(items),
        "items": items,
    }


async def list_positions(db: Session, args: dict) -> dict:
    scope = str(args.get("scope") or "all").strip().lower()
    if scope not in {"live", "paper", "all"}:
        raise McpToolError("scope 仅支持 live、paper 或 all")
    account_id_raw = args.get("account_id")
    account_id = _positive_int(account_id_raw, "account_id") if account_id_raw not in (None, "") else None

    symbol_filter: str | None = None
    market_filter: str | None = None
    if args.get("symbol") is not None and str(args.get("symbol")).strip():
        symbol_filter, market_filter = normalize_instrument(
            args.get("symbol"), args.get("market"), default_market="CN"
        )
    elif args.get("market") is not None and str(args.get("market")).strip():
        market_filter = _resolve_market(args.get("market"))

    live_items: list[dict] = []
    if scope in {"live", "all"}:
        q = (
            db.query(Position, Stock, Account)
            .join(Stock, Position.stock_id == Stock.id)
            .join(Account, Position.account_id == Account.id)
            .order_by(Account.id.asc(), Stock.sort_order.asc(), Position.id.asc())
        )
        if account_id is not None:
            q = q.filter(Position.account_id == account_id)
        if market_filter:
            q = q.filter(Stock.market == market_filter)
        if symbol_filter:
            q = q.filter(Stock.symbol == symbol_filter)
        for pos, stock, acc in q.all():
            live_items.append(
                {
                    "position_id": pos.id,
                    "account_id": acc.id,
                    "account_name": acc.name,
                    "stock_id": stock.id,
                    "symbol": stock.symbol,
                    "name": stock.name,
                    "market": stock.market,
                    "asset_type": stock.asset_type or "stock",
                    "quantity": normalize_quantity(pos.quantity),
                    "cost_price": float(pos.cost_price),
                    "invested_amount": float(pos.invested_amount) if pos.invested_amount is not None else None,
                    "trading_style": pos.trading_style or "swing",
                    "updated_at": _iso(pos.updated_at),
                }
            )

    paper_items: list[dict] = []
    if scope in {"paper", "all"} and account_id is None:
        pq = db.query(PaperTradingPosition).filter(PaperTradingPosition.status == "open")
        if market_filter:
            pq = pq.filter(PaperTradingPosition.stock_market == market_filter)
        if symbol_filter:
            pq = pq.filter(PaperTradingPosition.stock_symbol == symbol_filter)
        for ppos in pq.order_by(PaperTradingPosition.id.asc()).all():
            paper_items.append(
                {
                    "paper_position_id": ppos.id,
                    "symbol": ppos.stock_symbol,
                    "name": ppos.stock_name or ppos.stock_symbol,
                    "market": ppos.stock_market,
                    "quantity": normalize_quantity(ppos.quantity),
                    "entry_price": float(ppos.entry_price),
                    "current_price": float(ppos.current_price) if ppos.current_price is not None else None,
                    "stop_loss": float(ppos.stop_loss) if ppos.stop_loss is not None else None,
                    "target_price": float(ppos.target_price) if ppos.target_price is not None else None,
                    "unrealized_pnl": float(ppos.unrealized_pnl) if ppos.unrealized_pnl is not None else None,
                    "opened_at": _iso(ppos.opened_at),
                }
            )

    return {
        "_summary": f"实盘持仓 {len(live_items)} 条，模拟盘持仓 {len(paper_items)} 条（scope={scope}）。",
        "scope": scope,
        "live_positions": live_items,
        "paper_positions": paper_items,
    }


async def list_price_alerts(db: Session, args: dict) -> dict:
    symbol: str | None = None
    market: str | None = None
    if args.get("symbol") is not None and str(args.get("symbol")).strip():
        symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    elif args.get("market") is not None and str(args.get("market")).strip():
        market = _resolve_market(args.get("market"))

    enabled_raw = args.get("enabled")
    if enabled_raw is not None and not isinstance(enabled_raw, bool):
        raise McpToolError("enabled 必须是布尔值")
    limit = _bounded_int(args.get("limit"), "limit", 20, 1, 50)
    rules = price_alert_service.list_alert_rules(
        db, symbol=symbol, market=market, enabled=enabled_raw, limit=limit
    )
    items = [price_alert_service.compact_alert_rule(rule) for rule in rules]
    return {
        "_summary": f"共找到 {len(items)} 条价格提醒规则。",
        "count": len(items),
        "items": items,
    }


# ──────────────── Write Tools (mcp:write) ────────────────


async def create_price_alert(db: Session, args: dict) -> dict:
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    condition_group = args.get("condition_group")
    if condition_group is None:
        direction = str(args.get("direction") or "").strip().lower()
        if direction not in {"above", "below"}:
            raise McpToolError("请提供 condition_group，或同时提供 direction (above/below) 和 target_price")
        target_price = _finite_number(args.get("target_price"), "target_price", allow_zero=False)
        condition_group = {
            "op": "and",
            "items": [
                {"type": "price", "op": ">=" if direction == "above" else "<=", "value": target_price}
            ],
        }
    elif args.get("direction") is not None or args.get("target_price") is not None:
        raise McpToolError("condition_group 不能与 direction/target_price 同时提供")

    stock = _ensure_stock(
        db,
        symbol=symbol,
        market=market,
        stock_name=args.get("stock_name"),
    )
    try:
        rule = price_alert_service.create_alert_rule(
            db,
            stock_id=stock.id,
            name=str(args.get("name") or "").strip(),
            enabled=bool(args.get("enabled", True)),
            condition_group=condition_group,
            market_hours_mode=str(args.get("market_hours_mode") or "trading_only"),
            cooldown_minutes=int(args.get("cooldown_minutes", 30))
            if not isinstance(args.get("cooldown_minutes", 30), bool)
            else -1,
            max_triggers_per_day=int(args.get("max_triggers_per_day", 3))
            if not isinstance(args.get("max_triggers_per_day", 3), bool)
            else -1,
            repeat_mode=str(args.get("repeat_mode") or "repeat"),
            expire_at=args.get("expire_at"),
            notify_channel_ids=args.get("notify_channel_ids"),
        )
    except (ValueError, LookupError) as exc:
        raise McpToolError(str(exc)) from exc
    data = price_alert_service.compact_alert_rule(rule)
    return {
        "_summary": f"已创建价格提醒 #{rule.id}（{market}:{symbol} - {rule.name}）。",
        "alert": data,
    }


async def update_price_alert(db: Session, args: dict) -> dict:
    rule_id = _positive_int(args.get("rule_id"), "rule_id")
    updates = {k: v for k, v in args.items() if k != "rule_id" and v is not None}
    try:
        rule = price_alert_service.update_alert_rule(db, rule_id, updates)
    except (ValueError, LookupError) as exc:
        raise McpToolError(str(exc)) from exc
    data = price_alert_service.compact_alert_rule(rule)
    return {
        "_summary": f"已更新价格提醒 #{rule.id}（{data['market']}:{data['symbol']}）。",
        "alert": data,
    }


async def delete_price_alert(db: Session, args: dict) -> dict:
    rule_id = _positive_int(args.get("rule_id"), "rule_id")
    try:
        price_alert_service.delete_alert_rule(db, rule_id)
    except LookupError as exc:
        raise McpToolError(str(exc)) from exc
    return {
        "_summary": f"已删除价格提醒 #{rule_id}。",
        "deleted_rule_id": rule_id,
    }


async def create_account(db: Session, args: dict) -> dict:
    name = str(args.get("name") or "").strip()
    if not name or len(name) > 80:
        raise McpToolError("账户名称不能为空且不超过 80 字")
    available_funds = _finite_number(args.get("available_funds", 0), "available_funds", allow_zero=True)
    enabled = args.get("enabled", True)
    if not isinstance(enabled, bool):
        raise McpToolError("enabled 必须是布尔值")

    existing = db.query(Account).filter(Account.name == name).first()
    if existing is not None:
        raise McpToolError(f"已存在同名账户: {name}")

    acc = Account(name=name, available_funds=available_funds, enabled=enabled)
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return {
        "_summary": f"已创建实盘账户 #{acc.id}（{acc.name}）。",
        "account": {
            "id": acc.id,
            "name": acc.name,
            "available_funds": float(acc.available_funds or 0),
            "enabled": bool(acc.enabled),
            "updated_at": _iso(acc.updated_at),
        },
    }


async def update_account(db: Session, args: dict) -> dict:
    account_id = _positive_int(args.get("account_id"), "account_id")
    acc = db.query(Account).filter(Account.id == account_id).first()
    if acc is None:
        raise McpToolError(f"账户 #{account_id} 不存在")
    changed = False
    if "name" in args and args["name"] is not None:
        new_name = str(args["name"]).strip()
        if not new_name or len(new_name) > 80:
            raise McpToolError("账户名称不能为空且不超过 80 字")
        dup = db.query(Account).filter(Account.name == new_name, Account.id != account_id).first()
        if dup is not None:
            raise McpToolError(f"已存在同名账户: {new_name}")
        acc.name = new_name
        changed = True
    if "available_funds" in args and args["available_funds"] is not None:
        acc.available_funds = _finite_number(args["available_funds"], "available_funds", allow_zero=True)
        changed = True
    if "enabled" in args and args["enabled"] is not None:
        if not isinstance(args["enabled"], bool):
            raise McpToolError("enabled 必须是布尔值")
        acc.enabled = args["enabled"]
        changed = True
    if not changed:
        raise McpToolError("至少提供一个要更新的字段（name / available_funds / enabled）")
    db.commit()
    db.refresh(acc)
    return {
        "_summary": f"已更新实盘账户 #{acc.id}（{acc.name}）。",
        "account": {
            "id": acc.id,
            "name": acc.name,
            "available_funds": float(acc.available_funds or 0),
            "enabled": bool(acc.enabled),
            "updated_at": _iso(acc.updated_at),
        },
    }


async def upsert_position(db: Session, args: dict) -> dict:
    account_id = _positive_int(args.get("account_id"), "account_id")
    acc = db.query(Account).filter(Account.id == account_id).first()
    if acc is None:
        raise McpToolError(f"账户 #{account_id} 不存在")
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    quantity = _normalize_quantity_checked(args.get("quantity"))
    cost_price = _finite_number(args.get("cost_price"), "cost_price", allow_zero=True)
    trading_style = _normalize_trading_style(args.get("trading_style"))
    invested_amount = (
        _finite_number(args["invested_amount"], "invested_amount", allow_zero=True)
        if args.get("invested_amount") not in (None, "")
        else None
    )

    stock = _ensure_stock(
        db,
        symbol=symbol,
        market=market,
        stock_name=args.get("stock_name"),
        asset_type=args.get("asset_type"),
    )
    pos = (
        db.query(Position)
        .filter(Position.account_id == acc.id, Position.stock_id == stock.id)
        .first()
    )
    action = "updated"
    if pos is None:
        action = "created"
        pos = Position(
            account_id=acc.id,
            stock_id=stock.id,
            quantity=quantity,
            cost_price=cost_price,
            trading_style=trading_style,
            invested_amount=invested_amount,
        )
        db.add(pos)
    else:
        pos.quantity = quantity
        pos.cost_price = cost_price
        pos.trading_style = trading_style
        if invested_amount is not None:
            pos.invested_amount = invested_amount
    db.commit()
    db.refresh(pos)
    return {
        "_summary": f"已{'新增' if action == 'created' else '更新'}实盘持仓 #{pos.id}（{acc.name} · {market}:{symbol} {normalize_quantity(pos.quantity)} 股 @ {pos.cost_price}）。",
        "action": action,
        "position": {
            "position_id": pos.id,
            "account_id": acc.id,
            "account_name": acc.name,
            "stock_id": stock.id,
            "symbol": stock.symbol,
            "name": stock.name,
            "market": stock.market,
            "quantity": normalize_quantity(pos.quantity),
            "cost_price": float(pos.cost_price),
            "invested_amount": float(pos.invested_amount) if pos.invested_amount is not None else None,
            "trading_style": pos.trading_style,
        },
    }


async def delete_position(db: Session, args: dict) -> dict:
    position_id = _positive_int(args.get("position_id"), "position_id")
    pos = db.query(Position).filter(Position.id == position_id).first()
    if pos is None:
        raise McpToolError(f"持仓 #{position_id} 不存在")
    db.delete(pos)
    db.commit()
    return {
        "_summary": f"已删除实盘持仓 #{position_id}。",
        "deleted_position_id": position_id,
    }


def _pick(row: dict, *keys: str):
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


async def import_positions(db: Session, args: dict) -> dict:
    rows = args.get("positions")
    if not isinstance(rows, list) or not rows:
        raise McpToolError("positions 必须是非空数组")
    if len(rows) > 500:
        raise McpToolError("单次最多导入 500 条持仓记录")

    dry_run = args.get("dry_run", True)
    if not isinstance(dry_run, bool):
        raise McpToolError("dry_run 必须是布尔值")

    default_account_id = (
        _positive_int(args["default_account_id"], "default_account_id")
        if args.get("default_account_id") not in (None, "")
        else None
    )
    default_account_name = str(args.get("default_account_name") or "").strip() or None
    create_missing_accounts = bool(args.get("create_missing_accounts", True))

    accounts_by_id = {acc.id: acc for acc in db.query(Account).all()}
    accounts_by_name = {acc.name: acc for acc in accounts_by_id.values()}
    if default_account_id is not None and default_account_id not in accounts_by_id:
        raise McpToolError(f"default_account_id #{default_account_id} 不存在")

    stocks_by_key = {(s.market, s.symbol): s for s in db.query(Stock).all()}
    existing_positions = {
        (p.account_id, p.stock_id): p for p in db.query(Position).all()
    }

    parsed_rows: list[dict] = []
    errors: list[dict] = []
    seen_keys: set[tuple[str, str, str]] = set()
    accounts_to_create: list[str] = []
    stocks_to_create: list[str] = []

    for idx, raw in enumerate(rows, start=1):
        if not isinstance(raw, dict):
            errors.append({"row": idx, "error": "行数据必须是对象"})
            continue
        try:
            symbol_val = _pick(raw, "symbol", "代码", "证券代码", "ticker")
            market_val = _pick(raw, "market", "市场")
            symbol, market = normalize_instrument(symbol_val, market_val, default_market="CN")
            quantity = _normalize_quantity_checked(_pick(raw, "quantity", "数量", "持仓", "持仓数量"))
            cost_price = _finite_number(
                _pick(raw, "cost_price", "成本价", "成本", "cost"),
                "cost_price",
                allow_zero=True,
            )
            stock_name = str(_pick(raw, "stock_name", "name", "名称", "证券名称") or "").strip() or None
            trading_style = _normalize_trading_style(_pick(raw, "trading_style", "风格", "style"))
            invested_raw = _pick(raw, "invested_amount", "投入金额")
            invested_amount = (
                _finite_number(invested_raw, "invested_amount", allow_zero=True)
                if invested_raw is not None
                else None
            )

            row_acc_id_raw = _pick(raw, "account_id")
            row_acc_name = str(_pick(raw, "account_name", "account", "账户", "券商") or "").strip() or None

            resolved_acc_id: int | None = None
            resolved_acc_name: str
            if row_acc_id_raw is not None:
                resolved_acc_id = _positive_int(row_acc_id_raw, "account_id")
                if resolved_acc_id not in accounts_by_id:
                    raise McpToolError(f"账户 #{resolved_acc_id} 不存在")
                resolved_acc_name = accounts_by_id[resolved_acc_id].name
            elif row_acc_name:
                if row_acc_name in accounts_by_name:
                    resolved_acc_id = accounts_by_name[row_acc_name].id
                    resolved_acc_name = row_acc_name
                elif create_missing_accounts:
                    resolved_acc_name = row_acc_name
                    if row_acc_name not in accounts_to_create:
                        accounts_to_create.append(row_acc_name)
                else:
                    raise McpToolError(f"账户不存在且未允许自动创建: {row_acc_name}")
            elif default_account_id is not None:
                resolved_acc_id = default_account_id
                resolved_acc_name = accounts_by_id[default_account_id].name
            elif default_account_name:
                if default_account_name in accounts_by_name:
                    resolved_acc_id = accounts_by_name[default_account_name].id
                    resolved_acc_name = default_account_name
                elif create_missing_accounts:
                    resolved_acc_name = default_account_name
                    if default_account_name not in accounts_to_create:
                        accounts_to_create.append(default_account_name)
                else:
                    raise McpToolError(f"默认账户不存在: {default_account_name}")
            elif len(accounts_by_id) == 1:
                only = next(iter(accounts_by_id.values()))
                resolved_acc_id = only.id
                resolved_acc_name = only.name
            else:
                raise McpToolError("缺少账户信息（请指定 account_name/account_id 或 default_account_name）")

            dedupe_key = (resolved_acc_name, market, symbol)
            if dedupe_key in seen_keys:
                raise McpToolError(f"批次内重复持仓: {resolved_acc_name} / {market}:{symbol}")
            seen_keys.add(dedupe_key)

            stock = stocks_by_key.get((market, symbol))
            if stock is None and f"{market}:{symbol}" not in stocks_to_create:
                stocks_to_create.append(f"{market}:{symbol}")

            existing = (
                existing_positions.get((resolved_acc_id, stock.id))
                if resolved_acc_id is not None and stock is not None
                else None
            )
            parsed_rows.append(
                {
                    "row": idx,
                    "action": "update" if existing is not None else "create",
                    "account_id": resolved_acc_id,
                    "account_name": resolved_acc_name,
                    "symbol": symbol,
                    "market": market,
                    "stock_name": stock_name or (stock.name if stock else symbol),
                    "quantity": normalize_quantity(quantity),
                    "cost_price": cost_price,
                    "trading_style": trading_style,
                    "invested_amount": invested_amount,
                    "previous_quantity": normalize_quantity(existing.quantity) if existing else None,
                    "previous_cost_price": float(existing.cost_price) if existing else None,
                }
            )
        except McpToolError as exc:
            errors.append({"row": idx, "error": str(exc)})

    to_create = sum(1 for item in parsed_rows if item["action"] == "create")
    to_update = sum(1 for item in parsed_rows if item["action"] == "update")

    if dry_run:
        return {
            "_summary": (
                f"批量导入预览（dry_run=true，未写入数据库）：待新增 {to_create} 条，待更新 {to_update} 条，"
                f"错误 {len(errors)} 条；未列出的现有持仓将保持不变。"
            ),
            "dry_run": True,
            "summary": {
                "total_rows": len(rows),
                "to_create": to_create,
                "to_update": to_update,
                "error_count": len(errors),
                "accounts_to_create": accounts_to_create,
                "stocks_to_create": stocks_to_create,
                "preserves_unspecified_holdings": True,
            },
            "items": parsed_rows,
            "errors": errors,
        }

    if errors:
        raise McpToolError(
            f"批量导入已中止（未写入任何数据）：存在 {len(errors)} 条校验错误，首条错误在第 {errors[0]['row']} 行：{errors[0]['error']}"
        )

    created_count = 0
    updated_count = 0
    try:
        for item in parsed_rows:
            acc = accounts_by_name.get(item["account_name"])
            if acc is None:
                acc = Account(name=item["account_name"], available_funds=0.0, enabled=True)
                db.add(acc)
                db.flush()
                accounts_by_name[acc.name] = acc
                accounts_by_id[acc.id] = acc

            stock = stocks_by_key.get((item["market"], item["symbol"]))
            if stock is None:
                stock = Stock(
                    symbol=item["symbol"],
                    name=item["stock_name"] or item["symbol"],
                    market=item["market"],
                    asset_type=infer_asset_type(item["stock_name"] or item["symbol"], None),
                    sort_order=len(stocks_by_key) + 1,
                )
                db.add(stock)
                db.flush()
                stocks_by_key[(stock.market, stock.symbol)] = stock

            pos = (
                db.query(Position)
                .filter(Position.account_id == acc.id, Position.stock_id == stock.id)
                .first()
            )
            if pos is None:
                pos = Position(
                    account_id=acc.id,
                    stock_id=stock.id,
                    quantity=float(item["quantity"]),
                    cost_price=float(item["cost_price"]),
                    trading_style=item["trading_style"],
                    invested_amount=item["invested_amount"],
                )
                db.add(pos)
                created_count += 1
            else:
                pos.quantity = float(item["quantity"])
                pos.cost_price = float(item["cost_price"])
                pos.trading_style = item["trading_style"]
                if item["invested_amount"] is not None:
                    pos.invested_amount = item["invested_amount"]
                updated_count += 1
        db.commit()
    except Exception as exc:
        db.rollback()
        raise McpToolError(f"批量导入事务失败，已回滚：{exc}") from exc

    return {
        "_summary": (
            f"批量导入已完成：新增 {created_count} 条，更新 {updated_count} 条，"
            "未列出的既有持仓保持不变。"
        ),
        "dry_run": False,
        "created": created_count,
        "updated": updated_count,
        "accounts_created": accounts_to_create,
        "stocks_created": stocks_to_create,
    }


# ──────────────── Tool Registration Metadata ────────────────


_READ_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_EXTERNAL_READ_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}
_WRITE_CREATE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
_WRITE_IDEMPOTENT_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_WRITE_DESTRUCTIVE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": False,
}

DOMAIN_READ_TOOLS = (
    (
        search_stocks,
        "按股票代码或名称搜索标的，返回精确的 (market, symbol, name, asset_type)。在不确定代码格式时优先调用。",
        {
            "query": {"type": "string", "description": "代码或名称关键词，如 茅台、00700、NVDA"},
            "market": {**_MARKET_PROP, "description": "可选市场过滤：CN/HK/US"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
        },
        ["query"],
        {"title": "Search Stocks", **_READ_ANNOTATIONS},
    ),
    (
        get_market_status,
        "查询 CN/HK/US 三地交易所当前交易日历状态（trading/closed/break 等）、时区与交易时段。解读行情前应优先核对。",
        {},
        [],
        {"title": "Get Market Status", **_READ_ANNOTATIONS},
    ),
    (
        get_stock_fundamentals,
        "查询个股基本面摘要（估值、财报关键指标等，覆盖范围取决于当前实例配置的数据源）。",
        {"symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}},
        ["symbol"],
        {"title": "Get Stock Fundamentals", **_EXTERNAL_READ_ANNOTATIONS},
    ),
    (
        get_monitoring_health,
        "只读查询价格提醒扫描心跳、规则健康状态、每日触发额度及各通道投递统计（不含密钥）。",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}},
        [],
        {"title": "Get Monitoring Health", **_READ_ANNOTATIONS},
    ),
    (
        get_notification_channels,
        "只读列出已配置的通知渠道 ID、名称、类型、启用与默认状态（绝不返回密钥或 Webhook 地址）。",
        {},
        [],
        {"title": "Get Notification Channels", **_READ_ANNOTATIONS},
    ),
    (
        list_analysis_reports,
        "按标的/市场/Agent 类型列出近期已保存的 AI 分析报告元数据与摘要（含 TradingAgents、盘前展望、盘后日报）。",
        {
            "symbol": {**_SYMBOL_PROP, "description": "可选标的过滤，如 600519 或 AAPL"},
            "market": {**_MARKET_PROP, "description": "可选市场过滤：CN/HK/US"},
            "agent_name": {"type": "string", "description": "可选 Agent 名称，如 tradingagents / daily_report / premarket_outlook"},
            "since_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30},
            "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10},
        },
        [],
        {"title": "List Analysis Reports", **_READ_ANNOTATIONS},
    ),
    (
        get_analysis_report,
        "按 report_id 或 symbol 读取一份已保存分析报告的正文（含日期、长度和截断标记，自动脱敏凭据片段）。",
        {
            "report_id": {"type": "integer", "minimum": 1, "description": "从 list_analysis_reports 获取的报告 ID"},
            "symbol": {**_SYMBOL_PROP, "description": "未提供 report_id 时按标的读取最新一份报告"},
            "market": {**_MARKET_PROP, "default": "CN"},
            "agent_name": {"type": "string", "description": "可选 Agent 过滤，如 tradingagents"},
            "max_chars": {"type": "integer", "minimum": 200, "maximum": 20000, "default": 8000},
        },
        [],
        {"title": "Get Analysis Report", **_READ_ANNOTATIONS},
    ),
    (
        list_accounts,
        "列出实盘交易账户列表（ID、名称、可用资金、启用状态、持仓条数）。",
        {"include_disabled": {"type": "boolean", "default": False}},
        [],
        {"title": "List Accounts", **_READ_ANNOTATIONS},
    ),
    (
        list_positions,
        "结构化列出实盘和/或模拟盘持仓（含账户、精确数量、成本价、交易风格或止损目标价）。",
        {
            "scope": {"type": "string", "enum": ["live", "paper", "all"], "default": "all"},
            "account_id": {"type": "integer", "minimum": 1, "description": "可选实盘账户 ID 过滤"},
            "market": {**_MARKET_PROP, "description": "可选市场过滤：CN/HK/US"},
            "symbol": {**_SYMBOL_PROP, "description": "可选标的过滤"},
        },
        [],
        {"title": "List Positions", **_READ_ANNOTATIONS},
    ),
    (
        list_price_alerts,
        "列出已配置的价格提醒规则（支持按标的、市场、启用状态过滤）。",
        {
            "symbol": {**_SYMBOL_PROP, "description": "可选标的过滤"},
            "market": {**_MARKET_PROP, "description": "可选市场过滤：CN/HK/US"},
            "enabled": {"type": "boolean", "description": "可选仅看启用或停用规则"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
        },
        [],
        {"title": "List Price Alerts", **_READ_ANNOTATIONS},
    ),
)

DOMAIN_WRITE_TOOLS = (
    (
        create_price_alert,
        "创建价格提醒规则（需 mcp:write）。支持简单参数 direction(above/below)+target_price 或完整 condition_group（AND/OR 组合）。",
        {
            "symbol": _SYMBOL_PROP,
            "market": {**_MARKET_PROP, "default": "CN"},
            "stock_name": {"type": "string", "description": "可选标的名称（标的尚未入库时使用）"},
            "name": {"type": "string", "description": "可选规则名称"},
            "direction": {"type": "string", "enum": ["above", "below"], "description": "简易价格触发方向（与 target_price 配合）"},
            "target_price": {"type": "number", "description": "简易目标价格（大于 0）"},
            "condition_group": {"type": "object", "description": "组合条件对象：{op: 'and'|'or', items: [{type, op, value}]}"},
            "enabled": {"type": "boolean", "default": True},
            "market_hours_mode": {"type": "string", "enum": ["trading_only", "always"], "default": "trading_only"},
            "cooldown_minutes": {"type": "integer", "minimum": 0, "default": 30},
            "max_triggers_per_day": {"type": "integer", "minimum": 0, "default": 3},
            "repeat_mode": {"type": "string", "enum": ["repeat", "once"], "default": "repeat"},
            "expire_at": {"type": "string", "description": "可选 ISO8601 带时区到期时间，如 2026-12-31T15:00:00+08:00"},
            "notify_channel_ids": {"type": "array", "items": {"type": "integer"}, "description": "可选渠道 ID 数组，留空走默认渠道"},
        },
        ["symbol"],
        {"title": "Create Price Alert", **_WRITE_CREATE_ANNOTATIONS},
    ),
    (
        update_price_alert,
        "修改已有价格提醒规则（需 mcp:write），支持启停、改阈值、组合条件、冷却、日上限、到期时间与通知渠道。",
        {
            "rule_id": {"type": "integer", "minimum": 1},
            "name": {"type": "string"},
            "enabled": {"type": "boolean"},
            "direction": {"type": "string", "enum": ["above", "below"]},
            "target_price": {"type": "number"},
            "condition_group": {"type": "object"},
            "market_hours_mode": {"type": "string", "enum": ["trading_only", "always"]},
            "cooldown_minutes": {"type": "integer", "minimum": 0},
            "max_triggers_per_day": {"type": "integer", "minimum": 0},
            "repeat_mode": {"type": "string", "enum": ["repeat", "once"]},
            "expire_at": {"type": "string"},
            "notify_channel_ids": {"type": "array", "items": {"type": "integer"}},
        },
        ["rule_id"],
        {"title": "Update Price Alert", **_WRITE_IDEMPOTENT_ANNOTATIONS},
    ),
    (
        delete_price_alert,
        "删除指定 ID 的价格提醒规则及其触发历史（需 mcp:write）。",
        {"rule_id": {"type": "integer", "minimum": 1}},
        ["rule_id"],
        {"title": "Delete Price Alert", **_WRITE_DESTRUCTIVE_ANNOTATIONS},
    ),
    (
        create_account,
        "新建一个实盘交易账户（需 mcp:write）。",
        {
            "name": {"type": "string", "description": "账户名称，如 招商证券 / IBKR"},
            "available_funds": {"type": "number", "minimum": 0, "default": 0},
            "enabled": {"type": "boolean", "default": True},
        },
        ["name"],
        {"title": "Create Account", **_WRITE_CREATE_ANNOTATIONS},
    ),
    (
        update_account,
        "更新实盘账户名称、可用资金或启用状态（需 mcp:write）。",
        {
            "account_id": {"type": "integer", "minimum": 1},
            "name": {"type": "string"},
            "available_funds": {"type": "number", "minimum": 0},
            "enabled": {"type": "boolean"},
        },
        ["account_id"],
        {"title": "Update Account", **_WRITE_IDEMPOTENT_ANNOTATIONS},
    ),
    (
        upsert_position,
        "新增或更新单条实盘持仓（需 mcp:write）。数量支持大于 0 且最多 8 位小数，港股代码自动补零。",
        {
            "account_id": {"type": "integer", "minimum": 1},
            "symbol": _SYMBOL_PROP,
            "market": {**_MARKET_PROP, "default": "CN"},
            "quantity": {"type": "number", "description": "持仓数量（正数，最多 8 位小数）"},
            "cost_price": {"type": "number", "minimum": 0, "description": "持仓成本价"},
            "stock_name": {"type": "string", "description": "可选标的名称"},
            "asset_type": {"type": "string", "enum": ["stock", "etf"]},
            "trading_style": {"type": "string", "enum": ["short", "swing", "long"], "default": "swing"},
            "invested_amount": {"type": "number", "minimum": 0},
        },
        ["account_id", "symbol", "quantity", "cost_price"],
        {"title": "Upsert Position", **_WRITE_IDEMPOTENT_ANNOTATIONS},
    ),
    (
        delete_position,
        "删除单条实盘持仓记录（需 mcp:write）。",
        {"position_id": {"type": "integer", "minimum": 1}},
        ["position_id"],
        {"title": "Delete Position", **_WRITE_DESTRUCTIVE_ANNOTATIONS},
    ),
    (
        import_positions,
        "批量导入实盘持仓（需 mcp:write），支持中英文字段名。默认 dry_run=true 仅做预览对比不写库；确认后再以 dry_run=false 事务落库，未列出的现有持仓默认保留。",
        {
            "positions": {
                "type": "array",
                "description": "持仓对象列表，每项支持 symbol/代码、market/市场、name/名称、quantity/数量、cost_price/成本价、account/账户、trading_style/风格",
                "items": {"type": "object"},
            },
            "default_account_id": {"type": "integer", "minimum": 1},
            "default_account_name": {"type": "string"},
            "create_missing_accounts": {"type": "boolean", "default": True},
            "dry_run": {"type": "boolean", "default": True, "description": "默认 true 仅预览；明确传 false 时执行事务写入"},
        },
        ["positions"],
        {"title": "Import Positions (Preview / Apply)", **_WRITE_IDEMPOTENT_ANNOTATIONS},
    ),
)
