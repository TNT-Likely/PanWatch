"""Opt-in business write MCP tools (requires ``mcp:write`` alongside ``mcp:read``)."""

from __future__ import annotations

import math
from typing import Any

from sqlalchemy.orm import Session

from src.modules.administration.mcp_market_tools import (
    _MARKET_PROP,
    _SYMBOL_PROP,
    McpToolError,
    normalize_instrument, require_tool_market,
)
from src.modules.administration.mcp_read_tools import _iso, _positive_int, fetch_stock_catalog
from src.modules.market import price_alert_service
from src.modules.market.watchlist import add_stock
from src.modules.portfolio.quantity import normalize_quantity, validate_position_quantity
from src.platform.marketdata.instruments import infer_asset_type
from src.platform.persistence.models import (
    Account,
    Position,
    PriceAlertDelivery,
    PriceAlertHit,
    PriceAlertRule,
    Stock,
    StockAgent,
)

_STYLE_ALIASES = {"short": "short", "短线": "short", "swing": "swing", "波段": "swing", "long": "long", "长线": "long"}


def _finite(value: Any, field: str, *, allow_zero: bool = True) -> float:
    if isinstance(value, bool) or value in (None, ""):
        raise McpToolError(f"{field} 必须是数字")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise McpToolError(f"{field} 必须是数字") from exc
    if not math.isfinite(num) or num < 0 or (not allow_zero and num == 0):
        raise McpToolError(f"{field} 必须是{'非负' if allow_zero else '正'}有限数字")
    return num


def _style(value: Any, default: str = "swing") -> str:
    if value is None or not str(value).strip():
        return default
    raw = str(value).strip()
    found = _STYLE_ALIASES.get(raw.lower()) or _STYLE_ALIASES.get(raw)
    if not found:
        raise McpToolError("trading_style 仅支持 short/swing/long（或 短线/波段/长线）")
    return found


def _quantity(value: Any) -> float:
    if isinstance(value, bool) or value in (None, ""):
        raise McpToolError("quantity 必须是大于 0 的数字")
    try:
        return validate_position_quantity(value)
    except Exception as exc:
        raise McpToolError(str(exc)) from exc


def _ensure_stock(db: Session, *, symbol: str, market: str, stock_name: str | None = None, asset_type: str | None = None) -> Stock:
    stock = db.query(Stock).filter(Stock.market == market, Stock.symbol == symbol).first()
    if stock is not None:
        return stock
    name = str(stock_name or "").strip()
    if not name:
        try:
            for item in fetch_stock_catalog(symbol, market, 5) or []:
                if str(item.get("symbol") or "").upper() == symbol and str(item.get("market") or "").upper() == market and item.get("name"):
                    name = str(item["name"]).strip()
                    break
        except Exception:
            name = ""
    name = name or symbol
    created = add_stock(db, symbol=symbol, name=name, market=market, asset_type=infer_asset_type(name, asset_type))
    if created is not None:
        return created
    existing = db.query(Stock).filter(Stock.market == market, Stock.symbol == symbol).first()
    if existing is None:
        raise McpToolError(f"无法创建标的 {market}:{symbol}")
    return existing


def _nonneg_int_or_neg(value: Any, default: int) -> int:
    val = default if value is None else value
    return -1 if isinstance(val, bool) else int(val)


async def create_price_alert(db: Session, args: dict) -> dict:
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    require_tool_market(db, market)
    group = args.get("condition_group")
    if group is None:
        direction = str(args.get("direction") or "").strip().lower()
        if direction not in {"above", "below"}:
            raise McpToolError("请提供 condition_group，或同时提供 direction (above/below) 和 target_price")
        target = _finite(args.get("target_price"), "target_price", allow_zero=False)
        group = {"op": "and", "items": [{"type": "price", "op": ">=" if direction == "above" else "<=", "value": target}]}
    elif args.get("direction") is not None or args.get("target_price") is not None:
        raise McpToolError("condition_group 不能与 direction/target_price 同时提供")

    stock = _ensure_stock(db, symbol=symbol, market=market, stock_name=args.get("stock_name"))
    try:
        rule = price_alert_service.create_alert_rule(
            db, stock_id=stock.id, name=str(args.get("name") or "").strip(), enabled=bool(args.get("enabled", True)),
            condition_group=group, market_hours_mode=str(args.get("market_hours_mode") or "trading_only"),
            cooldown_minutes=_nonneg_int_or_neg(args.get("cooldown_minutes"), 30),
            max_triggers_per_day=_nonneg_int_or_neg(args.get("max_triggers_per_day"), 3),
            repeat_mode=str(args.get("repeat_mode") or "repeat"), expire_at=args.get("expire_at"),
            notify_channel_ids=args.get("notify_channel_ids"),
        )
    except (ValueError, LookupError) as exc:
        raise McpToolError(str(exc)) from exc
    data = price_alert_service.compact_alert_rule(rule)
    return {"_summary": f"已创建价格提醒 #{rule.id}（{market}:{symbol} - {rule.name}）。", "alert": data}


