import asyncio
import logging
from threading import Lock

from fastapi import APIRouter
from pydantic import BaseModel, Field

from src.platform.markets.scope import active_scope, require_enabled
from src.platform.marketdata.marketdata_client import md_quote_rows
from src.platform.marketdata.models import MarketCode
from src.platform.marketdata.quote_display import daily_quote_fields
from src.web.errors import api_error

router = APIRouter()
logger = logging.getLogger(__name__)
_BATCH_TIMEOUT_SECONDS = 15


class QuoteItem(BaseModel):
    symbol: str = Field(..., description="股票代码")
    market: str = Field(..., description="市场: CN/HK/US")


class QuoteBatchRequest(BaseModel):
    items: list[QuoteItem] = Field(default_factory=list, max_length=500)


def _parse_market(market: str) -> MarketCode:
    try:
        return MarketCode(market)
    except ValueError:
        raise api_error(400, "market_unsupported", f"不支持的市场: {market}")


def _quote_to_response(symbol: str, market: MarketCode, quote: dict | None) -> dict:
    if not quote:
        return {
            "symbol": symbol,
            "market": market.value,
            "name": None,
            "current_price": None,
            "change_pct": None,
            "change_amount": None,
            "prev_close": None,
            "open_price": None,
            "high_price": None,
            "low_price": None,
            "volume": None,
            "turnover": None,
            "turnover_rate": None,
            "pe_ratio": None,
            "total_market_value": None,
            "circulating_market_value": None,
            **daily_quote_fields(market.value, quote),
        }

    return {
        "symbol": symbol,
        "market": market.value,
        "name": quote.get("name"),
        "current_price": quote.get("current_price"),
        "change_pct": quote.get("change_pct"),
        "change_amount": quote.get("change_amount"),
        "prev_close": quote.get("prev_close"),
        "open_price": quote.get("open_price"),
        "high_price": quote.get("high_price"),
        "low_price": quote.get("low_price"),
        "volume": quote.get("volume"),
        "turnover": quote.get("turnover"),
        "turnover_rate": quote.get("turnover_rate"),
        "pe_ratio": quote.get("pe_ratio"),
        "total_market_value": quote.get("total_market_value"),
        "circulating_market_value": quote.get("circulating_market_value"),
        **daily_quote_fields(market.value, quote),
    }


@router.get("/{symbol}")
async def get_quote(symbol: str, market: str = "CN"):
    """获取单只股票实时行情"""
    market_code = _parse_market(require_enabled(active_scope(), market))
    rows = await asyncio.to_thread(md_quote_rows, [symbol], market_code.value)
    require_enabled(active_scope(), market_code.value)
    if not rows:
        raise api_error(404, "quote_not_found", "行情不存在")
    quote_map = {item.get("symbol"): item for item in rows}
    quote = quote_map.get(symbol)
    if not quote:
        raise api_error(404, "quote_not_found", "行情不存在")
    return _quote_to_response(symbol, market_code, quote)


@router.post("/batch")
async def get_quotes_batch(payload: QuoteBatchRequest):
    """批量获取股票实时行情"""
    if not payload.items:
        return []

    scope = active_scope()
    market_items: dict[MarketCode, list[str]] = {}
    for item in payload.items:
        market_code = _parse_market(item.market)
        if scope.contains(market_code.value):
            market_items.setdefault(market_code, []).append(item.symbol)

    quotes_by_market: dict[MarketCode, dict[str, dict]] = {}
    async def load(market_code, symbols):
        partial: list[dict] = []
        partial_lock = Lock()

        def publish_partial(rows: list[dict]) -> None:
            nonlocal partial
            with partial_lock:
                partial = rows

        try:
            return market_code, await asyncio.wait_for(
                asyncio.to_thread(md_quote_rows, list(dict.fromkeys(symbols)), market_code.value,
                                  on_partial=publish_partial),
                timeout=_BATCH_TIMEOUT_SECONDS,
            )
        except Exception:
            logger.warning("Batch quotes unavailable for market %s", market_code.value, exc_info=True)
            with partial_lock:
                return market_code, partial

    for market_code, rows in await asyncio.gather(*(load(market, symbols) for market, symbols in market_items.items())):
        quotes_by_market[market_code] = {item.get("symbol"): item for item in rows}

    scope = active_scope()
    results = []
    for item in payload.items:
        market_code = _parse_market(item.market)
        quote = quotes_by_market.get(market_code, {}).get(item.symbol)
        row = _quote_to_response(item.symbol, market_code, quote if scope.contains(market_code.value) else None)
        if not scope.contains(market_code.value):
            row["error_code"] = "market_disabled"
        results.append(row)

    return results
