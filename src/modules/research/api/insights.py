from src.web.datetime import as_utc
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from typing import List

from sqlalchemy.orm import Session

from src.platform.marketdata.models import MarketCode
from src.platform.marketdata.marketdata_client import md_news, md_quote_rows
from src.platform.markets.registry import get_market
from src.platform.markets.resolver import normalize_symbol
from src.platform.markets.scope import MarketScope, MarketScopeError, active_scope, require_enabled
from src.platform.marketdata.collectors.kline_collector import KlineCollector
from src.modules.automation.suggestion_pool import get_latest_suggestions
from src.modules.assistant.tool_adapters import (
    build_stock_context,
    fetch_realtime_context,
    fetch_technical_context,
)
from src.platform.ai.ai_failover import get_configured_failover_client
from src.platform.marketdata.collectors.market_http import TTLCache
from src.platform.persistence.database import get_db
from src.platform.persistence.models import Stock
from src.web.errors import ai_api_error, api_error
import asyncio
import logging

logger = logging.getLogger(__name__)

# 公告解读缓存(公告不变,长 TTL)
_ANN_CACHE = TTLCache(default_ttl_sec=21600)  # 6h
_KLINE_CACHE = TTLCache(default_ttl_sec=60)

router = APIRouter()


class InsightItem(BaseModel):
    symbol: str = Field(..., description="股票代码")
    market: str = Field(..., description="市场: CN/HK/US")


class InsightsBatchRequest(BaseModel):
    items: List[InsightItem]


def _parse_market(market: str) -> MarketCode:
    try:
        return MarketCode(market.strip().upper())
    except ValueError:
        raise api_error(400, "market_unsupported", f"不支持的市场: {market}")


def _scoped_symbol(symbol: str, market: str, scope: MarketScope) -> str:
    code = _parse_market(market).value
    require_enabled(scope, code)
    try:
        return normalize_symbol(symbol, code)
    except ValueError as exc:
        raise api_error(422, "symbol_invalid", f"证券代码 {symbol} 无效") from exc


def _check_scope(scope: MarketScope, db: Session) -> None:
    current = active_scope(db)
    if (current.revision, current.catalog_version) != (scope.revision, scope.catalog_version):
        raise MarketScopeError(409, "market_settings_conflict", "市场设置已更新，请重新执行")


@router.post("/batch")
def insights_batch(payload: InsightsBatchRequest, db: Session = Depends(get_db)):
    """聚合返回行情 + K线摘要 + 最新建议"""
    if not payload.items:
        return []

    scope = active_scope(db)
    items = [
        InsightItem(symbol=_scoped_symbol(it.symbol, it.market, scope), market=_parse_market(it.market).value)
        for it in payload.items
    ]

    # 1) 批量行情（按市场）
    market_items: dict[MarketCode, list[str]] = {}
    for it in items:
        market_code = _parse_market(it.market)
        market_items.setdefault(market_code, []).append(it.symbol)

    quotes_by_market: dict[MarketCode, dict[str, dict]] = {}
    for market_code, symbols in market_items.items():
        try:
            quotes = md_quote_rows(symbols, market_code.value)
        except Exception:
            quotes = []
        quotes_by_market[market_code] = {quote["symbol"]: quote for quote in quotes}

    # 2) K线摘要
    kline_by_symbol: dict[str, dict] = {}
    for it in items:
        market_code = _parse_market(it.market)
        key = f"{market_code.value}:{it.symbol}"
        cache_key = f"{scope.revision}:{scope.catalog_version}:{key}"
        summary = _KLINE_CACHE.get(cache_key)
        if summary is None:
            try:
                summary = KlineCollector(market_code).get_kline_summary(it.symbol)
            except Exception:
                summary = {}
            _KLINE_CACHE.set(cache_key, summary)
        kline_by_symbol[key] = summary

    # 3) 最新建议（建议池）
    stock_keys = [(it.symbol, _parse_market(it.market).value) for it in items]
    latest_sugs = get_latest_suggestions(stock_keys=stock_keys, include_expired=False)

    # 4) 合并返回
    results = []
    for it in items:
        market_code = _parse_market(it.market)
        quote = quotes_by_market.get(market_code, {}).get(it.symbol)
        results.append({
            "symbol": it.symbol,
            "market": market_code.value,
            "quote": {
                "name": quote.get("name") if quote else None,
                "current_price": quote.get("current_price") if quote else None,
                "change_pct": quote.get("change_pct") if quote else None,
                "open_price": quote.get("open_price") if quote else None,
                "high_price": quote.get("high_price") if quote else None,
                "low_price": quote.get("low_price") if quote else None,
                "volume": quote.get("volume") if quote else None,
                "turnover": quote.get("turnover") if quote else None,
            },
            "kline_summary": kline_by_symbol.get(f"{market_code.value}:{it.symbol}", {}),
            "suggestion": latest_sugs.get(f"{market_code.value}:{it.symbol}"),
        })

    _check_scope(scope, db)
    return results