async def update_price_alert(db: Session, args: dict) -> dict:
    rule_id = _positive_int(args.get("rule_id"), "rule_id")
    updates = {k: v for k, v in args.items() if k != "rule_id" and v is not None}
    try:
        rule = price_alert_service.update_alert_rule(db, rule_id, updates)
    except (ValueError, LookupError) as exc:
        raise McpToolError(str(exc)) from exc
    data = price_alert_service.compact_alert_rule(rule)
    return {"_summary": f"已更新价格提醒 #{rule.id}（{data['market']}:{data['symbol']}）。", "alert": data}


async def delete_price_alert(db: Session, args: dict) -> dict:
    rule_id = _positive_int(args.get("rule_id"), "rule_id")
    try:
        price_alert_service.delete_alert_rule(db, rule_id)
    except LookupError as exc:
        raise McpToolError(str(exc)) from exc
    return {"_summary": f"已删除价格提醒 #{rule_id}。", "deleted_rule_id": rule_id}


async def create_account(db: Session, args: dict) -> dict:
    name = str(args.get("name") or "").strip()
    if not name or len(name) > 80:
        raise McpToolError("账户名称不能为空且不超过 80 字")
    funds = _finite(args.get("available_funds", 0), "available_funds")
    enabled = args.get("enabled", True)
    if not isinstance(enabled, bool):
        raise McpToolError("enabled 必须是布尔值")
    if db.query(Account).filter(Account.name == name).first() is not None:
        raise McpToolError(f"已存在同名账户: {name}")
    acc = Account(name=name, available_funds=funds, enabled=enabled)
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return {"_summary": f"已创建实盘账户 #{acc.id}（{acc.name}）。", "account": {"id": acc.id, "name": acc.name, "available_funds": float(acc.available_funds or 0), "enabled": bool(acc.enabled), "updated_at": _iso(acc.updated_at)}}


async def update_account(db: Session, args: dict) -> dict:
    account_id = _positive_int(args.get("account_id"), "account_id")
    acc = db.query(Account).filter(Account.id == account_id).first()
    if acc is None:
        raise McpToolError(f"账户 #{account_id} 不存在")
    changed = False
    if args.get("name") is not None:
        new_name = str(args["name"]).strip()
        if not new_name or len(new_name) > 80:
            raise McpToolError("账户名称不能为空且不超过 80 字")
        if db.query(Account).filter(Account.name == new_name, Account.id != account_id).first() is not None:
            raise McpToolError(f"已存在同名账户: {new_name}")
        acc.name, changed = new_name, True
    if args.get("available_funds") is not None:
        if acc.cash_currency != "CNY":
            raise McpToolError("外币账户余额请在 Web 中按账户币种修改。")
        acc.available_funds, changed = _finite(args["available_funds"], "available_funds"), True
    if args.get("enabled") is not None:
        if not isinstance(args["enabled"], bool):
            raise McpToolError("enabled 必须是布尔值")
        acc.enabled, changed = args["enabled"], True
    if not changed:
        raise McpToolError("至少提供一个要更新的字段（name / available_funds / enabled）")
    db.commit()
    db.refresh(acc)
    return {"_summary": f"已更新实盘账户 #{acc.id}（{acc.name}）。", "account": {"id": acc.id, "name": acc.name, "available_funds": float(acc.available_funds or 0), "enabled": bool(acc.enabled), "updated_at": _iso(acc.updated_at)}}


