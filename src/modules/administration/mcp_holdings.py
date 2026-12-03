"""Shared MCP holdings schemas and read-side helpers."""

from __future__ import annotations

import re
import unicodedata

from sqlalchemy.orm import Session

from src.modules.portfolio.quantity import normalize_quantity
from src.platform.persistence.models import Account, Position

_SYMBOL_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,31}")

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


def _accounts_named(db: Session, name: str) -> list[Account]:
    return db.query(Account).filter(Account.name == name).order_by(Account.id.asc()).all()


def _find_live_account(
    db: Session,
    *,
    name: str | None,
    account_id: int | None,
) -> Account | None:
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
    return None


def _live_payload(account: Account) -> dict:
    return {
        "id": account.id,
        "kind": "live",
        "name": account.name,
        "available_funds": account.available_funds or 0,
        "enabled": bool(account.enabled),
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
