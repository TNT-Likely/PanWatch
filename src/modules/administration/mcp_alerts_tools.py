"""PanWatch MCP tools for alerts."""

from __future__ import annotations

import math

from sqlalchemy.orm import Session

from src.modules.administration.mcp_common import (
    McpToolError,
    _fmt,
    _ok,
    _opt_str,
    parse_bool,
    positive_int,
    tool,
)
from src.platform.persistence.models import (
    PriceAlertRule,
    Stock,
)


def _normalize_instrument(symbol: str, market: str | None) -> tuple[str, str]:
    symbol = symbol.strip().upper()
    code, _, suffix = symbol.rpartition(".")
    inferred = {"SH": "CN", "SZ": "CN", "BJ": "CN", "HK": "HK", "US": "US"}.get(suffix)
    if inferred:
        symbol = code
    market = (market or inferred or "CN").upper()
    if market not in {"CN", "HK", "US"} or (inferred and market != inferred):
        raise McpToolError("标的与市场不匹配")
    if market == "HK" and symbol.isdigit():
        symbol = symbol.zfill(5)
    return symbol, market


def _find_stock(db: Session, market: str, symbol: str) -> Stock | None:
    symbols = [symbol]
    if market == "HK" and symbol.isdigit():
        bare = symbol.lstrip("0") or "0"
        symbols += [bare.zfill(width) for width in range(len(bare), len(symbol))]
    return (
        db.query(Stock)
        .filter(Stock.market == market, Stock.symbol.in_(symbols))
        .order_by((Stock.symbol == symbol).desc(), Stock.id)
        .first()
    )


def _alert_payload(rule: PriceAlertRule) -> dict:
    stock = rule.stock
    return {
        "id": rule.id,
        "stock_id": rule.stock_id,
        "symbol": stock.symbol if stock else "",
        "stock_name": stock.name if stock else "",
        "market": stock.market if stock else "",
        "name": rule.name,
        "enabled": bool(rule.enabled),
        "condition_group": rule.condition_group or {},
        "market_hours_mode": rule.market_hours_mode,
        "cooldown_minutes": rule.cooldown_minutes,
        "max_triggers_per_day": rule.max_triggers_per_day,
        "repeat_mode": rule.repeat_mode,
        "expire_at": _fmt(rule.expire_at),
        "notify_channel_ids": list(rule.notify_channel_ids or []),
        "last_trigger_at": _fmt(rule.last_trigger_at),
        "last_trigger_price": rule.last_trigger_price,
        "trigger_count_today": rule.trigger_count_today or 0,
        "updated_at": _fmt(rule.updated_at),
    }


def list_price_alerts(db: Session, args: dict) -> dict:
    from src.modules.market import price_alert_service

    symbol = _opt_str(args, "symbol", max_len=32)
    market = _opt_str(args, "market", max_len=8)
    if symbol:
        symbol, market = _normalize_instrument(symbol, market)
        stock = _find_stock(db, market, symbol)
        if stock is not None:
            symbol = stock.symbol
    enabled = None if args.get("enabled") is None else parse_bool(args.get("enabled"), True)
    rows = price_alert_service.list_alert_rules(db, symbol=symbol, market=market.upper() if market else None, enabled=enabled, limit=None)
    items = [_alert_payload(r) for r in rows]
    return _ok(f"价格提醒 {len(items)} 条，启用 {sum(1 for i in items if i['enabled'])} 条。", {"rules": items})


def _alert_stock_id(db: Session, args: dict) -> int:
    if args.get("stock_id") is not None:
        sid = positive_int(args.get("stock_id"), "stock_id")
        if db.query(Stock).filter(Stock.id == sid).first() is None:
            raise McpToolError(f"股票不存在: id={sid}")
        return sid
    symbol = _opt_str(args, "symbol", max_len=32)
    if not symbol:
        raise McpToolError("请提供 symbol（可带 market）或 stock_id")
    symbol, market = _normalize_instrument(symbol, _opt_str(args, "market", max_len=8))
    stock = _find_stock(db, market, symbol)
    if stock is None:
        raise McpToolError(f"{market}:{symbol} 不在自选里。价格提醒只能建在自选股上，请先在网页加入自选")
    return stock.id


def _price_condition(args: dict) -> dict | None:
    group = args.get("condition_group")
    direction = args.get("direction")
    target = args.get("target_price")
    if group is not None and (direction is not None or target is not None):
        raise McpToolError("condition_group 与 direction/target_price 只能二选一")
    if group is not None:
        if not isinstance(group, dict):
            raise McpToolError("condition_group 必须是对象")
        return group
    if direction is None and target is None:
        return None
    if direction not in {"above", "below"}:
        raise McpToolError("direction 只能是 above（涨到）或 below（跌到）")
    if isinstance(target, bool):
        raise McpToolError("target_price 必须是大于零的数字")
    try:
        price = float(target)
    except (TypeError, ValueError):
        raise McpToolError("target_price 必须是大于零的数字") from None
    if not math.isfinite(price) or price <= 0:
        raise McpToolError("target_price 必须大于零")
    return {"op": "and", "items": [{"type": "price", "op": ">=" if direction == "above" else "<=", "value": price}]}


_ALERT_FIELDS = ("name", "enabled", "market_hours_mode", "cooldown_minutes", "max_triggers_per_day", "repeat_mode", "expire_at", "notify_channel_ids")