async def upsert_position(db: Session, args: dict) -> dict:
    acc = db.query(Account).filter(Account.id == _positive_int(args.get("account_id"), "account_id")).first()
    if acc is None:
        raise McpToolError("指定账户不存在")
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    require_tool_market(db, market)
    qty = _quantity(args.get("quantity"))
    cost = _finite(args.get("cost_price"), "cost_price")
    trading_style = _style(args.get("trading_style"))
    invested = _finite(args["invested_amount"], "invested_amount") if args.get("invested_amount") not in (None, "") else None
    stock = _ensure_stock(db, symbol=symbol, market=market, stock_name=args.get("stock_name"), asset_type=args.get("asset_type"))
    pos = db.query(Position).filter(Position.account_id == acc.id, Position.stock_id == stock.id).first()
    action = "updated"
    if pos is None:
        action = "created"
        pos = Position(account_id=acc.id, stock_id=stock.id, quantity=qty, cost_price=cost, trading_style=trading_style, invested_amount=invested)
        db.add(pos)
    else:
        pos.quantity, pos.cost_price, pos.trading_style = qty, cost, trading_style
        if invested is not None:
            pos.invested_amount = invested
    db.commit()
    db.refresh(pos)
    return {
        "_summary": f"已{'新增' if action == 'created' else '更新'}实盘持仓 #{pos.id}（{acc.name} · {market}:{symbol} {normalize_quantity(pos.quantity)} 股 @ {pos.cost_price}）。",
        "action": action,
        "position": {"position_id": pos.id, "account_id": acc.id, "account_name": acc.name, "stock_id": stock.id, "symbol": stock.symbol, "name": stock.name, "market": stock.market, "quantity": normalize_quantity(pos.quantity), "cost_price": float(pos.cost_price), "invested_amount": float(pos.invested_amount) if pos.invested_amount is not None else None, "trading_style": pos.trading_style},
    }


async def delete_position(db: Session, args: dict) -> dict:
    pos_id = _positive_int(args.get("position_id"), "position_id")
    pos = db.query(Position).filter(Position.id == pos_id).first()
    if pos is None:
        raise McpToolError(f"持仓 #{pos_id} 不存在")
    require_tool_market(db, pos.stock.market)
    db.delete(pos)
    db.commit()
    return {"_summary": f"已删除实盘持仓 #{pos_id}。", "deleted_position_id": pos_id}


def _pick(row: dict, *keys: str):
    return next((row[k] for k in keys if k in row and row[k] not in (None, "")), None)


