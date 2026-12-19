"""数据源主备调度器:按 ConfigProvider 的优先级链取数,首个非空即返回。

- 缓存(唯一一层,vendor 内不再各自缓存)。
- 每次取数经 MetricsSink 记录 (vendor, ok, latency, error)。
- 通过 ConfigProvider 拿源、通过注入 vendors 取实例:不依赖 web/DB。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from marketdata.cache import TTLCache
from marketdata.http import record_error
from marketdata.ports import ConfigProvider, MetricsSink
from marketdata.symbol import Market, Symbol
from marketdata.types import Quote, Request, Response
from marketdata.vendors.base import Vendor

logger = logging.getLogger(__name__)


class Engine:
    def __init__(self, *, datatype: str, vendors: dict[str, Vendor],
                 config: ConfigProvider, metrics: MetricsSink,
                 cache: TTLCache, default_ttl: float):
        self.datatype = datatype
        self.vendors = vendors
        self.config = config
        self.metrics = metrics
        self.cache = cache
        self.default_ttl = default_ttl

    def fetch(self, req: Request, *, cache_ttl_sec: float | None = None, min_count: int = 1,
              on_partial_quotes: Callable[[list[Quote]], None] | None = None) -> Response:
        key = req.cache_key(self.datatype)
        cached = self.cache.get(key)
        if cached is not None:
            return cached

        market = req.market
        syms = [Symbol(Market(market), c) for c in req.symbols]
        sources = sorted(self.config.sources_for(self.datatype, market), key=lambda s: s.priority)

        last_err = ""
        best: Response | None = None
        quote_results: dict[str, Quote] = {}
        quote_order = tuple(dict.fromkeys(req.symbols))
        ttl = cache_ttl_sec if cache_ttl_sec is not None else self.default_ttl
        for src in sources:
            if not src.enabled:
                continue
            vendor = self.vendors.get(src.vendor)
            if vendor is None:
                continue
            supports = getattr(vendor, "supports", None)
            if supports:
                if not supports(market, src.protocol):
                    continue
            elif vendor.supports_markets and market not in vendor.supports_markets:
                continue

            t0 = time.monotonic()
            try:
                call_config = {**(src.config or {}), "days": req.limit, **dict(req.extra)}
                call_config["market_protocol"] = src.protocol
                pending = [s for s in syms if s.code not in quote_results] if quote_results else syms
                data = vendor.fetch(pending, call_config)
            except Exception as e:
                latency = int((time.monotonic() - t0) * 1000)
                self.metrics.record(vendor=src.vendor, datatype=self.datatype, market=market,
                                    ok=False, count=0, latency_ms=latency, error=str(e))
                last_err = str(e)
                logger.warning(f"[marketdata/{self.datatype}] vendor={src.vendor} raised: {e}")
                record_error(f"{src.vendor}: {type(e).__name__}: {e}")
                continue

            latency = int((time.monotonic() - t0) * 1000)
            if data or (min_count == 0 and data is not None):
                self.metrics.record(vendor=src.vendor, datatype=self.datatype, market=market,
                                    ok=True, count=len(data), latency_ms=latency)
                if self.datatype == "quote" and data and all(isinstance(q, Quote) for q in data):
                    for quote in data:
                        if quote.market == market and quote.symbol in quote_order:
                            quote.source = quote.source or src.vendor
                            quote_results.setdefault(quote.symbol, quote)
                    if on_partial_quotes is not None and quote_results:
                        on_partial_quotes(list(quote_results.values()))
                    if len(quote_results) < len(quote_order):
                        continue
                    break
                resp = Response(ok=True, data=data, vendor=src.vendor, latency_ms=latency)
                if len(data) >= min_count:
                    self.cache.set(key, resp, ttl_sec=ttl)
                    return resp
                # 非空但不足:记为候选,继续试更优
                if best is None or len(data) > len(best.data):
                    best = resp
            else:
                self.metrics.record(vendor=src.vendor, datatype=self.datatype, market=market,
                                    ok=False, count=0, latency_ms=latency, error="empty")
                last_err = "empty"

        if quote_results:
            best = Response(ok=True, data=[quote_results[code] for code in quote_order if code in quote_results],
                            vendor=next(iter(quote_results.values())).source)
        if best is not None:
            self.cache.set(key, best, ttl_sec=ttl)
            return best
        return Response(ok=False, data=None, error=last_err or "no enabled provider")
