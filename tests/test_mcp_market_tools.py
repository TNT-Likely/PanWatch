import json
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.modules.administration import mcp_market_tools
from src.platform.persistence.models import MCPCallLog

from test_mcp_server import _create_pat, _rpc, client_and_session


def _call(client, token, name, arguments):
    return client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": name, "arguments": arguments}),
        headers={"Authorization": f"Bearer {token}"},
    )


def _body(response) -> dict:
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    text = result["content"][0]["text"]
    assert result["isError"] is False, text
    return json.loads(text.split("\n", 1)[1])


def test_market_reads_reuse_existing_sources(client_and_session, monkeypatch):
    client, _ = client_and_session
    token = _create_pat(client)
    calls = []

    def capital(symbol, market):
        calls.append(("flow", symbol, market))
        return SimpleNamespace(
            symbol=symbol,
            name="贵州茅台",
            main_net_inflow=100.0,
            main_net_inflow_pct=1.5,
            super_net_inflow=40.0,
            big_net_inflow=60.0,
            mid_net_inflow=-10.0,
            small_net_inflow=-20.0,
            main_net_5d=300.0,
        )

    def news(symbol, since_hours):
        calls.append(("news", symbol, since_hours))
        return [
            SimpleNamespace(
                title="茅台新闻",
                source="eastmoney_news",
                publish_time=datetime(2026, 11, 1, tzinfo=timezone.utc),
                url="https://example.com/news",
                importance=1,
                symbols=[symbol],
                content="摘要",
            )
        ]

    def announcements(symbol, market, since_days):
        calls.append(("ann", symbol, market, since_days))
        return [
            SimpleNamespace(
                source="eastmoney",
                external_id="AN20260101001",
                event_type="earnings",
                title="年度报告",
                publish_time=datetime(2026, 3, 1, tzinfo=timezone.utc),
                symbols=[symbol],
                importance=2,
                url="https://example.com/ann",
            )
        ]

    def northbound():
        calls.append(("north",))
        return [SimpleNamespace(date="2026-11-28", time="15:00", hgt_net=1.2, sgt_net=None, total_net=None)]

    monkeypatch.setattr("src.modules.administration.mcp_market_tools.fetch_capital_flow", capital)
    monkeypatch.setattr("src.modules.administration.mcp_market_tools.fetch_stock_news", news)
    monkeypatch.setattr("src.modules.administration.mcp_market_tools.fetch_announcements", announcements)
    monkeypatch.setattr("src.modules.administration.mcp_market_tools.fetch_northbound", northbound)

    flow = _body(_call(client, token, "get_capital_flow", {"symbol": "600519"}))
    assert flow["capital_flow"]["main_net_inflow"] == 100.0
    articles = _body(_call(client, token, "get_stock_news", {"symbol": "600519", "market": "CN", "limit": 5}))
    assert articles["items"][0]["title"] == "茅台新闻"
    filings = _body(_call(client, token, "get_stock_announcements", {"symbol": "600519", "since_days": 7}))
    assert filings["items"][0]["external_id"] == "AN20260101001"
    north = _body(_call(client, token, "get_northbound_flow", {}))
    assert north["items"][0]["hgt_net"] == 1.2
    assert north["items"][0]["unit"] == "亿元"

    blocked = _call(client, token, "get_capital_flow", {"symbol": "AAPL", "market": "US"})
    assert blocked.json()["result"]["isError"] is True
    blocked_ann = _call(client, token, "get_stock_announcements", {"symbol": "00700", "market": "HK"})
    assert blocked_ann.json()["result"]["isError"] is True
    assert ("flow", "AAPL", "US") not in calls
    assert not any(call[0] == "ann" and call[2] == "HK" for call in calls)


@pytest.mark.parametrize(
    ("arguments", "symbol", "market"),
    [
        ({"symbol": "00700.HK"}, "00700", "HK"),
        ({"symbol": "AAPL.US"}, "AAPL", "US"),
        ({"symbol": "700.HK", "market": "  "}, "00700", "HK"),
        ({"symbol": "600519", "market": "  "}, "600519", "CN"),
        ({"symbol": "AAPL", "market": "美股"}, "AAPL", "US"),
    ],
)
def test_stock_news_resolves_market_before_default(client_and_session, monkeypatch, arguments, symbol, market):
    client, _ = client_and_session
    token = _create_pat(client)
    calls = []

    def news(code, since_hours):
        calls.append(code)
        return []

    monkeypatch.setattr("src.modules.administration.mcp_market_tools.fetch_stock_news", news)
    result = _body(_call(client, token, "get_stock_news", arguments))
    assert (result["symbol"], result["market"]) == (symbol, market)
    assert calls == [symbol]


def test_stock_news_rejects_conflicting_market(client_and_session, monkeypatch):
    client, _ = client_and_session
    token = _create_pat(client)
    monkeypatch.setattr(
        "src.modules.administration.mcp_market_tools.fetch_stock_news",
        lambda *_: pytest.fail("conflicting markets must not reach the news provider"),
    )

    response = _call(client, token, "get_stock_news", {"symbol": "00700.HK", "market": "CN"})
    result = response.json()["result"]
    assert result["isError"] is True
    assert "symbol 与 market 不一致" in result["content"][0]["text"]


