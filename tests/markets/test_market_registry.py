"""Exercise shipped resources and a test market without extending provider registries."""

from datetime import date, datetime, time
from shutil import copytree
from zoneinfo import ZoneInfo

import httpx
import pytest
import yaml
from marketdata.vendors import kline, tencent
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.platform.marketdata import marketdata_client, stock_list
from src.platform.marketdata.models import MARKETS, MarketCode
from src.platform.markets import registry
from src.platform.markets.resolver import normalize_symbol, resolve_symbol
from src.platform.persistence import database, models
from src.platform.scheduling import exchange_calendar_data, trading_calendar


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    directory = tmp_path / "definitions"
    copytree(registry._DEFINITIONS_ROOT, directory)
    monkeypatch.setattr(registry, "_DEFINITIONS_ROOT", directory)
    monkeypatch.setattr(stock_list, "CACHE_FILE", tmp_path / "catalog.json")
    registry.get_registry.cache_clear()
    marketdata_client.reset_market_data()
    try:
        yield directory
    finally:
        registry.get_registry.cache_clear()
        marketdata_client.reset_market_data()


def _plugin(directory, **update):
    definition = {
        "schema": 1, "id": "ZZ", "names": {"zh-CN": "测试市场", "en-US": "Fixture Market"},
        "timezone": "Asia/Tokyo", "currency": "JPY", "asset_types": ["stock", "etf"],
        "symbol": {"normalizer": "digits", "width": 5, "prefixes": ["ZZ"], "suffixes": [".ZZ"]},
        "sources": {
            "catalog": [{"provider": "eastmoney", "options": {"fs": "m:999", "search_classes": ["ZZStock"]}}],
            "quote": [{"provider": "tencent", "options": {"prefix": "zz", "layout": "hk_equity"}}],
            "kline": [{"provider": "tencent", "options": {"prefix": "zz"}}],
        },
        "samples": [{"input": "700.ZZ", "symbol": "00700", "asset_type": "stock"},
                    {"input": "02800", "symbol": "02800", "asset_type": "etf"}],
    }
    definition.update(update)
    path = directory / "zz" / "market.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(definition, allow_unicode=True))
    registry.get_registry.cache_clear()
    return path


def test_builtins_declare_samples_and_namespace():
    markets = registry.installed_markets()
    assert {"CN", "HK", "US"}.issubset({item.id for item in markets if item.default_enabled})
    assert not registry.get_registry().errors
    for market in markets:
        for sample in market.samples:
            ref, = resolve_symbol(sample.input, market.id)
            assert (ref.symbol, ref.asset_type, ref.currency) == (sample.symbol, sample.asset_type, market.currency)
    with pytest.raises(ValueError, match="disagree"):
        normalize_symbol("700.HK", "US")
    with pytest.raises(ValueError, match="unknown market"):
        normalize_symbol("700", "JP")
    assert resolve_symbol("000001", "CN")[0].key == ("security", "CN", "000001")
    assert resolve_symbol("000001", "CN", kind="index")[0].key == ("index", "CN", "000001")
    assert normalize_symbol("SHY", "US") == "SHY"


def test_isolates_duplicate_mappings_conflicting_aliases_and_protocol_errors(workspace):
    initial = {item.id for item in registry.installed_markets()}
    path = _plugin(workspace)
    path.write_text(path.read_text() + "id: XX\n")
    assert registry.get_market("ZZ") is None
    assert "duplicate key" in registry.get_registry().errors["zz"]

    _plugin(workspace, aliases=["HK"])
    assert {"hk", "zz"}.issubset(registry.get_registry().errors)
    assert {item.id for item in registry.installed_markets()} == initial - {"HK"}

    _plugin(workspace, sources={"quote": [{"provider": "tencent", "options": {"url": "http://example.invalid"}}]})
    assert "Extra inputs" in registry.get_registry().errors["zz"]


