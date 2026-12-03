"""MCP tools for live holdings and existing market-data reads.

The in-app assistant keeps its own read-only tool list. These tools are
exposed only by the MCP endpoint, which requires a Bearer PAT with the
``mcp:read`` scope; the tools in ``MCP_WRITE_TOOL_NAMES`` also require
``mcp:write``. They record holdings; they do not place orders.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import unicodedata

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.modules.portfolio.quantity import normalize_quantity, validate_position_quantity
from src.platform.marketdata.instruments import infer_asset_type
from src.platform.persistence.models import Account, PaperTradingAccount, PaperTradingPosition, Position, Stock

logger = logging.getLogger(__name__)

# Same default the paper-trading engine uses when an account has no allocation.
_PAPER_DEFAULT_ALLOCATIONS = {"CN": 0.5, "HK": 0.3, "US": 0.2}
_MARKETS = ("CN", "HK", "US")
_STYLES = {"short", "swing", "long"}
_STYLE_ALIASES = {"短线": "short", "波段": "swing", "长线": "long"}
_SYMBOL_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,31}")

# English keys plus column names commonly present on a 国泰海通 export.
_ROW_KEYS = {
    "symbol": ("symbol", "code", "证券代码", "股票代码", "代码"),
    "name": ("name", "证券名称", "股票名称", "名称"),
    "market": ("market", "市场", "交易市场", "交易所"),
    "cost_price": ("cost_price", "cost", "成本价", "参考成本价", "摊薄成本价", "成本"),
    "quantity": ("quantity", "qty", "持仓数量", "证券数量", "股份余额", "数量", "持仓"),
    "account": ("account", "account_name", "账户", "账户名称"),
    "invested_amount": ("invested_amount", "投入资金", "投入金额"),
    "trading_style": ("trading_style", "交易风格", "风格"),
}

_MARKET_ALIASES = {
    "CN": "CN",
    "A": "CN",
    "ASHARE": "CN",
    "A-SHARE": "CN",
    "SH": "CN",
    "SZ": "CN",
    "SSE": "CN",
    "SZSE": "CN",
    "BSE": "CN",
    "BJ": "CN",
    "沪": "CN",
    "深": "CN",
    "京": "CN",
    "沪A": "CN",
    "深A": "CN",
    "京A": "CN",
    "上海": "CN",
    "深圳": "CN",
    "北京": "CN",
    "沪市": "CN",
    "深市": "CN",
    "A股": "CN",
    "上海A股": "CN",
    "深圳A股": "CN",
    "上交所": "CN",
    "深交所": "CN",
    "北交所": "CN",
    "北京A股": "CN",
    "京市": "CN",
    "HK": "HK",
    "HKEX": "HK",
    "港股": "HK",
    "香港": "HK",
    "港": "HK",
    # 国泰海通等券商经港股通持有的港股，导出的交易市场写作港股通/沪港通/深港通。
    "港股通": "HK",
    "沪港通": "HK",
    "深港通": "HK",
    "港股通(沪)": "HK",
    "港股通(深)": "HK",
    "US": "US",
    "USA": "US",
    "NASDAQ": "US",
    "NYSE": "US",
    "AMEX": "US",
    "美股": "US",
    "美国": "US",
}
_SUFFIX_MARKET = {"SH": "CN", "SS": "CN", "SZ": "CN", "BJ": "CN", "HK": "HK", "US": "US"}


class McpToolError(Exception):
    """A caller-facing tool failure. The MCP layer marks these as tool errors."""


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


_ACCOUNT_KIND = {
    "type": "string",
    "enum": ["live", "paper"],
    "description": "live=实盘账户（accounts 表）；paper=模拟盘账户（单例，与实盘分开）",
}
_MARKET_PROP = {
    "type": "string",
    "description": "市场：CN/HK/US，或 沪A/深A/港股/美股 等别名。可从 600519.SH、00700.HK 推断",
}
_SYMBOL_PROP = {"type": "string", "description": "证券代码，如 600519、00700、AAPL，也可带 .SH/.SZ/.HK"}
_POSITION_ITEM = {
    "type": "object",
    "description": "一条持仓。字段可用英文，也可直接用券商导出列名（证券代码、证券名称、市场、成本价、持仓数量、账户）",
    "properties": {
        "symbol": _SYMBOL_PROP,
        "name": {"type": "string", "description": "证券名称。新建标的时必填"},
        "market": _MARKET_PROP,
        "cost_price": {"type": "number", "description": "成本价，非负"},
        "quantity": {"type": "number", "description": "持仓数量，最多 8 位小数的正数"},
        "account": {"type": "string", "description": "可选。该行所属实盘账户名；省略时用顶层 account"},
        "invested_amount": {"type": "number", "description": "可选投入金额"},
        "trading_style": {
            "type": "string",
            "enum": ["short", "swing", "long"],
            "description": "可选。short 短线 / swing 波段 / long 长线",
        },
    },
    "required": ["symbol", "cost_price", "quantity"],
}


MCP_TOOLS = [
    _tool(
        "list_accounts",
        "列出实盘账户和模拟盘账户。实盘 kind=live，模拟盘 kind=paper，二者不是同一张表。",
        {"kind": {"type": "string", "enum": ["all", "live", "paper"], "default": "all"}},
    ),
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
        "list_positions",
        "列出持仓。默认只返回实盘。kind=paper 只读返回模拟盘未平仓持仓；模拟盘持仓不能通过 MCP 修改。",
        {
            "kind": {**_ACCOUNT_KIND, "default": "live"},
            "account": {"type": "string"},
            "account_id": {"type": "integer"},
            "market": _MARKET_PROP,
            "symbol": _SYMBOL_PROP,
        },
    ),
    _tool(
        "create_position",
        "在实盘账户中新建一条持仓。同一账户内 market+symbol 已存在时拒绝，请改用 update_position 或 import_positions。不会下单。",
        {
            "account": {"type": "string", "description": "实盘账户名。不存在时需传 create_account=true 才会创建"},
            "account_id": {"type": "integer"},
            "create_account": {
                "type": "boolean",
                "default": False,
                "description": "账户不存在时是否创建。默认 false；批量导入请用 import_positions",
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
    _tool(
        "import_positions",
        "把持仓批量写入实盘账户。按账户 + 市场 + 代码幂等：已有则更新成本和数量，没有则创建。"
        "remove_missing 默认 false，不会删除本次未提交的持仓。不会登录券商，也不会下单。",
        {
            "account": {"type": "string", "description": "默认实盘账户名。行内 account 优先"},
            "account_id": {"type": "integer", "description": "默认实盘账户 id。与 account 同时给出时必须指向同一账户"},
            "create_account": {
                "type": "boolean",
                "default": True,
                "description": "账户不存在时是否按名称创建。默认 true",
            },
            "remove_missing": {
                "type": "boolean",
                "default": False,
                "description": "为 true 时，删除该账户中没有出现在本次 positions 里的持仓。默认 false",
            },
            "preview": {"type": "boolean", "default": False, "description": "预览导入结果，不保存任何更改"},
            "positions": {"type": "array", "items": _POSITION_ITEM},
        },
        ["positions"],
    ),
]

def _ok(summary: str, payload: dict) -> str:
    body = {key: value for key, value in payload.items() if key != "_summary"}
    return summary + "\n" + json.dumps(body, ensure_ascii=False, default=_json_default)


def _json_default(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"无法序列化 {type(value).__name__}")


def _bool(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise McpToolError("布尔参数必须是 true 或 false")


def _kind(value, default: str, *, allow_all: bool = False) -> str:
    if value is None or value == "":
        return default
    text = str(value).strip().lower()
    allowed = {"live", "paper", "all"} if allow_all else {"live", "paper"}
    if text not in allowed:
        raise McpToolError("kind 只能是 live 或 paper" + (" 或 all" if allow_all else ""))
    return text


def _clean_name(value, field: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 100:
        raise McpToolError(f"{field} 不能为空且不超过 100 字")
    return text


def _optional_name(value) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    return _clean_name(value, "name")


def _positive_int(value, field: str) -> int:
    if isinstance(value, bool):
        raise McpToolError(f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise McpToolError(f"{field} 必须是整数") from None
    if number <= 0:
        raise McpToolError(f"{field} 必须是正整数")
    return number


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


def _resolve_market(value: str | None) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    # NFKC 把全角“Ａ”“（沪）”折成半角，券商导出里两种写法都常见。
    text = unicodedata.normalize("NFKC", str(value)).strip().replace(" ", "")
    found = _MARKET_ALIASES.get(text.upper()) or _MARKET_ALIASES.get(text)
    if not found:
        raise McpToolError(f"不支持的市场: {value}")
    return found


def position_key(market: str, symbol: str) -> tuple[str, str]:
    """Identity used for upsert. HK numeric codes match with or without leading zeros."""
    if market == "HK" and str(symbol).isdigit():
        return market, str(symbol).zfill(5)
    return market, str(symbol)


def normalize_instrument(symbol: str, market: str | None) -> tuple[str, str]:
    """Return (symbol, market) using the same CN/HK/US codes as the rest of PanWatch."""
    raw = str(symbol or "").strip().upper().replace(" ", "")
    if not raw:
        raise McpToolError("symbol 不能为空")
    code, implied = raw, None
    for prefix in ("SH", "SZ", "BJ"):
        rest = raw[len(prefix):]
        if raw.startswith(prefix) and rest.isdigit() and len(rest) == 6:
            code, implied = rest, "CN"
            break
    else:
        if "." in raw:
            left, suffix = raw.rsplit(".", 1)
            if suffix in _SUFFIX_MARKET and left:
                code, implied = left, _SUFFIX_MARKET[suffix]
    explicit = _resolve_market(market)
    if explicit and implied and explicit != implied:
        raise McpToolError(f"symbol 与 market 不一致: {symbol} / {market}")
    resolved = explicit or implied
    if not resolved:
        raise McpToolError("market 不能为空，请使用 CN、HK 或 US")
    if resolved == "HK" and code.isdigit():
        code = code.zfill(5)
    if not _SYMBOL_RE.fullmatch(code):
        raise McpToolError(f"symbol 无效: {symbol}")
    return code, resolved


def _instrument_from_args(args: dict, *, default_market: str | None = None) -> tuple[str, str]:
    market = args.get("market")
    if market in (None, "") and default_market:
        market = default_market
    return normalize_instrument(args.get("symbol"), market)


def _row_get(row: dict, field: str):
    for key in _ROW_KEYS[field]:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def _refuse_paper_mutation(args: dict) -> None:
    if _kind(args.get("kind"), "live") == "paper":
        raise McpToolError("模拟盘持仓由模拟盘引擎管理。MCP 只读取模拟盘持仓，不创建、修改、删除，也不下单。")


def _accounts_named(db: Session, name: str) -> list[Account]:
    return db.query(Account).filter(Account.name == name).order_by(Account.id.asc()).all()


def _resolve_live_account(
    db: Session,
    *,
    name: str | None,
    account_id: int | None,
    create: bool,
) -> Account:
    if account_id is not None:
        account = db.get(Account, account_id)
        if account is None:
            raise McpToolError(f"账户不存在: id={account_id}")
        if name and account.name != name:
            raise McpToolError("account 与 account_id 不是同一个账户")
        return account
    if not name:
        raise McpToolError("请提供 account 或 account_id")
    rows = _accounts_named(db, name)
    if len(rows) > 1:
        raise McpToolError(f"账户名称不唯一: {name}")
    if len(rows) == 1:
        return rows[0]
    if not create:
        raise McpToolError(f"账户不存在: {name}")
    account = Account(name=name, available_funds=0, enabled=True)
    db.add(account)
    db.flush()
    return account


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


def _live_payload(account: Account) -> dict:
    return {
        "id": account.id,
        "kind": "live",
        "name": account.name,
        "available_funds": account.available_funds or 0,
        "enabled": bool(account.enabled),
    }


def _paper_payload(account: PaperTradingAccount) -> dict:
    allocations = account.market_allocations or dict(_PAPER_DEFAULT_ALLOCATIONS)
    return {
        "id": account.id,
        "kind": "paper",
        "name": "模拟盘",
        "enabled": bool(account.enabled),
        "initial_capital": account.initial_capital,
        "current_capital": account.current_capital,
        "market_allocations": allocations,
        "excluded_markets": account.excluded_markets or [],
    }


def _position_payload(position: Position) -> dict:
    stock = position.stock
    account = position.account
    return {
        "id": position.id,
        "kind": "live",
        "account_id": position.account_id,
        "account": account.name if account else None,
        "stock_id": position.stock_id,
        "symbol": stock.symbol if stock else None,
        "name": stock.name if stock else None,
        "market": stock.market if stock else None,
        "cost_price": position.cost_price,
        "quantity": normalize_quantity(position.quantity),
        "invested_amount": position.invested_amount,
        "trading_style": position.trading_style,
    }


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


def list_accounts(db: Session, args: dict) -> dict:
    kind = _kind(args.get("kind"), "all", allow_all=True)
    items: list[dict] = []
    if kind in ("all", "live"):
        accounts = db.query(Account).order_by(Account.id.asc()).all()
        items.extend(_live_payload(account) for account in accounts)
    if kind in ("all", "paper"):
        papers = db.query(PaperTradingAccount).order_by(PaperTradingAccount.id.asc()).all()
        items.extend(_paper_payload(account) for account in papers)
    return {"_summary": f"共 {len(items)} 个账户。", "accounts": items}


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


def _list_paper_positions(db: Session, args: dict) -> dict:
    query = db.query(PaperTradingPosition).filter(PaperTradingPosition.status == "open")
    symbol = None
    market = None
    if args.get("symbol"):
        symbol, market = _instrument_from_args(args)
    elif args.get("market"):
        market = _resolve_market(args.get("market"))
    if market:
        query = query.filter(PaperTradingPosition.stock_market == market)
    rows = query.order_by(PaperTradingPosition.id.asc()).all()
    if symbol:
        rows = [
            row for row in rows
            if position_key(row.stock_market, row.stock_symbol) == (market, symbol)
        ]
    items = [
        {
            "id": row.id,
            "kind": "paper",
            "symbol": row.stock_symbol,
            "name": row.stock_name,
            "market": row.stock_market,
            "quantity": row.quantity,
            "entry_price": row.entry_price,
            "status": row.status,
        }
        for row in rows
    ]
    return {"_summary": f"模拟盘未平仓 {len(items)} 条。MCP 不能修改这些持仓。", "positions": items}


def list_positions(db: Session, args: dict) -> dict:
    if _kind(args.get("kind"), "live") == "paper":
        return _list_paper_positions(db, args)
    query = db.query(Position)
    if args.get("account") or args.get("account_id"):
        account = _account_from_args(db, args, create=False)
        query = query.filter(Position.account_id == account.id)
    symbol = None
    market = None
    if args.get("symbol") or args.get("market"):
        if args.get("symbol"):
            symbol, market = _instrument_from_args(args)
        else:
            market = _resolve_market(args.get("market"))
    rows = query.order_by(Position.account_id.asc(), Position.id.asc()).all()
    items = []
    for position in rows:
        stock = position.stock
        if stock is None:
            continue
        if market and stock.market != market:
            continue
        if symbol and position_key(stock.market, stock.symbol) != (market, symbol):
            continue
        items.append(_position_payload(position))
    return {"_summary": f"实盘持仓 {len(items)} 条。", "positions": items}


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


def _parse_import_row(row: dict, index: int, default_name: str | None, default_id: int | None) -> dict:
    if not isinstance(row, dict):
        raise McpToolError(f"第 {index} 行不是对象")
    symbol, market = normalize_instrument(_row_get(row, "symbol"), _row_get(row, "market"))
    row_account = _row_get(row, "account")
    if row_account not in (None, ""):
        account_name = _clean_name(row_account, "account")
        account_id = None
    else:
        account_name = default_name
        account_id = default_id
    if not account_name and account_id is None:
        raise McpToolError(f"第 {index} 行缺少 account")
    invested = _row_get(row, "invested_amount")
    return {
        "account_name": account_name,
        "account_id": account_id,
        "symbol": symbol,
        "market": market,
        "name": _optional_name(_row_get(row, "name")),
        "cost_price": _parse_price(_row_get(row, "cost_price"), "cost_price"),
        "quantity": _parse_quantity(_row_get(row, "quantity")),
        "invested_amount": None if invested in (None, "") else _parse_price(invested, "invested_amount"),
        "trading_style": _parse_style(_row_get(row, "trading_style"), None),
    }


def import_positions(db: Session, args: dict) -> dict:
    _refuse_paper_mutation(args)
    rows = args.get("positions")
    if not isinstance(rows, list):
        raise McpToolError("positions 必须是数组")
    preview = _bool(args.get("preview"), False)
    remove_missing = _bool(args.get("remove_missing"), False)
    create_missing = _bool(args.get("create_account"), True)
    if remove_missing and not rows:
        raise McpToolError("remove_missing 为 true 时 positions 不能为空；逐条删除请使用 delete_position")
    default_name = args.get("account") or args.get("account_name")
    default_name = _clean_name(default_name, "account") if default_name not in (None, "") else None
    default_id = args.get("account_id")
    default_id = _positive_int(default_id, "account_id") if default_id not in (None, "") else None

    parsed = [
        _parse_import_row(row, index, default_name, default_id)
        for index, row in enumerate(rows, start=1)
    ]
    seen: set[tuple] = set()
    for item in parsed:
        identity = (item["account_id"], item["account_name"], item["market"], item["symbol"])
        if identity in seen:
            label = item["account_name"] or f"id={item['account_id']}"
            raise McpToolError(f"重复持仓: {label} {item['market']}:{item['symbol']}")
        seen.add(identity)
    if not parsed:
        return {
            "_summary": "没有可导入的持仓，未创建账户，也未删除任何持仓。",
            "preview": preview,
            "remove_missing": False,
            "accounts": [],
        }

    summaries = []
    try:
        # Resolve every (account_id, account name) reference first, then group
        # by the real account. The same account can be named by id at the top
        # level and by name in a row; grouping on the raw reference would treat
        # it as two batches, and remove_missing on one batch would delete the
        # rows the other batch just wrote.
        resolved: dict[tuple, Account] = {}
        for item in parsed:
            ref = (item["account_id"], item["account_name"])
            if ref not in resolved:
                resolved[ref] = _resolve_live_account(
                    db,
                    name=item["account_name"],
                    account_id=item["account_id"],
                    create=create_missing,
                )
        grouped: dict[int, list[dict]] = {}
        accounts: dict[int, Account] = {}
        for item in parsed:
            account = resolved[(item["account_id"], item["account_name"])]
            accounts[account.id] = account
            rows_for_account = grouped.setdefault(account.id, [])
            match = (item["market"], item["symbol"])
            if any((other["market"], other["symbol"]) == match for other in rows_for_account):
                raise McpToolError(f"重复持仓: {account.name} {match[0]}:{match[1]}")
            rows_for_account.append(item)
        for account_id, items in grouped.items():
            account = accounts[account_id]
            existing = _positions_by_key(db, account)
            desired = {(item["market"], item["symbol"]) for item in items}
            created = updated = deleted = 0
            results = []
            for item in items:
                match = (item["market"], item["symbol"])
                position = existing.get(match)
                creating = position is None
                if creating:
                    stock = _ensure_stock(
                        db, market=item["market"], symbol=item["symbol"], name=item["name"]
                    )
                    position = Position(
                        account_id=account.id,
                        stock_id=stock.id,
                        sort_order=_next_sort_order(db, account.id),
                    )
                    db.add(position)
                    created += 1
                else:
                    if item["name"] and position.stock is not None:
                        position.stock.name = item["name"]
                    updated += 1
                _apply_position_fields(
                    position,
                    cost_price=item["cost_price"],
                    quantity=item["quantity"],
                    invested=item["invested_amount"],
                    style=item["trading_style"],
                    creating=creating,
                )
                db.flush()
                payload = _position_payload(position)
                payload["action"] = "created" if creating else "updated"
                results.append(payload)
            if remove_missing:
                for match, position in existing.items():
                    if match not in desired:
                        db.delete(position)
                        deleted += 1
            summaries.append(
                {
                    "account_id": account.id,
                    "account": account.name,
                    "kind": "live",
                    "created": created,
                    "updated": updated,
                    "deleted": deleted,
                    "positions": results,
                }
            )
        if preview:
            db.rollback()
        else:
            db.commit()
    except McpToolError:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise McpToolError("持仓写入冲突，已回滚") from None

    created_total = sum(item["created"] for item in summaries)
    updated_total = sum(item["updated"] for item in summaries)
    deleted_total = sum(item["deleted"] for item in summaries)
    summary = (
        f"{'导入预览' if preview else '已导入实盘持仓'}：新增 {created_total}，更新 {updated_total}，删除 {deleted_total}。"
        + (" 未开启 remove_missing，未提交的持仓仍保留。" if not remove_missing else "")
    )
    return {"_summary": summary, "preview": preview, "remove_missing": remove_missing, "accounts": summaries}


MCP_WRITE_TOOL_NAMES = frozenset(
    {
        "create_account",
        "update_account",
        "create_position",
        "update_position",
        "delete_position",
        "import_positions",
    }
)

_HANDLERS = {
    "list_accounts": list_accounts,
    "create_account": create_account,
    "update_account": update_account,
    "list_positions": list_positions,
    "create_position": create_position,
    "update_position": update_position,
    "delete_position": delete_position,
    "import_positions": import_positions,
}


async def execute_mcp_tool(db: Session, name: str, arguments: dict) -> str:
    """Run one MCP extension tool and return the text content used by JSON-RPC."""
    handler = _HANDLERS.get(name)
    if handler is None:
        return f"未知工具: {name}"
    try:
        if not isinstance(arguments, dict):
            raise McpToolError("arguments 必须是对象")
        result = handler(db, arguments)
        if asyncio.iscoroutine(result):
            result = await result
        summary = result.get("_summary") or "完成。"
        return _ok(summary, result)
    except McpToolError as exc:
        db.rollback()
        return f"工具执行出错: {exc}"
    except Exception as exc:  # noqa: BLE001 — same user-facing contract as the read tools
        logger.warning("MCP 工具执行失败 %s", name)
        db.rollback()
        return "工具执行出错: 持仓操作失败"