async def import_positions(db: Session, args: dict) -> dict:
    rows = args.get("positions")
    if not isinstance(rows, list) or not rows:
        raise McpToolError("positions 必须是非空数组")
    if len(rows) > 500:
        raise McpToolError("单次最多导入 500 条持仓记录")
    dry_run = args.get("dry_run", True)
    if not isinstance(dry_run, bool):
        raise McpToolError("dry_run 必须是布尔值")

    def_acc_id = _positive_int(args["default_account_id"], "default_account_id") if args.get("default_account_id") not in (None, "") else None
    def_acc_name = str(args.get("default_account_name") or "").strip() or None
    auto_create_acc = bool(args.get("create_missing_accounts", True))

    acc_by_id = {a.id: a for a in db.query(Account).all()}
    acc_by_name = {a.name: a for a in acc_by_id.values()}
    if def_acc_id is not None and def_acc_id not in acc_by_id:
        raise McpToolError(f"default_account_id #{def_acc_id} 不存在")
    stocks_by_key = {(s.market, s.symbol): s for s in db.query(Stock).all()}
    existing_pos = {(p.account_id, p.stock_id): p for p in db.query(Position).all()}

    parsed, errors, seen, new_accs, new_stocks = [], [], set(), [], []
    for idx, raw in enumerate(rows, start=1):
        if not isinstance(raw, dict):
            errors.append({"row": idx, "error": "行数据必须是对象"})
            continue
        try:
            symbol, market = normalize_instrument(_pick(raw, "symbol", "代码", "证券代码", "ticker"), _pick(raw, "market", "市场"), default_market="CN")
            require_tool_market(db, market)
            qty = _quantity(_pick(raw, "quantity", "数量", "持仓", "持仓数量"))
            cost = _finite(_pick(raw, "cost_price", "成本价", "成本", "cost"), "cost_price")
            sname = str(_pick(raw, "stock_name", "name", "名称", "证券名称") or "").strip() or None
            trading_style = _style(_pick(raw, "trading_style", "风格", "style"))
            inv_raw = _pick(raw, "invested_amount", "投入金额")
            invested = _finite(inv_raw, "invested_amount") if inv_raw is not None else None

            row_acc_id = _pick(raw, "account_id")
            row_acc_name = str(_pick(raw, "account_name", "account", "账户", "券商") or "").strip() or None
            aid: int | None = None
            if row_acc_id is not None:
                aid = _positive_int(row_acc_id, "account_id")
                if aid not in acc_by_id:
                    raise McpToolError(f"账户 #{aid} 不存在")
                aname = acc_by_id[aid].name
            elif row_acc_name or def_acc_name:
                target_name = row_acc_name or def_acc_name
                if target_name in acc_by_name:
                    aid, aname = acc_by_name[target_name].id, target_name
                elif auto_create_acc:
                    aname = target_name
                    if target_name not in new_accs:
                        new_accs.append(target_name)
                else:
                    raise McpToolError(f"账户不存在且未允许自动创建: {target_name}")
            elif def_acc_id is not None:
                aid, aname = def_acc_id, acc_by_id[def_acc_id].name
            elif len(acc_by_id) == 1:
                only = next(iter(acc_by_id.values()))
                aid, aname = only.id, only.name
            else:
                raise McpToolError("缺少账户信息（请指定 account_name/account_id 或 default_account_name）")

            if (aname, market, symbol) in seen:
                raise McpToolError(f"批次内重复持仓: {aname} / {market}:{symbol}")
            seen.add((aname, market, symbol))
            stock = stocks_by_key.get((market, symbol))
            if stock is None and f"{market}:{symbol}" not in new_stocks:
                new_stocks.append(f"{market}:{symbol}")
            ex = existing_pos.get((aid, stock.id)) if aid is not None and stock is not None else None
            parsed.append({
                "row": idx, "action": "update" if ex else "create", "account_id": aid, "account_name": aname,
                "symbol": symbol, "market": market, "stock_name": sname or (stock.name if stock else symbol),
                "quantity": normalize_quantity(qty), "cost_price": cost, "trading_style": trading_style, "invested_amount": invested,
                "previous_quantity": normalize_quantity(ex.quantity) if ex else None,
                "previous_cost_price": float(ex.cost_price) if ex else None,
            })
        except McpToolError as exc:
            errors.append({"row": idx, "error": str(exc)})

    to_create = sum(1 for i in parsed if i["action"] == "create")
    to_update = sum(1 for i in parsed if i["action"] == "update")
    if dry_run:
        return {
            "_summary": f"批量导入预览（dry_run=true，未写入数据库）：待新增 {to_create} 条，待更新 {to_update} 条，错误 {len(errors)} 条；未列出的既有持仓保持不变。",
            "dry_run": True,
            "summary": {"total_rows": len(rows), "to_create": to_create, "to_update": to_update, "error_count": len(errors), "accounts_to_create": new_accs, "stocks_to_create": new_stocks, "preserves_unspecified_holdings": True},
            "items": parsed, "errors": errors,
        }
    if errors:
        raise McpToolError(f"批量导入已中止（未写入任何数据）：存在 {len(errors)} 条错误，首条在第 {errors[0]['row']} 行：{errors[0]['error']}")

    created_n = updated_n = 0
    try:
        for item in parsed:
            acc = acc_by_name.get(item["account_name"])
            if acc is None:
                acc = Account(name=item["account_name"], available_funds=0.0, enabled=True)
                db.add(acc)
                db.flush()
                acc_by_name[acc.name] = acc_by_id[acc.id] = acc
            stock = stocks_by_key.get((item["market"], item["symbol"]))
            if stock is None:
                stock = Stock(symbol=item["symbol"], name=item["stock_name"] or item["symbol"], market=item["market"], asset_type=infer_asset_type(item["stock_name"] or item["symbol"], None), sort_order=len(stocks_by_key) + 1)
                db.add(stock)
                db.flush()
                stocks_by_key[(stock.market, stock.symbol)] = stock
            pos = db.query(Position).filter(Position.account_id == acc.id, Position.stock_id == stock.id).first()
            if pos is None:
                db.add(Position(account_id=acc.id, stock_id=stock.id, quantity=float(item["quantity"]), cost_price=float(item["cost_price"]), trading_style=item["trading_style"], invested_amount=item["invested_amount"]))
                created_n += 1
            else:
                pos.quantity, pos.cost_price, pos.trading_style = float(item["quantity"]), float(item["cost_price"]), item["trading_style"]
                if item["invested_amount"] is not None:
                    pos.invested_amount = item["invested_amount"]
                updated_n += 1
        db.commit()
    except Exception as exc:
        db.rollback()
        raise McpToolError(f"批量导入事务失败，已回滚：{exc}") from exc
    return {"_summary": f"批量导入已完成：新增 {created_n} 条，更新 {updated_n} 条，未列出的既有持仓保持不变。", "dry_run": False, "created": created_n, "updated": updated_n, "accounts_created": new_accs, "stocks_created": new_stocks}


