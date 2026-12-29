"""股票标的清单的数据源适配器、项目级缓存与模糊搜索。

清单可被 API、任务调度和业务模块共同使用，因此属于市场数据平台，而不是
HTTP 层。缓存遵循 DATA_DIR；未配置时沿用项目根目录的 data/。
"""
import concurrent.futures
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Collection
from pathlib import Path

import httpx

from src.platform.marketdata.instruments import infer_asset_type
from src.platform.markets.registry import get_market, get_registry, installed_markets, normalize_with_rules
from src.platform.markets.resolver import normalize_symbol, resolve_symbol
from src.platform.markets.schema import CatalogOptions
from src.platform.runtime.paths import get_data_dir

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = get_data_dir()
CACHE_FILE = DATA_DIR / "stock_list_cache.json"
CACHE_TTL = 86400 * 7
CACHE_VERSION = 3
_CACHE_WRITE_LOCK = threading.Lock()

EASTMONEY_URL = "http://80.push2delay.eastmoney.com/api/qt/clist/get"
EASTMONEY_PARAMS = {"po": "1", "np": "1", "fltt": "2", "invt": "2", "fid": "f12", "fields": "f12,f14"}
PAGE_SIZE = 100

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://quote.eastmoney.com/",
}


_AKSHARE_LOCK = threading.Lock()
_AKSHARE_FUTURE = None


def _akshare_fallback():
    """Bound caller latency without executor shutdown joining a stuck provider.

    A single daemon worker also prevents repeated refreshes from accumulating
    blocked akshare calls. No database sessions are passed to this worker.
    """
    global _AKSHARE_FUTURE
    with _AKSHARE_LOCK:
        if _AKSHARE_FUTURE is not None and not _AKSHARE_FUTURE.done():
            return _AKSHARE_FUTURE
        future = concurrent.futures.Future()
        _AKSHARE_FUTURE = future
        def run():
            try:
                future.set_result(_fetch_from_akshare())
            except Exception as exc:
                future.set_exception(exc)
        threading.Thread(target=run, name="stock-list-akshare", daemon=True).start()
        return future


def _market_ids(market="", enabled_ids=None) -> frozenset[str]:
    return frozenset(
        definition.id for definition in installed_markets()
        if definition.sources.get("catalog") and (not market or market == definition.id)
        and (enabled_ids is None or definition.id in enabled_ids)
    )


def _read_cache() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _load_cache(*, allow_stale: bool = False, enabled_ids: Collection[str] | None = None) -> list[dict] | None:
    data = _read_cache()
    markets = _market_ids(enabled_ids=enabled_ids)
    if not allow_stale and (
        data.get("version") != CACHE_VERSION or data.get("registry") != get_registry().version
        or any(data.get("expiry", {}).get(code, 0) <= time.time() for code in markets)
    ):
        return None
    return [item for item in data.get("stocks", []) if item["market"] in markets]


def _save_cache(stocks: list[dict], *, expiry: dict[str, float]):
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": CACHE_VERSION, "registry": get_registry().version, "expiry": expiry, "stocks": stocks}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=CACHE_FILE.parent, delete=False) as file:
        path = file.name
        try:
            json.dump(payload, file, ensure_ascii=False)
            file.close()
            os.replace(path, CACHE_FILE)
        finally:
            if os.path.exists(path):
                os.unlink(path)


def _catalog_options(definition) -> tuple[CatalogOptions, ...]:
    return tuple(CatalogOptions.model_validate(source.options) for source in definition.sources.get("catalog", ()))


def _fetch_eastmoney_catalog(market: str, options: CatalogOptions) -> list[dict]:
    def fetch_page(client, page):
        response = client.get(EASTMONEY_URL, params={
            **EASTMONEY_PARAMS, "fs": options.fs, "pn": str(page), "pz": str(PAGE_SIZE),
        })
        response.raise_for_status()
        payload = response.json().get("data")
        if not payload or not payload.get("diff"):
            raise ValueError("empty Eastmoney catalog page")
        return payload

    with httpx.Client(follow_redirects=True, headers=HEADERS, timeout=30) as client:
        first = fetch_page(client, 1)
        items = list(first["diff"])
        pages = (int(first.get("total") or 0) + PAGE_SIZE - 1) // PAGE_SIZE
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            for page in pool.map(lambda number: fetch_page(client, number), range(2, pages + 1)):
                items.extend(page["diff"])

    definition = get_market(market)
    if definition is None:
        return []
    result = []
    for item in items:
        try:
            symbol = normalize_with_rules(definition, str(item["f12"]))
        except ValueError:
            continue
        result.append({"symbol": symbol, "name": str(item["f14"]), "market": market,
                       "asset_type": infer_asset_type(str(item["f14"]), options.asset_type)})
    return result


