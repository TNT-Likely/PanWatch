"""Read-only domain MCP tools tests (in-memory DB, zero network)."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

from src.platform.persistence.models import (
    Account,
    AnalysisHistory,
    NotifyChannel,
    PaperTradingPosition,
    Position,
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