def test_single_file_catalog_quote_and_bars(workspace, monkeypatch):
    installed = registry.installed_markets()
    path = _plugin(workspace)
    assert not registry.get_registry().errors
    assert MARKETS[MarketCode("ZZ")].timezone == "Asia/Tokyo"
    assert registry.get_market("ZZ").default_enabled is False

    engine = create_engine("sqlite://")
    models.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory.begin() as db:
        db.add_all([models.DataSource(name=kind, type=kind, provider="tencent", enabled=True)
                    for kind in ("quote", "kline")])
    monkeypatch.setattr(database, "SessionLocal", factory)

    catalog_requests = []

    def catalog_response(request):
        catalog_requests.append(request.url)
        if request.url.host.startswith("searchapi"):
            return httpx.Response(200, json={"QuotationCodeTable": {"Data": [
                {"Code": "700", "Name": "Fixture Equity", "Classify": "ZZStock"},
                {"Code": "00700", "Name": "Another Equity", "Classify": "HKStock"},
            ]}})
        assert request.url.params["fs"] == "m:999"
        return httpx.Response(200, json={"data": {"total": 1, "diff": [{"f12": "700", "f14": "Fixture Equity"}]}})

    httpx_client = httpx.Client
    monkeypatch.setattr(stock_list.httpx, "Client", lambda **kwargs: httpx_client(
        transport=httpx.MockTransport(catalog_response), **kwargs,
    ))
    assert stock_list.refresh_stock_list(enabled_ids={"ZZ"}) == [
        {"market": "ZZ", "symbol": "00700", "name": "Fixture Equity", "asset_type": "stock"}
    ]
    assert len(catalog_requests) == 1
    assert stock_list.get_stock_list(enabled_ids=set()) == []
    assert stock_list.search_stocks("700", enabled_ids={"ZZ"}) == [
        {"market": "ZZ", "symbol": "00700", "name": "Fixture Equity", "asset_type": "stock"}
    ]
    assert stock_list.search_stocks("700", market="HK", enabled_ids={"ZZ"}) == []
    assert len(catalog_requests) == 2

    def quote_response(url, **kwargs):
        calls = url.rsplit("=", 1)[-1].split(",")
        assert calls in (["zz00700"], ["hk00700"])
        fields = ["0"] * 50
        fields[1:7] = ["Fixture Equity", "00700", "55" if calls[0].startswith("zz") else "26", "21", "24", "100"]
        fields[30] = "20261217150000"
        return ('v_' + calls[0] + '="' + "~".join(fields) + '";').encode("gbk")

    monkeypatch.setattr(tencent, "market_get", quote_response)
    zz = marketdata_client.md_quote_rows(["700.ZZ"], "ZZ")[0]
    hk = marketdata_client.md_quote_rows(["700.HK"], "HK")[0]
    assert (zz["market"], zz["symbol"], zz["current_price"]) == ("ZZ", "00700", 55)
    assert (hk["market"], hk["symbol"], hk["current_price"]) == ("HK", "00700", 26)
    assert zz["source_timestamp"].endswith("+09:00")

    calls = []

    def bars_response(code, count):
        calls.append((code, count))
        return [kline.Bar("2026-12-17", open=24, high=56, close=55, low=24)]

    monkeypatch.setattr(kline, "fetch_tencent_kline_raw", bars_response)
    client = marketdata_client.get_market_data()
    assert client.klines("00700", market="ZZ", days=58)[0].close == 55
    assert calls == [("zz00700", 58)]

    path.unlink()
    registry.get_registry.cache_clear()
    assert marketdata_client.md_quote_rows(["00700"], "ZZ") == []
    assert stock_list.get_stock_list(enabled_ids={"ZZ"}) == []
    assert registry.installed_markets() == installed


def test_optional_annual_calendar_inherits_declared_zone(workspace, tmp_path, monkeypatch):
    _plugin(workspace, calendar={"id": "fixture", "sessions": [["09:30", "12:00"], ["13:00", "16:00"]]})
    directory = tmp_path / "calendars"
    fixture = directory / "fixture"
    fixture.mkdir(parents=True)
    (fixture / "2026.yaml").write_text(
        'source: fixture\nholidays: ["2026-12-25"]\nearly_closes: {"2026-12-24": "12:00"}\n'
    )
    monkeypatch.setattr(exchange_calendar_data, "_ROOT", directory)
    exchange_calendar_data._load.cache_clear()
    try:
        assert trading_calendar.calendar_known("ZZ", date(2026, 12, 24))
        assert not trading_calendar.is_trading_day("ZZ", date(2026, 12, 25))
        assert not trading_calendar.calendar_known("ZZ", date(2027, 1, 4))
        sessions = trading_calendar.trading_sessions("ZZ", date(2026, 12, 24))
        assert [(s.start, s.end) for s in sessions] == [(time(9, 30), time(12))]
        assert trading_calendar.market_status("ZZ", datetime(2026, 12, 24, 13, tzinfo=ZoneInfo("Asia/Tokyo"))) == "after_hours"
    finally:
        exchange_calendar_data._load.cache_clear()