def _fetch_from_akshare() -> list[dict]:
    """akshare 数据源（备用，可能有 SSL 问题）"""
    import akshare as ak

    df = ak.stock_info_a_code_name()
    stocks = []
    for _, row in df.iterrows():
        stocks.append({
            "symbol": str(row["code"]),
            "name": str(row["name"]),
            "market": "CN",
        })
    return stocks


def _fetch_etf_from_sina() -> list[dict]:
    """Independent CN ETF catalog fallback when Eastmoney is unavailable."""
    base = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."
    with httpx.Client(headers={"Referer": "https://finance.sina.com.cn/"}, timeout=10) as client:
        response = client.get(base + "getHQNodeStockCount", params={"node": "etf_hq_fund"})
        response.raise_for_status()
        total = int(response.json())
        def fetch_page(page):
            response = client.get(base + "getHQNodeData", params={
                "node": "etf_hq_fund", "page": page, "num": PAGE_SIZE,
                "sort": "symbol", "asc": 1,
            })
            response.raise_for_status()
            items = response.json()
            if not isinstance(items, list) or not items:
                raise ValueError("empty Sina ETF page")
            return [
                {"symbol": str(item["code"]), "name": str(item["name"]), "market": "CN", "asset_type": "etf"}
                for item in items
            ]
        pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            return [item for page in pool.map(fetch_page, range(1, pages + 1)) for item in page]


def _catalog_key(item: dict, options: tuple[CatalogOptions, ...]) -> str | None:
    if item.get("_partition"):
        return item["_partition"]
    # Existing on-disk catalogs have no partition marker.
    asset_type = infer_asset_type(item["name"], item.get("asset_type"))
    for option in options:
        if option.asset_type == asset_type:
            return option.fs
    if item["market"] == "CN":
        from src.platform.marketdata.cn_symbol import get_cn_exchange

        if get_cn_exchange(item["symbol"]) == "BJ" and len(options) >= 2:
            return options[1].fs
    return options[0].fs if options else None


def _fetch_partition(market: str, options: CatalogOptions) -> list[dict]:
    try:
        rows = _fetch_eastmoney_catalog(market, options)
        if rows:
            return rows
    except Exception as exc:
        logger.warning("%s catalog partition %s failed: %s", market, options.fs, exc)
    try:
        if options.fallback == "akshare":
            return _akshare_fallback().result(timeout=15)
        if options.fallback == "sina_etf":
            return _fetch_etf_from_sina()
    except Exception as exc:
        logger.warning("%s catalog fallback failed: %s", market, exc)
    return []


def _public_rows(rows):
    result = {}
    for row in rows:
        key = (row["market"], row["symbol"])
        current = result.get(key)
        if current is None or row["asset_type"] == "etf":
            result[key] = {k: v for k, v in row.items() if k != "_partition"}
    return list(result.values())


def refresh_stock_list(*, enabled_ids: Collection[str] | None = None) -> list[dict]:
    """Refresh only selected catalogs and keep the last good copy of any failed partition."""
    markets = _market_ids(enabled_ids=enabled_ids)
    if not markets:
        return []
    fresh = {}
    partitions = {}
    for definition in installed_markets():
        if definition.id in markets:
            options = partitions[definition.id] = _catalog_options(definition)
            fresh[definition.id] = {option.fs: _fetch_partition(definition.id, option) for option in options}
    with _CACHE_WRITE_LOCK:
        previous = _read_cache()
        prior_rows = previous.get("stocks", [])
        retained = [row for row in prior_rows if row["market"] not in markets]
        scoped = []
        expiry = previous.get("expiry", {}) if previous.get("registry") == get_registry().version else {}
        for market in sorted(markets):
            fetched = fresh[market]
            expiry[market] = time.time() + (CACHE_TTL if all(fetched.values()) else 300)
            scoped.extend(
                {**item, "_partition": part, "asset_type": infer_asset_type(item["name"], item.get("asset_type"))}
                for part, items in fetched.items() for item in items
            )
            failed = {part for part, items in fetched.items() if not items}
            scoped.extend(
                {**row, "asset_type": infer_asset_type(row["name"], row.get("asset_type"))}
                for row in prior_rows
                if row["market"] == market and _catalog_key(row, partitions[market]) in failed
            )
        _save_cache(retained + scoped, expiry=expiry)
    return _public_rows(scoped)