class AddPositionEvalRequest(BaseModel):
    symbol: str
    market: str = "CN"
    current_quantity: float = Field(0, ge=0, description="当前持仓股数(0=建仓)")
    current_cost: float = Field(0, ge=0, description="当前成本(单价)")
    add_quantity: float = Field(..., gt=0, description="加仓股数")
    add_price: float = Field(..., gt=0, description="加仓价格")
    model_id: int | None = None


_VERDICTS = ("不适合", "谨慎", "适合")  # 先长后短:'不适合' 含 '适合',顺序不能反


def _parse_verdict(text: str) -> str:
    """从 AI 回复粗解析结论标签;命中不到返回'未知'。"""
    head = (text or "")[:120]
    for v in _VERDICTS:
        if v in head:
            return v
    return "未知"


async def _fetch_fundamental_context(symbol: str, market: str, *, quotes=None) -> str:
    """基本面摘要:PE / 换手率 / 市值 / 今日振幅(取自实时行情,失败返回空)。"""
    try:
        mc = MarketCode(market)
        rows = quotes if quotes is not None else await asyncio.to_thread(md_quote_rows, [symbol], mc.value)
        if not rows:
            return ""
        q = rows[0]
        parts: list[str] = []
        if q.get("pe_ratio") not in (None, 0):
            parts.append(f"市盈率 {q['pe_ratio']}")
        if q.get("turnover_rate") not in (None, 0):
            parts.append(f"换手率 {q['turnover_rate']}%")
        if q.get("circulating_market_value"):
            parts.append(f"流通市值 {q['circulating_market_value']}亿")
        if q.get("total_market_value"):
            parts.append(f"总市值 {q['total_market_value']}亿")
        hi, lo, pc = q.get("high_price"), q.get("low_price"), q.get("prev_close")
        if hi and lo and pc:
            parts.append(f"今日振幅 {(hi - lo) / pc * 100:.2f}%")
        return ("基本面:" + "，".join(parts)) if parts else ""
    except Exception as e:
        logger.debug(f"基本面获取失败 {symbol}: {e}")
        return ""


async def _fetch_message_context(db: Session, symbol: str, market: str) -> str:
    """消息面摘要:近 3 天新闻/公告标题 + 本地最近 AI 建议/分析(失败降级为空)。"""
    parts: list[str] = []
    try:
        stock = db.query(Stock).filter(Stock.symbol == symbol, Stock.market == market).first()
        name = stock.name if stock else symbol
        items = await asyncio.to_thread(md_news, [symbol], 72, {symbol: name}, market=market)
        items = sorted(items, key=lambda x: x.publish_time, reverse=True)[:5]
        if items:
            lines = [
                f"- {it.title}（{it.publish_time.strftime('%m-%d')}）" for it in items
            ]
            parts.append("近期新闻/公告:\n" + "\n".join(lines))
    except Exception as e:
        logger.debug(f"消息面新闻获取失败 {symbol}: {e}")

    try:
        ctx = build_stock_context(db, symbol, market)
        if ctx:
            parts.append(ctx)
    except Exception:
        pass

    return "\n\n".join(parts)