def create_price_alert(db: Session, args: dict) -> dict:
    from src.modules.market import price_alert_service

    stock_id = _alert_stock_id(db, args)
    group = _price_condition(args)
    if group is None:
        raise McpToolError("请提供 direction + target_price，或 condition_group")
    kwargs = {k: args[k] for k in _ALERT_FIELDS if args.get(k) is not None}
    try:
        rule = price_alert_service.create_alert_rule(db, stock_id=stock_id, condition_group=group, **kwargs)
    except (LookupError, ValueError) as exc:
        db.rollback()
        raise McpToolError(str(exc)) from None
    return _ok(f"已创建价格提醒 {rule.name}（id={rule.id}）。", {"rule": _alert_payload(rule)})


def _get_rule_id(db: Session, args: dict) -> int:
    rid = positive_int(args.get("rule_id"), "rule_id")
    if db.query(PriceAlertRule).filter(PriceAlertRule.id == rid).first() is None:
        raise McpToolError(f"价格提醒不存在: id={rid}")
    return rid


def update_price_alert(db: Session, args: dict) -> dict:
    from src.modules.market import price_alert_service

    rid = _get_rule_id(db, args)
    updates = {k: args[k] for k in _ALERT_FIELDS if k in args and args[k] is not None}
    if args.get("expire_at", 0) is None:
        updates["expire_at"] = None
    if args.get("condition_group") is not None:
        updates["condition_group"] = args["condition_group"]
    for key in ("direction", "target_price"):
        if args.get(key) is not None:
            updates[key] = args[key]
    try:
        rule = price_alert_service.update_alert_rule(db, rid, updates)
    except (LookupError, ValueError) as exc:
        db.rollback()
        raise McpToolError(str(exc)) from None
    return _ok(f"已更新价格提醒 {rule.name}（id={rule.id}），今日触发计数已重置。", {"rule": _alert_payload(rule)})


def set_price_alert_enabled(db: Session, args: dict) -> dict:
    rid = _get_rule_id(db, args)
    if not isinstance(args.get("enabled"), bool):
        raise McpToolError("请提供 enabled=true 或 false")
    rule = db.query(PriceAlertRule).filter(PriceAlertRule.id == rid).first()
    rule.enabled = args["enabled"]
    db.commit()
    db.refresh(rule)
    return _ok(f"已{'启用' if rule.enabled else '停用'}价格提醒 {rule.name}（id={rule.id}）。", {"rule": _alert_payload(rule)})


def delete_price_alert(db: Session, args: dict) -> dict:
    from src.modules.market import price_alert_service

    rid = _get_rule_id(db, args)
    try:
        price_alert_service.delete_alert_rule(db, rid)
    except LookupError as exc:
        db.rollback()
        raise McpToolError(str(exc)) from None
    return _ok(f"已删除价格提醒 id={rid}（含命中记录）。", {"deleted_rule_id": rid})


_ID = {"type": "integer", "minimum": 1}


_CHANNEL_IDS = {"type": "array", "items": _ID}


_ALERT_PROPS = {
    "name": {"type": "string"},
    "enabled": {"type": "boolean"},
    "direction": {"type": "string", "enum": ["above", "below"], "description": "简单价格提醒：above 涨到、below 跌到"},
    "target_price": {"type": "number", "description": "与 direction 搭配"},
    "condition_group": {
        "type": "object",
        "description": "组合条件，与网页一致：{op: and|or, items: [{type: price|change_pct|turnover|volume|volume_ratio, op: >=|<=|>|<|==|between, value}]}",
    },
    "market_hours_mode": {"type": "string", "enum": ["trading_only", "always"]},
    "cooldown_minutes": {"type": "integer", "minimum": 0},
    "max_triggers_per_day": {"type": "integer", "minimum": 0},
    "repeat_mode": {"type": "string", "enum": ["repeat", "once"]},
    "expire_at": {"type": ["string", "null"], "description": "ISO 时间，必须带时区，如 2026-12-31T15:00:00+08:00；update 时传 null 清除"},
    "notify_channel_ids": {**_CHANNEL_IDS, "description": "提醒用的渠道 id（须已启用）；空数组用默认渠道"},
}


TOOLS = [
    tool(
        "list_price_alerts",
        "列出价格提醒规则。",
        {
            "symbol": {"type": "string"},
            "market": {"type": "string"},
            "enabled": {"type": "boolean"},
        },
    ),
    tool(
        "create_price_alert",
        "新建价格提醒（需 mcp:write）。标的必须已在自选里。简单用法传 direction + target_price。",
        {"symbol": {"type": "string"}, "market": {"type": "string"}, "stock_id": _ID, **_ALERT_PROPS},
    ),
    tool(
        "update_price_alert",
        "修改价格提醒（需 mcp:write）。只传要改的字段；修改后当日触发计数重置。",
        {"rule_id": _ID, **_ALERT_PROPS},
        ["rule_id"],
    ),
    tool(
        "set_price_alert_enabled",
        "启用或停用价格提醒（需 mcp:write）。",
        {"rule_id": _ID, "enabled": {"type": "boolean"}},
        ["rule_id", "enabled"],
    ),
    tool("delete_price_alert", "删除价格提醒及其命中记录（需 mcp:write）。", {"rule_id": _ID}, ["rule_id"]),
]

HANDLERS = {
    "list_price_alerts": list_price_alerts,
    "create_price_alert": create_price_alert,
    "update_price_alert": update_price_alert,
    "set_price_alert_enabled": set_price_alert_enabled,
    "delete_price_alert": delete_price_alert,
}
WRITE_TOOL_NAMES = HANDLERS.keys() - {'list_price_alerts'}
