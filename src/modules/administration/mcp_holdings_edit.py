"""MCP tools for individual live accounts and positions."""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.modules.administration.mcp_holdings import (
    _ACCOUNT_KIND, _MARKET_PROP, _SYMBOL_PROP, McpToolError, _accounts_named,
    _clean_name, _instrument_from_args, _live_payload, _position_payload, _positive_int, _tool,
)
from src.modules.administration.mcp_holdings_write import (
    _apply_position_fields, _bool, _ensure_stock, _next_sort_order, _optional_name,
    _parse_price, _parse_quantity, _parse_style, _positions_by_key,
    _refuse_paper_mutation, _resolve_live_account,
)
from src.platform.persistence.models import Account, Position


def _account_from_args(db: Session, args: dict, *, create: bool) -> Account:
    _refuse_paper_mutation(args)
    name = args.get("account") or args.get("account_name")
    account_id = args.get("account_id")
    if name not in (None, ""):
        name = _clean_name(name, "account")
    else:
        name = None
    if account_id not in (None, ""):
        account_id = _positive_int(account_id, "account_id")
    else:
        account_id = None
    return _resolve_live_account(db, name=name, account_id=account_id, create=create)


def create_account(db: Session, args: dict) -> dict:
    _refuse_paper_mutation(args)
    name = _clean_name(args.get("name") or args.get("account"), "name")
    if _accounts_named(db, name):
        raise McpToolError(f"账户名称已存在: {name}")
    account = Account(
        name=name,
        available_funds=_parse_price(args.get("available_funds", 0), "available_funds"),
        enabled=_bool(args.get("enabled"), True),
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return {"_summary": f"已创建实盘账户「{account.name}」。", "created": True, **_live_payload(account)}


def update_account(db: Session, args: dict) -> dict:
    _refuse_paper_mutation(args)
    identifier = args.get("account") or args.get("account_name")
    new_name = args.get("name")
    if not args.get("account_id") and identifier in (None, ""):
        identifier = new_name
        new_name = None
    account = _account_from_args(
        db,
        {"account_id": args.get("account_id"), "account": identifier, "kind": "live"},
        create=False,
    )
    if new_name not in (None, ""):
        renamed = _clean_name(new_name, "name")
        if renamed != account.name and _accounts_named(db, renamed):
            raise McpToolError(f"账户名称已存在: {renamed}")
        account.name = renamed
    if "available_funds" in args and args["available_funds"] is not None:
        account.available_funds = _parse_price(args["available_funds"], "available_funds")
    if "enabled" in args and args["enabled"] is not None:
        account.enabled = _bool(args["enabled"], True)
    db.commit()
    db.refresh(account)
    return {"_summary": f"已更新实盘账户「{account.name}」。", **_live_payload(account)}


def _parsed_holding(args: dict, *, default_style: str | None) -> dict:
    symbol, market = _instrument_from_args(args)
    invested = args.get("invested_amount")
    return {
        "symbol": symbol,
        "market": market,
        "name": _optional_name(args.get("name")),
        "cost_price": _parse_price(args.get("cost_price"), "cost_price"),
        "quantity": _parse_quantity(args.get("quantity")),
        "invested_amount": None if invested in (None, "") else _parse_price(invested, "invested_amount"),
        "trading_style": _parse_style(args.get("trading_style"), default_style),
    }


def create_position(db: Session, args: dict) -> dict:
    account = _account_from_args(db, args, create=_bool(args.get("create_account"), False))
    holding = _parsed_holding(args, default_style="swing")
    existing = _positions_by_key(db, account)
    key = (holding["market"], holding["symbol"])
    if key in existing:
        raise McpToolError(f"账户 {account.name} 已有 {key[0]}:{key[1]} 的持仓，请更新而不是新建")
    stock = _ensure_stock(db, market=holding["market"], symbol=holding["symbol"], name=holding["name"])
    position = Position(account_id=account.id, stock_id=stock.id, sort_order=_next_sort_order(db, account.id))
    _apply_position_fields(
        position,
        cost_price=holding["cost_price"],
        quantity=holding["quantity"],
        invested=holding["invested_amount"],
        style=holding["trading_style"],
        creating=True,
    )
    db.add(position)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise McpToolError("持仓已存在或写入冲突，已回滚") from None
    db.refresh(position)
    payload = _position_payload(position)
    return {"_summary": f"已在实盘账户「{account.name}」创建 {payload['market']}:{payload['symbol']}。", "position": payload}


def _position_from_args(db: Session, args: dict) -> Position:
    _refuse_paper_mutation(args)
    if args.get("position_id") not in (None, "") or args.get("id") not in (None, ""):
        position_id = _positive_int(args.get("position_id", args.get("id")), "position_id")
        position = db.get(Position, position_id)
        if position is None:
            raise McpToolError(f"持仓不存在: id={position_id}")
        return position
    account = _account_from_args(db, args, create=False)
    symbol, market = _instrument_from_args(args)
    position = _positions_by_key(db, account).get((market, symbol))
    if position is None:
        raise McpToolError(f"持仓不存在: {account.name} {market}:{symbol}")
    return position


def update_position(db: Session, args: dict) -> dict:
    position = _position_from_args(db, args)
    changed = False
    if "name" in args and args["name"] is not None and position.stock is not None:
        position.stock.name = _clean_name(args["name"], "name")
        changed = True
    if "cost_price" in args and args["cost_price"] is not None:
        position.cost_price = _parse_price(args["cost_price"], "cost_price")
        changed = True
    if "quantity" in args and args["quantity"] is not None:
        position.quantity = _parse_quantity(args["quantity"])
        changed = True
    if "invested_amount" in args:
        raw = args["invested_amount"]
        position.invested_amount = None if raw in (None, "") else _parse_price(raw, "invested_amount")
        changed = True
    if "trading_style" in args and args["trading_style"] is not None:
        position.trading_style = _parse_style(args["trading_style"], None)
        changed = True
    if not changed:
        raise McpToolError("没有可更新的字段")
    db.commit()
    db.refresh(position)
    payload = _position_payload(position)
    return {"_summary": f"已更新实盘持仓 {payload['market']}:{payload['symbol']}。", "position": payload}


def delete_position(db: Session, args: dict) -> dict:
    position = _position_from_args(db, args)
    payload = _position_payload(position)
    db.delete(position)
    db.commit()
    return {"_summary": f"已删除实盘持仓 {payload['market']}:{payload['symbol']}。", "deleted": True, "position": payload}


TOOLS = [
    _tool(
        "create_account",
        "创建实盘账户。不会下单。",
        {
            "kind": {**_ACCOUNT_KIND, "default": "live"},
            "name": {"type": "string", "description": "实盘账户名称"},
            "available_funds": {"type": "number", "description": "实盘可用资金，默认 0"},
            "enabled": {"type": "boolean", "description": "是否启用，默认 true"},
        },
    ),
    _tool(
        "update_account",
        "更新实盘账户。实盘用 account_id 或 account 定位，name 用于改名。不会下单。",
        {
            "kind": {**_ACCOUNT_KIND, "default": "live"},
            "account_id": {"type": "integer", "description": "实盘账户 id"},
            "account": {"type": "string", "description": "实盘账户当前名称"},
            "name": {"type": "string", "description": "实盘账户新名称。单独传入时也可作为当前名称"},
            "available_funds": {"type": "number"},
            "enabled": {"type": "boolean"},
        },
    ),
    _tool(
        "create_position",
        "在实盘账户中新建一条持仓。同一账户内 market+symbol 已存在时拒绝，请改用 update_position。不会下单。",
        {
            "account": {"type": "string", "description": "实盘账户名。不存在时需传 create_account=true 才会创建"},
            "account_id": {"type": "integer"},
            "create_account": {
                "type": "boolean",
                "default": False,
                "description": "账户不存在时是否创建。默认 false",
            },
            "symbol": _SYMBOL_PROP,
            "name": {"type": "string"},
            "market": _MARKET_PROP,
            "cost_price": {"type": "number"},
            "quantity": {"type": "number"},
            "invested_amount": {"type": "number"},
            "trading_style": {"type": "string", "enum": ["short", "swing", "long"]},
        },
        ["symbol", "cost_price", "quantity"],
    ),
    _tool(
        "update_position",
        "更新实盘持仓的成本、数量或名称。用 position_id，或 account + market + symbol 定位。不会下单。",
        {
            "position_id": {"type": "integer"},
            "account": {"type": "string"},
            "account_id": {"type": "integer"},
            "symbol": _SYMBOL_PROP,
            "market": _MARKET_PROP,
            "name": {"type": "string"},
            "cost_price": {"type": "number"},
            "quantity": {"type": "number"},
            "invested_amount": {"type": "number"},
            "trading_style": {"type": "string", "enum": ["short", "swing", "long"]},
        },
    ),
    _tool(
        "delete_position",
        "删除一条实盘持仓。用 position_id，或 account + market + symbol 定位。不删除账户，也不触碰模拟盘。",
        {
            "position_id": {"type": "integer"},
            "account": {"type": "string"},
            "account_id": {"type": "integer"},
            "symbol": _SYMBOL_PROP,
            "market": _MARKET_PROP,
        },
    ),

]

HANDLERS = {
    "create_account": create_account,
    "update_account": update_account,
    "create_position": create_position,
    "update_position": update_position,
    "delete_position": delete_position,
}