def get_stock_list(*, enabled_ids: Collection[str] | None = None) -> list[dict]:
    markets = _market_ids(enabled_ids=enabled_ids)
    cached = _load_cache(enabled_ids=markets)
    if cached is not None:
        return _public_rows([{**row, "asset_type": infer_asset_type(row["name"], row.get("asset_type"))} for row in cached])
    return refresh_stock_list(enabled_ids=markets)


def cached_security_catalog(enabled_ids: Collection[str]) -> list[dict]:
    """Read the local catalogue without disclosing queries to a data provider."""
    rows = _load_cache(enabled_ids=enabled_ids, allow_stale=True) or []
    return _public_rows([
        {**row, "asset_type": infer_asset_type(row["name"], row.get("asset_type"))} for row in rows
    ])


def _normalize_symbol(code: str, market: str) -> str:
    try:
        return normalize_symbol(code, market)
    except ValueError:
        return ""


def _realtime_search(query: str, market: str = "", limit: int = 20, *, enabled_ids=None) -> list[dict]:
    markets = _market_ids(market, enabled_ids)
    if not markets:
        return []
    options = [
        (definition.id, option) for definition in installed_markets() if definition.id in markets
        for option in _catalog_options(definition)
    ]
    try:
        with httpx.Client(timeout=5) as client:
            response = client.get("https://searchapi.eastmoney.com/api/suggest/get",
                                  params={"input": query, "type": 14, "count": limit * 5}, headers=HEADERS)
            response.raise_for_status()
            items = response.json().get("QuotationCodeTable", {}).get("Data") or []
    except Exception as exc:
        logger.warning("Live symbol search failed: %s", exc)
        return []

    results = {}
    for item in items:
        classification = (item.get("Classify") or "").strip()
        if classification in {"OTCFUND", "Bond", "Index"}:
            continue
        name = item.get("Name") or ""
        for code, option in options:
            label = item.get("SecurityTypeName") or ""
            if classification not in option.search_classes and not any(text in label for text in option.search_labels):
                continue
            asset_type = infer_asset_type(name)
            if classification == "Fund":
                if str(item.get("MktNum")) not in ("0", "1") or asset_type != "etf":
                    continue
            if classification == "UsStock":
                us_type = str(item.get("TypeUS") or "")
                if us_type and us_type not in ("1", "2", "3", "5"):
                    continue
                if us_type == "5":
                    asset_type = "etf"
            symbol = _normalize_symbol(item.get("Code", ""), code)
            if symbol:
                results.setdefault((code, symbol), {
                    "symbol": symbol, "name": name, "market": code, "asset_type": asset_type,
                })
        if len(results) >= limit:
            break
    return list(results.values())[:limit]


def search_stocks(
    query: str, market: str = "", limit: int = 20, *, enabled_ids: Collection[str] | None = None,
) -> list[dict]:
    """Prefer live search and fill remaining matches from scoped catalogs."""
    query = query.strip()
    markets = _market_ids(market, enabled_ids)
    if not query or not markets or limit < 1:
        return []
    try:
        codes = {ref.market: ref.symbol for ref in resolve_symbol(query, market or None)}
    except ValueError:
        codes = {}
    results = _realtime_search(query, market, limit, enabled_ids=markets)
    if len(results) >= limit:
        return results[:limit]

    # A working live lookup must not wait for a cold full catalog.
    cached = (_load_cache(allow_stale=True, enabled_ids=markets) or []) if results else get_stock_list(enabled_ids=markets)
    hits = {(row["market"], row["symbol"]): row for row in results}
    ranked = []
    query = query.upper()
    for row in cached:
        symbol, name = row["symbol"].upper(), row["name"].upper()
        if symbol.startswith(codes.get(row["market"], query)):
            ranked.append((0, row))
        elif query in name:
            ranked.append((1, row))
        elif query in symbol:
            ranked.append((2, row))
    for _, row in sorted(ranked, key=lambda ranked_row: ranked_row[0]):
        hits.setdefault((row["market"], row["symbol"]), {
            **{key: value for key, value in row.items() if key != "_partition"},
            "asset_type": infer_asset_type(row["name"], row.get("asset_type")),
        })
        if len(hits) >= limit:
            break
    return list(hits.values())