async def add_to_watchlist(db: Session, args: dict) -> dict:
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    require_tool_market(db, market)
    raw_asset = args.get("asset_type")
    if raw_asset is not None and str(raw_asset).strip().lower() not in {"stock", "etf"}:
        raise McpToolError("asset_type 仅支持 stock 或 etf")
    asset_type = str(raw_asset).strip().lower() if raw_asset is not None else None
    raw_name = str(args.get("name") or args.get("stock_name") or "").strip() or None

    existing = db.query(Stock).filter(Stock.market == market, Stock.symbol == symbol).first()
    if existing is not None:
        changed = False
        if raw_name and existing.name != raw_name:
            existing.name = raw_name
            changed = True
        if asset_type and existing.asset_type != asset_type:
            existing.asset_type = asset_type
            changed = True
        if changed:
            db.commit()
            db.refresh(existing)
        return {
            "_summary": f"标的 {market}:{symbol}（{existing.name}）已在自选股列表中。",
            "created": False,
            "stock": {"id": existing.id, "symbol": existing.symbol, "name": existing.name, "market": existing.market, "asset_type": existing.asset_type or "stock"},
        }

    stock = _ensure_stock(db, symbol=symbol, market=market, stock_name=raw_name, asset_type=asset_type)
    return {
        "_summary": f"已将 {market}:{symbol}（{stock.name}）加入自选股列表。",
        "created": True,
        "stock": {"id": stock.id, "symbol": stock.symbol, "name": stock.name, "market": stock.market, "asset_type": stock.asset_type or "stock"},
    }


async def remove_from_watchlist(db: Session, args: dict) -> dict:
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market="CN")
    require_tool_market(db, market)
    stock = db.query(Stock).filter(Stock.market == market, Stock.symbol == symbol).first()
    if stock is None:
        raise McpToolError(f"自选股中不存在 {market}:{symbol}")
    if db.query(Position.id).filter(Position.stock_id == stock.id).first() is not None:
        raise McpToolError(f"{market}:{symbol} 仍有真实持仓，请先清理持仓后再移出自选")

    rule_ids = [r[0] for r in db.query(PriceAlertRule.id).filter(PriceAlertRule.stock_id == stock.id).all()]
    hit_q = db.query(PriceAlertHit.id).filter(PriceAlertHit.stock_id == stock.id)
    if rule_ids:
        hit_ids = list({r[0] for r in hit_q.all()} | {r[0] for r in db.query(PriceAlertHit.id).filter(PriceAlertHit.rule_id.in_(rule_ids)).all()})
    else:
        hit_ids = [r[0] for r in hit_q.all()]
    if hit_ids:
        db.query(PriceAlertDelivery).filter(PriceAlertDelivery.hit_id.in_(hit_ids)).delete(synchronize_session=False)
        db.query(PriceAlertHit).filter(PriceAlertHit.id.in_(hit_ids)).delete(synchronize_session=False)
    if rule_ids:
        db.query(PriceAlertRule).filter(PriceAlertRule.id.in_(rule_ids)).delete(synchronize_session=False)
    db.query(StockAgent).filter(StockAgent.stock_id == stock.id).delete(synchronize_session=False)
    removed = {"id": stock.id, "symbol": stock.symbol, "name": stock.name, "market": stock.market}
    db.delete(stock)
    db.commit()
    return {"_summary": f"已将 {market}:{symbol}（{removed['name']}）移出自选股（同时清理关联提醒 {len(rule_ids)} 条）。", "removed": removed, "removed_alert_rules": len(rule_ids)}


_W_CREATE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
_W_IDEM = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_W_DEL = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}