def test_market_failure_keeps_redacted_audit_details(client_and_session, monkeypatch):
    client, session_factory = client_and_session
    token = _create_pat(client)

    def unavailable(_symbol, _market):
        raise RuntimeError(f"upstream timeout api_key=synthetic-value Authorization: Bearer {token}")

    monkeypatch.setattr("src.modules.administration.mcp_market_tools.fetch_capital_flow", unavailable)
    response = _call(client, token, "get_capital_flow", {
        "symbol": "600519", "apiKey": "synthetic-value", "extra": token,
    })
    result = response.json()["result"]
    assert result["isError"] is True
    assert "资金流向数据暂时不可用" in result["content"][0]["text"]
    with session_factory() as db:
        log = db.query(MCPCallLog).one()
        assert log.status == "error"
        assert log.args_summary == "symbol=600519, apiKey=[redacted], extra=[redacted]"
        assert "RuntimeError: upstream timeout" in log.error_message
        assert "synthetic-value" not in log.error_message
        assert token not in log.error_message


def _bars(*rows):
    return [SimpleNamespace(date=d, open=c - 1, high=c + 1, low=c - 2, close=c, volume=1000.0) for d, c in rows]


def _ny(*args):
    from zoneinfo import ZoneInfo

    return datetime(*args, tzinfo=ZoneInfo("America/New_York"))


def _hkt(*args):
    from zoneinfo import ZoneInfo

    return datetime(*args, tzinfo=ZoneInfo("Asia/Hong_Kong"))


def _freeze_market_now(monkeypatch, now):
    """Fix only the clock; the close-time lookup stays real."""
    real = mcp_market_tools._market_now
    monkeypatch.setattr(mcp_market_tools, "_market_now", lambda market: real(market, now))


def _patch_kline(monkeypatch, bars, now, calls=None):
    def fetch(symbol, market, days, min_count):
        if calls is not None:
            calls.append((symbol, market, days, min_count))
        return bars, "tencent"

    monkeypatch.setattr(mcp_market_tools, "fetch_klines", fetch)
    _freeze_market_now(monkeypatch, now)


def _engine_client(primary_bars, backup_bars):
    """The real kline engine and client method, fed by a primary and a backup fake vendor."""
    from marketdata.cache import TTLCache
    from marketdata.client import MarketData
    from marketdata.defaults import InMemoryMetricsSink
    from marketdata.engine import Engine
    from marketdata.ports import SourceConfig

    class Vendor:
        supports_markets = {"US"}

        def __init__(self, bars):
            self.bars, self.calls = bars, 0

        def fetch(self, symbols, config):
            self.calls += 1
            return list(self.bars)

    primary, backup = Vendor(primary_bars), Vendor(backup_bars)
    engine = Engine(
        datatype="kline", vendors={"tencent": primary, "eastmoney": backup},
        config=SimpleNamespace(
            sources_for=lambda datatype, market: [SourceConfig("tencent", priority=1), SourceConfig("eastmoney", priority=2)]
        ),
        metrics=InMemoryMetricsSink(), cache=TTLCache(default_ttl_sec=0.0), default_ttl=0.0,
    )
    holder = SimpleNamespace(_kline_engine=engine)
    return primary, backup, lambda: SimpleNamespace(
        klines_with_vendor=lambda symbol, **kwargs: MarketData.klines_with_vendor(holder, symbol, **kwargs)
    )


def _get_kline(client, token, arguments):
    return _body(_call(client, token, "get_kline", arguments))


def test_get_kline_returns_latest_completed_bar_with_source(client_and_session, monkeypatch):
    client, _ = client_and_session
    token = _create_pat(client)
    calls = []
    # 周一盘中：12-21 的K线尚未定稿，默认应返回 12-18
    bars = _bars(("2026-12-21", 730.0), ("2026-12-17", 719.14), ("2026-12-18", 727.39))
    _patch_kline(monkeypatch, bars, _ny(2026, 12, 21, 10, 30), calls)

    result = _get_kline(client, token, {"symbol": "SPY", "market": "US"})
    assert result["source"] == "tencent"
    assert result["timeframe"] == "day"
    assert [(i["date"], i["close"], i["completed"]) for i in result["items"]] == [("2026-12-18", 727.39, True)]
    # 多取 5 根；至少要 limit + 1 根，主源只回当日盘中一根时才会去试备用源
    assert calls == [("SPY", "US", 6, 2)]

    live = _get_kline(client, token, {"symbol": "SPY", "market": "US", "limit": 3, "include_unfinished": True})
    assert [(i["date"], i["completed"]) for i in live["items"]] == [
        ("2026-12-17", True), ("2026-12-18", True), ("2026-12-21", False),
    ]