@router.post("/add-position-eval")
async def add_position_eval(req: AddPositionEvalRequest, db: Session = Depends(get_db)):
    """加仓快速评估:按服务端口径算摊薄成本 + 让 AI 给 适合/谨慎/不适合 结论。"""
    scope = active_scope(db)
    symbol = _scoped_symbol(req.symbol, req.market, scope)
    market = _parse_market(req.market).value
    cur_q = max(0.0, float(req.current_quantity or 0))
    cur_c = max(0.0, float(req.current_cost or 0))
    add_q = float(req.add_quantity)
    add_p = float(req.add_price)
    if add_q <= 0 or add_p <= 0:
        raise api_error(400, "position_calculation_invalid", "加仓股数与价格必须大于 0")

    new_q = cur_q + add_q
    new_cost = (cur_q * cur_c + add_q * add_p) / new_q if new_q > 0 else add_p
    is_add = cur_q > 0 and cur_c > 0
    dilute_abs = (cur_c - new_cost) if is_add else 0.0
    dilute_pct = (dilute_abs / cur_c * 100) if is_add and cur_c > 0 else 0.0
    action = "加仓" if is_add else "建仓"

    # 上下文:实时行情 + 基本面 + 技术面 + 消息面(新闻/公告/本地观点)
    async def quote_contexts():
        try:
            rows = await asyncio.to_thread(md_quote_rows, [symbol], market)
        except Exception:
            rows = []
        return await asyncio.gather(
            fetch_realtime_context(symbol, market, quotes=rows),
            _fetch_fundamental_context(symbol, market, quotes=rows),
        )
    (realtime, fundamental), technical, message = await asyncio.gather(
        quote_contexts(),
        fetch_technical_context(symbol, market),
        _fetch_message_context(db, symbol, market),
    )

    holding_line = (
        f"当前持仓 {cur_q:.0f} 股,成本(单价) {cur_c:.3f}"
        if is_add
        else "当前空仓(本次为建仓)"
    )
    dilute_line = f",较现成本摊薄 {dilute_abs:.3f}({dilute_pct:.2f}%)" if is_add else ""
    user_content = (
        f"标的 {market}:{symbol}\n"
        f"{holding_line}\n"
        f"拟{action} {add_q:.0f} 股 @ {add_p:.3f}\n"
        f"{action}后成本(单价) {new_cost:.3f}{dilute_line}\n"
        + (f"{realtime}\n" if realtime else "")
        + (f"{fundamental}\n" if fundamental else "")
        + (f"{technical}\n" if technical else "")
        + (f"{message}\n" if message else "")
        + f"请综合估值/基本面与消息面,评估这次{action}是否合适。"
    )
    system_prompt = (
        "你是谨慎务实的股票交易助手。综合用户给出的持仓、价格、基本面、技术面与消息面信息,"
        f"评估这次{action}是否合适,不臆造数据、不做收益承诺。\n"
        "严格按以下格式输出,简洁:\n"
        "结论: 适合 / 谨慎 / 不适合(三选一)\n"
        "理由:\n- (2~3 条,结合摊薄成本、估值/基本面、技术面与消息面)\n"
        "风险: (一句话最大风险)"
    )

    _check_scope(scope, db)
    try:
        client = get_configured_failover_client(db, req.model_id)
        content = await client.chat(system_prompt, user_content, temperature=0.3)
    except Exception as exc:
        logger.warning("AI 加仓评估失败: %s", exc)
        raise ai_api_error(exc) from exc

    _check_scope(scope, db)
    return {
        "symbol": symbol,
        "market": market,
        "action": action,
        "new_cost": round(new_cost, 4),
        "dilute_abs": round(dilute_abs, 4),
        "dilute_pct": round(dilute_pct, 4),
        "total_quantity": new_q,
        "total_invested": round(new_q * new_cost, 2),
        "verdict": _parse_verdict(content),
        "content": content,
    }


