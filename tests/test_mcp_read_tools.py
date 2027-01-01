"""Read-only domain MCP tools tests (in-memory DB, zero network)."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.platform.persistence.models import (
    Account,
    AnalysisHistory,
    MarketScanSnapshot,
    NotifyChannel,
    PaperTradingPosition,
    Position,
    PriceAlertDelivery,
    PriceAlertHit,
    PriceAlertRule,
    Stock,
)
from test_mcp_server import _create_pat, _rpc, client_and_session  # noqa: F401


def _call(client, token, name, arguments=None):
    return client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": name, "arguments": arguments or {}}),
        headers={"Authorization": f"Bearer {token}"},
    )


def _ok(resp) -> dict:
    assert resp.status_code == 200, resp.text
    res = resp.json()["result"]
    assert res["isError"] is False, res
    return json.loads(res["content"][0]["text"].split("\n", 1)[1])


def test_read_domain_tools_and_secret_redaction(client_and_session, monkeypatch):
    client, TestSession = client_and_session
    token = _create_pat(client, name="reader")

    with TestSession() as db:
        acc = Account(name="招商证券", available_funds=50000.0, enabled=True)
        stock = Stock(symbol="600519", name="贵州茅台", market="CN", asset_type="stock")
        db.add_all([acc, stock])
        db.flush()
        db.add(Position(account_id=acc.id, stock_id=stock.id, quantity=100, cost_price=1500.0, trading_style="long"))
        db.add(PaperTradingPosition(stock_symbol="AAPL", stock_name="Apple", stock_market="US", quantity=10, entry_price=210.0, current_price=220.0, status="open"))
        db.add(PriceAlertRule(stock_id=stock.id, name="茅台突破", enabled=True, condition_group={"op": "and", "items": [{"type": "price", "op": ">=", "value": 1800}]}))
        db.add(NotifyChannel(name="私有飞书", type="lark", config={"webhook": "https://open.feishu.cn/hook/secret-xyz"}, enabled=True, is_default=True))
        db.add(AnalysisHistory(agent_name="tradingagents", stock_symbol="600519", analysis_date=datetime.now(timezone.utc).date().isoformat(), title="茅台深度研究", content="核心结论：看多。api_key=sk-secret99999 不应泄露。", raw_data={"market": "CN"}))
        db.commit()

    monkeypatch.setattr("src.modules.administration.mcp_read_tools.fetch_stock_catalog", lambda q, m, limit: [{"symbol": "600519", "name": "贵州茅台", "market": "CN", "asset_type": "stock"}])
    monkeypatch.setattr("src.modules.administration.mcp_read_tools.fetch_fundamentals", lambda sym, mkt: [SimpleNamespace(symbol=sym, market=mkt, pe_ttm=22.5)])

    assert _ok(_call(client, token, "search_stocks", {"query": "茅台"}))["items"][0]["symbol"] == "600519"
    assert {m["market"] for m in _ok(_call(client, token, "get_market_status"))["markets"]} == {"CN", "HK", "US"}
    assert _ok(_call(client, token, "get_stock_fundamentals", {"symbol": "600519"}))["fundamentals"]["pe_ttm"] == 22.5

    channels = _ok(_call(client, token, "get_notification_channels"))
    assert channels["items"][0]["name"] == "私有飞书" and "secret-xyz" not in json.dumps(channels)
    assert _ok(_call(client, token, "list_accounts"))["items"][0]["position_count"] == 1
    pos = _ok(_call(client, token, "list_positions", {"scope": "all"}))
    assert len(pos["live_positions"]) == 1 and len(pos["paper_positions"]) == 1
    assert _ok(_call(client, token, "list_price_alerts", {"symbol": "600519"}))["count"] == 1
    assert _ok(_call(client, token, "get_monitoring_health"))["total_rules"] == 1

    reports = _ok(_call(client, token, "list_analysis_reports", {"symbol": "600519"}))
    assert reports["count"] == 1 and "sk-secret99999" not in json.dumps(reports)
    full = _ok(_call(client, token, "get_analysis_report", {"report_id": reports["items"][0]["id"]}))
    assert "[redacted]" in full["report"]["content"] and "sk-secret99999" not in full["report"]["content"]


def test_price_alerts_report_filtered_totals_and_reach_the_oldest_rule(client_and_session):
    client, TestSession = client_and_session
    token = _create_pat(client)
    with TestSession() as db:
        cn = Stock(symbol="600519", name="贵州茅台", market="CN")
        hk = Stock(symbol="00700", name="腾讯控股", market="HK")
        db.add_all([cn, hk])
        db.flush()
        for number in range(1, 53):
            db.add(PriceAlertRule(
                stock_id=cn.id if number <= 40 else hk.id, name=f"Rule {number}",
                enabled=number % 4 != 0, updated_at=datetime(2026, 12, 1),
            ))
        db.commit()

    def page(**args):
        return _ok(_call(client, token, "list_price_alerts", args))

    response = _call(client, token, "list_price_alerts")
    first = _ok(response)
    summary = response.json()["result"]["content"][0]["text"].splitlines()[0]
    assert "52" in summary and "39" in summary and "offset=20" in summary
    assert first["count"] == len(first["items"]) == first["limit"] == 20
    assert first["total"] == 52 and first["enabled_count"] == 39
    assert first["offset"] == 0 and first["has_more"] and first["next_offset"] == 20

    full = page(limit=50)
    last = page(limit=50, offset=full["next_offset"])
    assert full["count"] == 50 and full["total"] == last["total"] == 52
    assert last["offset"] == 50 and last["count"] == 2
    assert not last["has_more"] and last["next_offset"] is None
    assert [r["name"] for r in full["items"] + last["items"]] == [f"Rule {n}" for n in range(52, 0, -1)]

    enabled = page(enabled=True)
    assert enabled["total"] == enabled["enabled_count"] == 39 and enabled["has_more"]
    disabled = page(symbol="700.HK", enabled=False, limit=2, offset=1)
    assert (disabled["total"], disabled["enabled_count"], disabled["count"]) == (3, 0, 2)
    assert [r["name"] for r in disabled["items"]] == ["Rule 48", "Rule 44"]
    assert not disabled["has_more"] and disabled["next_offset"] is None
    for market, total in (("CN", 40), ("US", 0)):
        empty = page(market=market, offset=50)
        assert empty["total"] == total and empty["count"] == 0 and empty["items"] == []
        assert not empty["has_more"] and empty["next_offset"] is None


@pytest.mark.parametrize("offset", [-1, True, 2.5, "bad"])
def test_price_alerts_reject_invalid_offsets(client_and_session, offset):
    client, _ = client_and_session
    result = _call(client, _create_pat(client), "list_price_alerts", {"offset": offset}).json()["result"]
    assert result["isError"] and "offset" in result["content"][0]["text"]


def test_market_overview_opportunities_diagnostics_and_alert_hits(client_and_session, monkeypatch, portfolio_fx):
    client, TestSession = client_and_session
    token = _create_pat(client, name="analyst")

    with TestSession() as db:
        acc = Account(name="主账户", available_funds=20000.0, enabled=True)
        s1 = Stock(symbol="600519", name="贵州茅台", market="CN", asset_type="stock")
        s2 = Stock(symbol="AAPL", name="Apple", market="US", asset_type="stock")
        db.add_all([acc, s1, s2])
        db.flush()
        db.add_all([
            Position(account_id=acc.id, stock_id=s1.id, quantity=100, cost_price=1500.0, trading_style="long"),
            Position(account_id=acc.id, stock_id=s2.id, quantity=10, cost_price=200.0, trading_style="swing"),
            PaperTradingPosition(stock_symbol="00700", stock_name="腾讯控股", stock_market="HK", quantity=100, entry_price=380.0, current_price=400.0, unrealized_pnl=2000.0, status="open"),
            MarketScanSnapshot(snapshot_date="2026-12-14", stock_symbol="300750", stock_market="CN", stock_name="宁德时代", source="scan", score_seed=88.0, quote={"price": 250.0, "change_pct": 3.5}),
        ])
        rule = PriceAlertRule(stock_id=s1.id, name="茅台跌破提醒", enabled=True, condition_group={"op": "and", "items": [{"type": "price", "op": "<=", "value": 1550}]})
        db.add(rule)
        db.flush()
        hit = PriceAlertHit(rule_id=rule.id, stock_id=s1.id, trigger_time=datetime.now(timezone.utc).replace(tzinfo=None), trigger_snapshot={"price": 1540.0}, notify_success=True, notify_error="")
        db.add(hit)
        db.flush()
        db.add(PriceAlertDelivery(hit_id=hit.id, channel_key="lark:1", event_id="evt-1", title="茅台提醒", content="触发价格 1540", status="sent"))
        db.commit()
        rule_id = rule.id

    monkeypatch.setattr("src.modules.administration.mcp_read_tools.fetch_index_quotes", lambda syms: [{"symbol": "000001", "current_price": 3400.0, "change_pct": 0.85, "change_amount": 28.5}])
    monkeypatch.setattr("src.modules.administration.mcp_read_tools.fetch_discovery_data", lambda m, l: ([{"code": "BK01", "name": "半导体", "change_pct": 2.4, "turnover": 1.2e10}], [{"symbol": "600519", "market": "CN", "name": "贵州茅台", "price": 1560.0, "change_pct": 1.2, "turnover": 5e9}]))
    overview = _ok(_call(client, token, "get_market_overview", {"market": "CN", "hot_limit": 5}))
    assert overview["discovery_source"] == "live" and overview["indices"][0]["price"] == 3400.0 and len(overview["hot_boards"]) == 1

    monkeypatch.setattr("src.modules.administration.mcp_read_tools.fetch_discovery_data", lambda m, l: (_ for _ in ()).throw(RuntimeError("upstream down")))
    fallback = _ok(_call(client, token, "get_market_overview", {"market": "CN"}))
    assert fallback["discovery_source"] == "snapshot" and fallback["hot_stocks"][0]["symbol"] == "300750"

    monkeypatch.setattr("src.modules.administration.mcp_read_tools.fetch_opportunities_data", lambda **kw: {"candidates": {"items": [{"stock_symbol": "510300", "stock_market": "CN", "stock_name": "沪深300ETF", "score": 82.5, "strategy": "momentum", "action": "watch", "status": "active", "snapshot_date": "2026-12-14", "reason": "放量突破"}]}, "signals": {"items": [{"stock_symbol": "510300", "stock_market": "CN", "stock_name": "沪深300ETF", "score": 82.5, "strategy_code": "momentum", "signal": "buy", "risk_level": "medium", "snapshot_date": "2026-12-14"}]}})
    opps = _ok(_call(client, token, "list_opportunities", {"market": "CN", "min_score": 70}))
    assert opps["candidate_count"] == 1 and opps["signal_count"] == 1 and opps["candidates"][0]["symbol"] == "510300"

    monkeypatch.setattr("src.modules.administration.mcp_read_tools.fetch_quotes", lambda stocks: {
        ("CN", "600519"): {"current_price": 1600.0}, ("US", "AAPL"): {"current_price": 210.0},
    })
    diag_live = _ok(_call(client, token, "get_portfolio_diagnostics", {"scope": "live"}))
    assert diag_live["diagnostics"]["position_count"] == 2 and diag_live["cash_cny"] == 20000.0 and diag_live["exposure_pct"] > 0
    diag_paper = _ok(_call(client, token, "get_portfolio_diagnostics", {"scope": "paper"}))
    assert diag_paper["diagnostics"]["position_count"] == 1

    hits_today = _ok(_call(client, token, "list_alert_hits"))
    assert hits_today["count"] == 1 and hits_today["items"][0]["delivery_count"] == 1
    hits_rule = _ok(_call(client, token, "list_alert_hits", {"rule_id": rule_id, "today_only": False}))
    assert hits_rule["count"] == 1 and hits_rule["items"][0]["symbol"] == "600519"

    caps = client.get("/api/pats/mcp-capabilities").json()
    assert caps["read_tool_count"] == 24 and caps["write_tool_count"] == 10 and caps["prompt_count"] == 4
    selftest = client.post("/api/pats/mcp-self-test").json()
    assert selftest["ok"] is True and selftest["read_tool_count"] == 24 and selftest["sample_tool"] == "get_market_status"


def test_mcp_report_market_prefers_stock_market_column():
    from types import SimpleNamespace
    from src.modules.administration.mcp_read_tools import _report_market

    assert _report_market(SimpleNamespace(stock_market="HK", raw_data={})) == "HK"
    assert _report_market(SimpleNamespace(stock_market="", raw_data={"stock_market": "us"})) == "US"
    assert _report_market(SimpleNamespace(stock_market="", raw_data={})) is None