def test_get_kline_today_counts_as_completed_after_close(client_and_session, monkeypatch):
    client, _ = client_and_session
    token = _create_pat(client)
    _patch_kline(monkeypatch, _bars(("2026-12-18", 727.39), ("2026-12-21", 730.0)), _ny(2026, 12, 21, 16, 5))

    result = _get_kline(client, token, {"symbol": "SPY", "market": "US"})
    assert [(i["date"], i["completed"]) for i in result["items"]] == [("2026-12-21", True)]


@pytest.mark.parametrize(
    ("market", "day", "close"),
    [
        ("US", date(2026, 12, 24), time(13, 0)),  # 圣诞前夜半日市
        ("HK", date(2026, 12, 31), time(12, 0)),  # 元旦前夕半日市
        ("CN", date(2026, 12, 21), time(15, 0)),
        ("US", date(2026, 12, 21), time(16, 0)),  # 常规交易日
        ("US", date(2026, 12, 25), time(16, 0)),  # 休市日退回常规收盘时间
        ("US", date(2099, 1, 5), time(16, 0)),  # 该年交易所日历尚未发布
    ],
)
def test_session_close_honors_published_early_closes(market, day, close):
    assert mcp_market_tools._session_close(market, day) == close


@pytest.mark.parametrize(
    ("market", "symbol", "now", "expected"),
    [
        ("US", "SPY", _ny(2026, 12, 24, 13, 5), ("2026-12-24", True)),  # 13:00 提前收盘后就是最近一根已定稿
        ("US", "SPY", _ny(2026, 12, 24, 12, 30), ("2026-12-23", True)),  # 半日市盘中仍未定稿
        ("HK", "00700", _hkt(2026, 12, 31, 12, 5), ("2026-12-31", True)),  # 12:00 提前收盘
    ],
)
def test_get_kline_completes_half_day_at_published_early_close(client_and_session, monkeypatch, market, symbol, now, expected):
    client, _ = client_and_session
    token = _create_pat(client)
    yesterday = (now.date() - timedelta(days=1)).isoformat()
    _patch_kline(monkeypatch, _bars((yesterday, 726.0), (now.date().isoformat(), 730.0)), now)

    result = _get_kline(client, token, {"symbol": symbol, "market": market})

    assert [(i["date"], i["completed"]) for i in result["items"]] == [expected]


def test_get_kline_falls_back_when_primary_only_has_live_bar(client_and_session, monkeypatch):
    client, _ = client_and_session
    token = _create_pat(client)
    # 主源只有当日盘中这一根，备用源有已收盘的K线
    primary, backup, get_market_data = _engine_client(
        _bars(("2026-12-21", 730.0)), _bars(("2026-12-17", 719.14), ("2026-12-18", 727.39), ("2026-12-21", 731.0))
    )
    monkeypatch.setattr("src.platform.marketdata.marketdata_client.get_market_data", get_market_data)
    _freeze_market_now(monkeypatch, _ny(2026, 12, 21, 10, 30))

    result = _get_kline(client, token, {"symbol": "SPY", "market": "US"})

    assert result["source"] == "eastmoney"
    assert [(i["date"], i["close"], i["completed"]) for i in result["items"]] == [("2026-12-18", 727.39, True)]
    assert (primary.calls, backup.calls) == (1, 1)


def test_get_kline_keeps_primary_when_it_has_enough_completed_bars(client_and_session, monkeypatch):
    client, _ = client_and_session
    token = _create_pat(client)
    primary, backup, get_market_data = _engine_client(
        _bars(("2026-12-17", 719.14), ("2026-12-18", 727.39), ("2026-12-21", 731.0)), _bars(("2026-12-18", 1.0))
    )
    monkeypatch.setattr("src.platform.marketdata.marketdata_client.get_market_data", get_market_data)
    _freeze_market_now(monkeypatch, _ny(2026, 12, 21, 10, 30))

    result = _get_kline(client, token, {"symbol": "SPY", "market": "US"})

    assert result["source"] == "tencent"
    assert [(i["date"], i["completed"]) for i in result["items"]] == [("2026-12-18", True)]
    assert (primary.calls, backup.calls) == (1, 0)


@pytest.mark.parametrize(
    ("arguments", "bars", "message"),
    [
        ({"symbol": "SPY", "market": "US", "limit": 0}, [], "limit 必须在 1 到 250 之间"),
        ({"symbol": "SPY", "market": "US"}, [], "未获取到 US:SPY 的日K线"),
        ({"symbol": "SPY", "market": "US"}, _bars(("2026-12-21", 730.0)), "暂无已完成的日K线"),
    ],
)
def test_get_kline_errors(client_and_session, monkeypatch, arguments, bars, message):
    client, _ = client_and_session
    token = _create_pat(client)
    _patch_kline(monkeypatch, bars, _ny(2026, 12, 21, 10, 30))

    result = _call(client, token, "get_kline", arguments).json()["result"]
    assert result["isError"] is True
    assert message in result["content"][0]["text"]
