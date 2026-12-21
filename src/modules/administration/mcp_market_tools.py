"""Read-only MCP access to existing market-data clients."""

import asyncio
import re
import unicodedata
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, time

from sqlalchemy.orm import Session

from src.platform.markets.registry import get_registry
from src.platform.markets.scope import MarketScopeError, active_scope, require_enabled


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


_MARKET_PROP = {
    "type": "string",
    "description": "市场：CN/HK/US，或 沪A/深A/港股/美股 等别名。可从 600519.SH、00700.HK 推断",
}
_SYMBOL_PROP = {"type": "string", "description": "证券代码，如 600519、00700、AAPL，也可带 .SH/.SZ/.HK"}

def _bounded_int(value, field: str, default: int, low: int, high: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise McpToolError(f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise McpToolError(f"{field} 必须是整数") from None
    if number < low or number > high:
        raise McpToolError(f"{field} 必须在 {low} 到 {high} 之间")
    return number


def _resolve_market(value: str | None) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    # NFKC 把全角“Ａ”“（沪）”折成半角，券商导出里两种写法都常见。
    text = unicodedata.normalize("NFKC", str(value)).strip().replace(" ", "")
    definition = get_registry().resolve_alias(text)
    found = _MARKET_ALIASES.get(text.upper()) or _MARKET_ALIASES.get(text) or (definition.id if definition else None)
    if not found:
        raise McpToolError(f"不支持的市场: {value}")
    return found


def normalize_instrument(
    symbol: str, market: str | None, *, default_market: str | None = None
) -> tuple[str, str]:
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
    resolved = explicit or implied or default_market
    if not resolved:
        raise McpToolError("market 不能为空，请使用 CN、HK 或 US")
    if resolved == "HK" and code.isdigit():
        code = code.zfill(5)
    if not _SYMBOL_RE.fullmatch(code):
        raise McpToolError(f"symbol 无效: {symbol}")
    return code, resolved


def require_tool_market(db: Session, market: str) -> None:
    try:
        require_enabled(active_scope(db), market)
    except MarketScopeError as exc:
        raise McpToolError(str(exc)) from exc


def _instrument_from_args(db: Session, args: dict, *, default_market: str | None = None) -> tuple[str, str]:
    symbol, market = normalize_instrument(args.get("symbol"), args.get("market"), default_market=default_market)
    require_tool_market(db, market)
    return symbol, market


def fetch_capital_flow(symbol: str, market: str):
    """Call the product capital-flow client. Tests patch this function."""
    from src.platform.marketdata.marketdata_client import get_market_data

    return get_market_data().capital_flow(symbol, market=market)


def fetch_stock_news(symbol: str, since_hours: int):
    """Call the same news aggregator the in-app assistant uses."""
    from src.platform.marketdata.marketdata_client import md_news

    return md_news([symbol], since_hours=since_hours, names=None)


def fetch_announcements(symbol: str, market: str, since_days: int):
    """Call the product CN announcement/event source."""
    from src.platform.marketdata.marketdata_client import get_market_data

    return get_market_data().events([symbol], market=market, since_days=since_days)


def fetch_klines(symbol: str, market: str, days: int, min_count: int = 1):
    """Call the product daily-kline engine. Returns (bars, vendor). Tests patch this function."""
    from src.platform.marketdata.marketdata_client import get_market_data

    return get_market_data().klines_with_vendor(symbol, market=market, days=days, min_count=min_count)


def _session_close(market: str, day: date) -> time | None:
    """Close time of the day's last session. Published early closes (half days) are honored."""
    from src.platform.marketdata.models import MARKETS
    from src.platform.scheduling.trading_calendar import trading_sessions

    sessions = trading_sessions(market, day)
    if sessions:
        return sessions[-1].end
    # 休市或该年交易所日历尚未发布:退回常规收盘时间
    return max((s.end for s in MARKETS[market].sessions), default=None)


def _market_now(market: str, now: datetime | None = None):
    """Current time in the market's own timezone, plus the close time of today's last session."""
    from src.platform.marketdata.models import MARKETS

    now = now or datetime.now(MARKETS[market].get_tz())
    return now, _session_close(market, now.date())


def _bar_completed(bar_date: str, now, close) -> bool:
    """A daily bar is final once its date is before today, or today after the last session ends."""
    today = now.date().isoformat()
    day = str(bar_date)[:10]
    if day < today:
        return True
    if day > today:
        return False
    return close is not None and now.time() >= close


def fetch_northbound():
    """Call the product northbound snapshot. It is market-level, not per symbol."""
    from src.platform.marketdata.marketdata_client import get_market_data

    return get_market_data().northbound(market="CN")


def _published(value) -> str | None:
    if value is None or value == "":
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _flow_payload(item) -> dict:
    data = asdict(item) if is_dataclass(item) else {
        "symbol": getattr(item, "symbol", None),
        "name": getattr(item, "name", None),
        "main_net_inflow": getattr(item, "main_net_inflow", None),
        "main_net_inflow_pct": getattr(item, "main_net_inflow_pct", None),
        "super_net_inflow": getattr(item, "super_net_inflow", None),
        "big_net_inflow": getattr(item, "big_net_inflow", None),
        "mid_net_inflow": getattr(item, "mid_net_inflow", None),
        "small_net_inflow": getattr(item, "small_net_inflow", None),
        "main_net_5d": getattr(item, "main_net_5d", None),
    }
    data["currency_unit"] = "CNY"
    return data


async def get_capital_flow(_db: Session, args: dict) -> dict:
    symbol, market = _instrument_from_args(_db, args, default_market="CN")
    if market != "CN":
        raise McpToolError("资金流向数据源目前只覆盖 CN，未请求其他市场。")
    try:
        item = await asyncio.to_thread(fetch_capital_flow, symbol, market)
    except McpToolError:
        raise
    except Exception as exc:
        raise McpToolError("资金流向数据暂时不可用") from exc
    if item is None:
        raise McpToolError(f"未找到 {market}:{symbol} 的资金流向数据")
    return {
        "_summary": f"已获取 {market}:{symbol} 的资金流向。",
        "capital_flow": _flow_payload(item),
    }


async def get_stock_news(_db: Session, args: dict) -> dict:
    symbol, market = _instrument_from_args(_db, args, default_market="CN")
    limit = _bounded_int(args.get("limit"), "limit", 8, 1, 20)
    since_hours = _bounded_int(args.get("since_hours"), "since_hours", 168, 1, 720)
    try:
        articles = await asyncio.to_thread(fetch_stock_news, symbol, since_hours)
    except Exception as exc:
        raise McpToolError("新闻数据暂时不可用") from exc
    items = []
    for article in list(articles or [])[:limit]:
        content = str(getattr(article, "content", "") or "")
        items.append(
            {
                "title": str(getattr(article, "title", "") or ""),
                "source": str(getattr(article, "source", "") or ""),
                "published_at": _published(getattr(article, "publish_time", None)),
                "url": str(getattr(article, "url", "") or ""),
                "importance": int(getattr(article, "importance", 0) or 0),
                "symbols": list(getattr(article, "symbols", []) or []),
                "content": content[:500],
                "content_truncated": len(content) > 500,
            }
        )
    return {
        "_summary": f"{market}:{symbol} 新闻 {len(items)} 条（产品已有新闻聚合，近 {since_hours} 小时）。",
        "symbol": symbol,
        "market": market,
        "items": items,
    }


async def get_stock_announcements(_db: Session, args: dict) -> dict:
    symbol, market = _instrument_from_args(_db, args, default_market="CN")
    if market != "CN":
        raise McpToolError("公告事件源目前只覆盖 CN。HK/US 可查新闻，不能当作监管公告。")
    since_days = _bounded_int(args.get("since_days"), "since_days", 30, 1, 365)
    limit = _bounded_int(args.get("limit"), "limit", 10, 1, 20)
    try:
        rows = await asyncio.to_thread(fetch_announcements, symbol, market, since_days)
    except Exception as exc:
        raise McpToolError("公告数据暂时不可用") from exc
    matched = [row for row in list(rows or []) if symbol in (getattr(row, "symbols", None) or [])]
    matched.sort(key=lambda row: _published(getattr(row, "publish_time", None)) or "", reverse=True)
    items = [
        {
            "source": row.source,
            "external_id": row.external_id,
            "event_type": row.event_type,
            "title": row.title,
            "published_at": _published(row.publish_time),
            "url": row.url,
            "symbols": list(row.symbols or []),
            "importance": row.importance,
        }
        for row in matched[:limit]
    ]
    return {
        "_summary": f"{market}:{symbol} 公告 {len(items)} 条。标题不能代替全文。",
        "symbol": symbol,
        "market": market,
        "since_days": since_days,
        "items": items,
    }


async def get_northbound_flow(_db: Session, _args: dict) -> dict:
    require_tool_market(_db, "CN")
    try:
        rows = await asyncio.to_thread(fetch_northbound)
    except Exception as exc:
        raise McpToolError("北向资金数据暂时不可用") from exc
    items = [
        {
            "date": getattr(row, "date", None),
            "time": getattr(row, "time", "") or "",
            "hgt_net": getattr(row, "hgt_net", None),
            "sgt_net": getattr(row, "sgt_net", None),
            "total_net": getattr(row, "total_net", None),
            "unit": "亿元",
        }
        for row in list(rows or [])
    ]
    return {
        "_summary": f"北向资金快照 {len(items)} 条。单位亿元；任一分项缺失时合计为空，深股通近期可能不可靠。",
        "items": items,
    }


async def get_kline(_db: Session, args: dict) -> dict:
    symbol, market = _instrument_from_args(_db, args, default_market="CN")
    limit = _bounded_int(args.get("limit"), "limit", 1, 1, 250)
    include_unfinished = bool(args.get("include_unfinished", False))
    try:
        # 多取几根:末根若是盘中未定稿,剔除后仍够 limit
        # 至多只有当日这一根未定稿,所以向引擎要 limit + 1 根:主源只回盘中K线或根数不够时,
        # 引擎会继续试备用源,而不是先收下主源、再被下面的定稿过滤剔除
        bars, vendor = await asyncio.to_thread(fetch_klines, symbol, market, limit + 5, limit + 1)
    except Exception as exc:
        raise McpToolError("K线数据暂时不可用") from exc
    bars = sorted(list(bars or []), key=lambda b: str(b.date))
    if not bars:
        raise McpToolError(f"未获取到 {market}:{symbol} 的日K线")
    now, close = _market_now(market)
    items = []
    for bar in bars:
        completed = _bar_completed(bar.date, now, close)
        if not completed and not include_unfinished:
            continue
        items.append(
            {
                "date": str(bar.date)[:10],
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "completed": completed,
            }
        )
    items = items[-limit:]
    if not items:
        raise McpToolError(f"{market}:{symbol} 暂无已完成的日K线")
    last = items[-1]
    return {
        "_summary": (
            f"{market}:{symbol} 日K {len(items)} 根，最新 {last['date']} 收盘 {last['close']}"
            f"{'' if last['completed'] else '（盘中未定稿）'}，数据源 {vendor or '未知'}。"
        ),
        "symbol": symbol,
        "market": market,
        "timeframe": "day",
        "source": vendor or None,
        "market_time": now.isoformat(),
        "items": items,
    }


MARKET_READ_TOOLS = (
    (
        get_kline,
        "读取日K线（OHLCV），返回交易日期、数据源（source）和每根是否已收盘定稿（completed）。"
        "默认只返回已完成的K线、limit=1 即最近一根；include_unfinished=true 时包含盘中未定稿的当日K线。",
        {
            "symbol": _SYMBOL_PROP,
            "market": {**_MARKET_PROP, "default": "CN"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 250, "default": 1},
            "include_unfinished": {"type": "boolean", "default": False},
        },
        ["symbol"],
    ),
    (
        get_capital_flow,
        "读取产品已有的个股资金流向（主力/超大单/大单/中单/小单）。当前数据源只覆盖 CN，不会为其他市场另接数据源。",
        {"symbol": _SYMBOL_PROP, "market": {**_MARKET_PROP, "default": "CN"}},
        ["symbol"],
    ),
    (
        get_stock_news,
        "读取产品已有的个股新闻聚合（与助手 get_stock_news 同一数据入口）。返回标题、来源、时间和摘要，不新接爬虫。",
        {
            "symbol": _SYMBOL_PROP,
            "market": {**_MARKET_PROP, "default": "CN"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
            "since_hours": {"type": "integer", "minimum": 1, "maximum": 720, "default": 168},
        },
        ["symbol"],
    ),
    (
        get_stock_announcements,
        "读取产品已有的 CN 公告事件（与助手 get_stock_events 同一事件源）。HK/US 监管公告未覆盖，不会改称已支持。",
        {
            "symbol": _SYMBOL_PROP,
            "market": {**_MARKET_PROP, "default": "CN"},
            "since_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
        },
        ["symbol"],
    ),
    (
        get_northbound_flow,
        "读取产品已有的北向资金当日快照（沪股通/深股通净买入，单位亿元）。市场级数据，不按个股过滤。深股通分项可能缺失。",
        {},
        [],
    ),
)
