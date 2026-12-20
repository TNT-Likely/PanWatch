"""市场指数 API - 公共数据，无需认证"""
import asyncio
import logging
import time
from fastapi import APIRouter

from src.platform.markets.registry import installed_markets
from src.platform.markets.scope import active_scope
from src.platform.marketdata.collectors.kline_collector import get_index_klines
from src.platform.marketdata.models import MarketCode

logger = logging.getLogger(__name__)
router = APIRouter()


def get_market_data():
    """惰性 import,避免包未装/循环 import 影响本模块加载。"""
    from src.platform.marketdata.marketdata_client import get_market_data as _g

    return _g()

def _home_indices(enabled_ids):
    return [
        {"symbol": index.symbol, "name": index.names.get("zh-CN", index.symbol),
         "market": market.id, "tencent_symbol": index.vendor_symbols["tencent"],
         "response_symbol": index.response_symbol or index.symbol}
        for market in installed_markets() if market.id in enabled_ids
        for index in market.indices if index.show_on_home and "tencent" in index.vendor_symbols
    ]


MARKET_INDICES = _home_indices(tuple(market.id for market in installed_markets()))


# 指数响应内存缓存:60s(行情价格要新鲜)。
_INDICES_CACHE: dict[str, tuple[float, list[dict]]] = {}
_INDICES_CACHE_TTL_S = 60

# spark(近20日收盘)独立缓存:日线一天才变,30 分钟足够新鲜。
# 没有它,响应缓存每 60s 过期就要重付一轮 6×指数K线(部分环境东财先失败再腾讯兜底,
# 串行约 4s)——这曾是首页快车道最大的延迟来源。空结果也缓存(坏源别反复重拉)。
_SPARK_CACHE: dict[str, tuple[float, list[float]]] = {}
_SPARK_TTL_S = 1800


def clear_indices_cache() -> None:
    """清空指数响应/spark 缓存(测试隔离用)。"""
    _INDICES_CACHE.clear()
    _SPARK_CACHE.clear()


def _spark_for(idx: dict) -> list[float]:
    """近 20 日收盘价,供首页指数走势 sparkline 用(带 30min 独立缓存)。

    fail-soft:市场码非法/取数异常/无映射一律吞掉,返回空列表,绝不影响 quote 主体。
    """
    now = time.time()
    cache_key = f'{idx["market"]}:{idx["symbol"]}'
    hit = _SPARK_CACHE.get(cache_key)
    if hit and now - hit[0] < _SPARK_TTL_S:
        return hit[1]
    try:
        market_code = MarketCode(idx["market"])
        klines = get_index_klines(idx["symbol"], market_code, days=20)
        spark = [k.close for k in klines] if klines else []
    except Exception as e:
        logger.debug(f"指数 spark 获取失败 {idx['symbol']}: {e}")
        spark = []
    _SPARK_CACHE[cache_key] = (now, spark)
    return spark


@router.get("/indices")
async def get_market_indices():
    """获取主要市场指数（公共数据，无需认证）"""
    now = time.time()
    scope = active_scope()
    cache_key = ",".join(scope.enabled_ids) + ":" + scope.catalog_version
    indices = _home_indices(scope.enabled_ids)
    if not indices:
        return []
    cached = _INDICES_CACHE.get(cache_key)
    if cached and now - cached[0] < _INDICES_CACHE_TTL_S:
        return cached[1]

    tencent_symbols = [idx["tencent_symbol"] for idx in indices]

    try:
        # 外部行情是同步 I/O，不能占住事件循环，让首页其他 API 等它返回。
        quotes = await asyncio.to_thread(lambda: get_market_data().index_quotes(tencent_symbols))
    except Exception as e:
        logger.error(f"获取市场指数失败: {e}")
        return []

    # 构建 response_symbol -> quote 映射
    quote_map = {}
    for q in quotes:
        quote_map[q.get("vendor_symbol") or q["symbol"]] = q

    # spark 并行取(缓存未过期时零成本;冷启动=最慢单个≈1s,而非 6 个串行累加)
    sparks = await asyncio.gather(
        *[asyncio.to_thread(_spark_for, idx) for idx in indices],
        return_exceptions=True,
    )
    spark_map = {
        (idx["market"], idx["symbol"]): (sp if isinstance(sp, list) else [])
        for idx, sp in zip(indices, sparks)
    }

    result = []
    for idx in indices:
        # 使用 response_symbol 匹配
        quote = quote_map.get(idx["tencent_symbol"]) or quote_map.get(idx["response_symbol"])
        spark = spark_map.get((idx["market"], idx["symbol"]), [])

        if quote:
            result.append({
                "symbol": idx["symbol"],
                "name": idx["name"],
                "market": idx["market"],
                "current_price": quote["current_price"],
                "change_pct": quote["change_pct"],
                "change_amount": quote["change_amount"],
                "prev_close": quote["prev_close"],
                "spark": spark,
            })
        else:
            # 即使没有行情也返回基本信息
            result.append({
                "symbol": idx["symbol"],
                "name": idx["name"],
                "market": idx["market"],
                "current_price": None,
                "change_pct": None,
                "change_amount": None,
                "prev_close": None,
                "spark": spark,
            })

    _INDICES_CACHE[cache_key] = (now, result)
    current = active_scope()
    return [row for row in result if current.contains(row["market"])]