DOMAIN_WRITE_TOOLS = (
    (add_to_watchlist, "将股票或 ETF 加入自选股列表（需 mcp:write，重复添加幂等返回）。", {"symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}, "name": {"type": "string"}, "asset_type": {"type": "string", "enum": ["stock", "etf"]}}, ["symbol"], {"title": "Add To Watchlist", **_W_IDEM}),
    (remove_from_watchlist, "将无实盘持仓的标的移出自选股列表并清理关联提醒（需 mcp:write）。", {"symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}}, ["symbol"], {"title": "Remove From Watchlist", **_W_DEL}),
    (create_price_alert, "创建价格提醒规则（需 mcp:write），支持 direction+target_price 或完整 condition_group。", {"symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}, "stock_name": {"type": "string"}, "name": {"type": "string"}, "direction": {"type": "string", "enum": ["above", "below"]}, "target_price": {"type": "number"}, "condition_group": {"type": "object"}, "enabled": {"type": "boolean", "default": True}, "market_hours_mode": {"type": "string", "enum": ["trading_only", "always"], "default": "trading_only"}, "cooldown_minutes": {"type": "integer", "minimum": 0, "default": 30}, "max_triggers_per_day": {"type": "integer", "minimum": 0, "default": 3}, "repeat_mode": {"type": "string", "enum": ["repeat", "once"], "default": "repeat"}, "expire_at": {"type": "string"}, "notify_channel_ids": {"type": "array", "items": {"type": "integer"}}}, ["symbol"], {"title": "Create Price Alert", **_W_CREATE}),
    (update_price_alert, "修改已有价格提醒规则（需 mcp:write）。", {"rule_id": {"type": "integer", "minimum": 1}, "name": {"type": "string"}, "enabled": {"type": "boolean"}, "direction": {"type": "string", "enum": ["above", "below"]}, "target_price": {"type": "number"}, "condition_group": {"type": "object"}, "market_hours_mode": {"type": "string", "enum": ["trading_only", "always"]}, "cooldown_minutes": {"type": "integer", "minimum": 0}, "max_triggers_per_day": {"type": "integer", "minimum": 0}, "repeat_mode": {"type": "string", "enum": ["repeat", "once"]}, "expire_at": {"type": "string"}, "notify_channel_ids": {"type": "array", "items": {"type": "integer"}}}, ["rule_id"], {"title": "Update Price Alert", **_W_IDEM}),
    (delete_price_alert, "删除指定价格提醒规则及触发历史（需 mcp:write）。", {"rule_id": {"type": "integer", "minimum": 1}}, ["rule_id"], {"title": "Delete Price Alert", **_W_DEL}),
    (create_account, "新建实盘交易账户（需 mcp:write）。", {"name": {"type": "string"}, "available_funds": {"type": "number", "minimum": 0, "default": 0}, "enabled": {"type": "boolean", "default": True}}, ["name"], {"title": "Create Account", **_W_CREATE}),
    (update_account, "更新实盘账户名称、可用资金或启用状态（需 mcp:write）。", {"account_id": {"type": "integer", "minimum": 1}, "name": {"type": "string"}, "available_funds": {"type": "number", "minimum": 0}, "enabled": {"type": "boolean"}}, ["account_id"], {"title": "Update Account", **_W_IDEM}),
    (upsert_position, "新增或更新单条实盘持仓（需 mcp:write），数量支持正数且最多 8 位小数。", {"account_id": {"type": "integer", "minimum": 1}, "symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}, "quantity": {"type": "number"}, "cost_price": {"type": "number", "minimum": 0}, "stock_name": {"type": "string"}, "asset_type": {"type": "string", "enum": ["stock", "etf"]}, "trading_style": {"type": "string", "enum": ["short", "swing", "long"], "default": "swing"}, "invested_amount": {"type": "number", "minimum": 0}}, ["account_id", "symbol", "quantity", "cost_price"], {"title": "Upsert Position", **_W_IDEM}),
    (delete_position, "删除单条实盘持仓记录（需 mcp:write）。", {"position_id": {"type": "integer", "minimum": 1}}, ["position_id"], {"title": "Delete Position", **_W_DEL}),
    (import_positions, "批量导入实盘持仓（需 mcp:write），默认 dry_run=true 预览，确认后 dry_run=false 事务落库，保留未列出持仓。", {"positions": {"type": "array", "items": {"type": "object"}}, "default_account_id": {"type": "integer", "minimum": 1}, "default_account_name": {"type": "string"}, "create_missing_accounts": {"type": "boolean", "default": True}, "dry_run": {"type": "boolean", "default": True}}, ["positions"], {"title": "Import Positions", **_W_IDEM}),
)
