"""Persistence and validation shared by MCP live holdings writers."""

import math

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.modules.administration.mcp_holdings import McpToolError, _clean_name, _find_live_account, _kind, position_key
from src.modules.portfolio.quantity import validate_position_quantity
from src.platform.marketdata.instruments import infer_asset_type
from src.platform.persistence.models import Account, Position, Stock


_STYLES = {"short", "swing", "long"}
_STYLE_ALIASES = {"短线": "short", "波段": "swing", "长线": "long"}


def _bool(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise McpToolError("布尔参数必须是 true 或 false")


def _optional_name(value) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    return _clean_name(value, "name")


def _parse_price(value, field: str) -> float:
    if isinstance(value, bool) or value is None:
        raise McpToolError(f"{field} 必须是非负数字")
    if isinstance(value, str):
        value = (
            value.strip()
            .replace(",", "")
            .replace("，", "")
            .replace("¥", "")
            .replace("￥", "")
            .replace("$", "")
            .replace(" ", "")
        )
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise McpToolError(f"{field} 必须是非负数字") from None
    if number < 0 or not math.isfinite(number):
        raise McpToolError(f"{field} 必须是非负数字")
    return number


def _parse_quantity(value) -> float:
    if isinstance(value, bool):
        raise McpToolError("quantity 必须是数字")
    if isinstance(value, str):
        value = value.strip().replace(",", "").replace("，", "").removesuffix("股").strip()
    try:
        return validate_position_quantity(value)
    except ValueError as exc:
        raise McpToolError(f"quantity: {exc}") from None


def _parse_style(value, default: str | None) -> str | None:
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip()
    text = _STYLE_ALIASES.get(text, text.lower())
    if text not in _STYLES:
        raise McpToolError("trading_style 只能是 short、swing 或 long")
    return text


def _refuse_paper_mutation(args: dict) -> None:
    if _kind(args.get("kind"), "live") == "paper":
        raise McpToolError("模拟盘持仓由模拟盘引擎管理。MCP 只读取模拟盘持仓，不创建、修改、删除，也不下单。")


def _resolve_live_account(db: Session, *, name: str | None, account_id: int | None, create: bool) -> Account:
    account = _find_live_account(db, name=name, account_id=account_id)
    if account is not None:
        return account
    if not create:
        raise McpToolError(f"账户不存在: {name}")
    account = Account(name=name, available_funds=0, enabled=True)
    db.add(account)
    db.flush()
    return account


def _positions_by_key(db: Session, account: Account) -> dict[tuple[str, str], Position]:
    rows = (
        db.query(Position)
        .filter(Position.account_id == account.id)
        .order_by(Position.id.asc())
        .all()
    )
    found: dict[tuple[str, str], Position] = {}
    for position in rows:
        stock = position.stock
        if stock is None:
            continue
        key = position_key(stock.market, stock.symbol)
        if key in found:
            raise McpToolError(f"账户 {account.name} 存在重复持仓 {key[0]}:{key[1]}，请先合并后再导入")
        found[key] = position
    return found


def _find_stock(db: Session, market: str, symbol: str) -> Stock | None:
    """Find the watchlist row for an instrument.

    HK codes may already be stored without leading zeros (700) by older
    imports or manual entry. Match them by position_key so an import of 00700
    reuses that row instead of adding a second 腾讯控股 to the watchlist.
    """
    if market == "HK" and symbol.isdigit():
        target = position_key(market, symbol)
        rows = db.query(Stock).filter(Stock.market == market).order_by(Stock.id.asc()).all()
        return next((row for row in rows if position_key(row.market, row.symbol) == target), None)
    return (
        db.query(Stock)
        .filter(Stock.market == market, Stock.symbol == symbol)
        .order_by(Stock.id.asc())
        .first()
    )


def _ensure_stock(db: Session, *, market: str, symbol: str, name: str | None) -> Stock:
    stock = _find_stock(db, market, symbol)
    if stock is None:
        if not name:
            raise McpToolError(f"新建持仓需要 name: {market}:{symbol}")
        # Append to the end of the watchlist, the same order add_stock uses.
        last = db.query(func.max(Stock.sort_order)).scalar() or 0
        stock = Stock(
            symbol=symbol,
            name=name,
            market=market,
            asset_type=infer_asset_type(name, None),
            sort_order=int(last) + 1,
        )
        db.add(stock)
        db.flush()
        return stock
    if name:
        stock.name = name
    return stock


def _next_sort_order(db: Session, account_id: int) -> int:
    current = db.query(func.max(Position.sort_order)).filter(Position.account_id == account_id).scalar() or 0
    return int(current) + 1


def _apply_position_fields(position: Position, *, cost_price: float, quantity: float, invested, style: str | None, creating: bool) -> None:
    position.cost_price = cost_price
    position.quantity = quantity
    if invested is not None or creating:
        position.invested_amount = invested
    if style or creating:
        position.trading_style = style or "swing"