# ── 公告/财报 利好利空解读(Phase B)──────────────────────────────────────
_ANN_TONES = ("利好", "利空", "中性")


def _parse_tone(text: str) -> str:
    head = (text or "")[:60]
    for t in _ANN_TONES:
        if t in head:
            return t
    return "中性"


async def _fetch_recent_announcements(symbol: str, name: str, limit: int = 5, *, market: str) -> list[dict]:
    """取近 7 天公告/新闻(优先东财公告),失败返回 []。"""
    try:
        items = await asyncio.to_thread(md_news, [symbol], 168, {symbol: name}, market=market)
        anns = [it for it in items if it.source == "eastmoney"] or items
        anns = sorted(anns, key=lambda x: x.publish_time, reverse=True)[:limit]
        return [
            {
                "title": a.title,
                "time": as_utc(a.publish_time).isoformat(),
                "content": (a.content or "")[:200],
            }
            for a in anns
        ]
    except Exception as e:
        logger.debug(f"公告获取失败 {symbol}: {e}")
        return []


class AnnouncementEvalRequest(BaseModel):
    symbol: str
    market: str = "CN"
    model_id: int | None = None


@router.post("/announcement-eval")
async def announcement_eval(req: AnnouncementEvalRequest, db: Session = Depends(get_db)):
    """近期公告 → AI 逐条判利好/利空/中性 + 一句话。降级:无全文则用标题。"""
    scope = active_scope(db)
    symbol = _scoped_symbol(req.symbol, req.market, scope)
    market = _parse_market(req.market).value
    definition = get_market(market)
    if not definition or not definition.sources.get("news"):
        return {"symbol": symbol, "market": market, "items": []}
    cache_key = f"{scope.revision}:{scope.catalog_version}:{market}:{symbol}"
    cached = _ANN_CACHE.get(cache_key)
    if cached is not None:
        return cached

    stock = db.query(Stock).filter(Stock.symbol == symbol, Stock.market == market).first()
    name = stock.name if stock else symbol
    anns = await _fetch_recent_announcements(symbol, name, market=market)
    _check_scope(scope, db)
    if not anns:
        result = {"symbol": symbol, "market": market, "items": []}
        _ANN_CACHE.set(cache_key, result, ttl_sec=600)  # 无数据短缓存
        return result

    top = anns[:3]
    listing = "\n".join(
        f"{i + 1}. {a['title']}（{a['time']}）" + (f" — {a['content']}" if a["content"] else "")
        for i, a in enumerate(top)
    )
    system_prompt = (
        "你是 A股公告解读助手。对每条公告判断对股价的影响倾向(利好/利空/中性)并给一句话理由,"
        "只依据给定信息、不臆造。严格逐条一行,格式: 序号|利好或利空或中性|一句话"
    )
    user_content = f"标的 {name}({market}:{symbol}) 近期公告:\n{listing}"
    try:
        content = await get_configured_failover_client(db, req.model_id).chat(
            system_prompt, user_content, temperature=0.2
        )
    except Exception as exc:
        logger.warning("AI 公告解读失败: %s", exc)
        raise ai_api_error(exc) from exc

    tone_map: dict[int, tuple[str, str]] = {}
    for line in (content or "").splitlines():
        parts = line.split("|")
        idx_raw = parts[0].strip().rstrip(".、) ") if parts else ""
        if len(parts) >= 3 and idx_raw.isdigit():
            tone_map[int(idx_raw) - 1] = (_parse_tone(parts[1]), parts[2].strip())

    items = []
    for i, a in enumerate(top):
        tone, note = tone_map.get(i, ("中性", ""))
        items.append({"title": a["title"], "time": a["time"], "tone": tone, "summary": note})
    result = {"symbol": symbol, "market": market, "items": items}
    _check_scope(scope, db)
    _ANN_CACHE.set(cache_key, result)
    return result
