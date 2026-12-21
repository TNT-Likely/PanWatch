"""Saved analysis report MCP tools (in-memory DB, zero network)."""

import json

import pytest

from src.modules.administration.mcp_read_tools import _mask_report_text
from src.platform.persistence.models import AnalysisHistory, MCPCallLog
from test_mcp_server import _create_pat, _rpc, client_and_session  # noqa: F401


def _call(client, token, name, arguments):
    return client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": name, "arguments": arguments}),
        headers={"Authorization": f"Bearer {token}"},
    )


def _data(response) -> dict:
    result = response.json()["result"]
    assert not result["isError"], result
    return json.loads(result["content"][0]["text"].split("\n", 1)[1])


def _error(response) -> str:
    result = response.json()["result"]
    assert result["isError"]
    return result["content"][0]["text"]


def _seed(session, *rows):
    with session() as db:
        for row in rows:
            db.add(AnalysisHistory(**row))
        db.commit()


def test_read_saved_analysis_with_redaction(client_and_session):
    client, session = client_and_session
    token = _create_pat(client)
    _seed(session, dict(
        agent_name="daily_report", stock_symbol="*", analysis_date="2026-01-05", title="Example report",
        content="Synthetic result, Bearer fake.test.credential, webhook https://open.feishu.cn/hook/secret-hook-1",
    ))

    # An exact date keeps the lookup independent of the wall clock.
    listed = _data(_call(client, token, "list_analysis_reports",
                         {"agent_name": "daily_report", "symbol": "*", "analysis_date": "2026-01-05"}))
    report = _data(_call(client, token, "get_analysis_report", {"report_id": listed["items"][0]["id"]}))["report"]
    assert "fake.test.credential" not in json.dumps(listed) and "secret-hook-1" not in json.dumps(listed)
    assert report["content"] == "Synthetic result, [redacted], webhook https://open.feishu.cn/hook/***"
    with session() as db:
        rows = {row.tool_name: row for row in db.query(MCPCallLog).all()}
        assert "agent_name=daily_report" in rows["list_analysis_reports"].args_summary
        assert f"report_id={report['id']}" in rows["get_analysis_report"].args_summary


def test_report_error_keeps_redacted_audit_diagnostics(client_and_session):
    client, session = client_and_session
    token = _create_pat(client)
    response = _call(client, token, "get_analysis_report", {
        "agent_name": "daily_report", "analysis_date": "2026-02-30", "api_key": "synthetic-audit-only",
    })
    assert response.status_code == 200
    assert "YYYY-MM-DD" in _error(response)
    with session() as db:
        row = db.query(MCPCallLog).one()
        assert "agent_name=daily_report" in row.args_summary
        assert "api_key=[redacted]" in row.args_summary
        assert "synthetic-audit-only" not in row.args_summary
        assert "YYYY-MM-DD" in row.error_message


def test_get_latest_market_report_and_cap_content(client_and_session):
    client, session = client_and_session
    token = _create_pat(client)
    _seed(session, *[
        dict(agent_name="daily_report", stock_symbol=symbol, analysis_date=day, title="Synthetic report", content="A" * 600)
        for symbol, day in [("*", "2026-01-05"), ("*:degraded", "2026-01-06"), ("AAPL", "2026-01-07")]
    ])
    response = _call(client, token, "get_analysis_report", {"agent_name": "daily_report", "max_chars": 500})
    # An agent name alone asks for its latest whole-instance report; the newer per-stock report is not picked.
    report = _data(response)["report"]
    assert report["symbol"] == "*:degraded" and report["degraded"] is True
    assert report["truncated"] is True
    assert len(report["content"]) == 500


def test_list_reports_filter_by_date_and_market_scope(client_and_session):
    client, session = client_and_session
    token = _create_pat(client)
    _seed(session,
        dict(agent_name="daily_report", stock_symbol="*", analysis_date="2026-01-05", content="market day 5"),
        dict(agent_name="daily_report", stock_symbol="*", analysis_date="2026-01-06", content="market day 6"),
        dict(agent_name="premarket_outlook", stock_symbol="*", analysis_date="2026-01-06", content="premarket day 6"),
        dict(agent_name="tradingagents", stock_symbol="600519", stock_market="CN", analysis_date="2026-01-06", content="stock day 6"),
        dict(agent_name="daily_report", stock_symbol="*:degraded", analysis_date="2026-01-07", content="limited day 7"),
    )

    def symbols(arguments):
        return [(item["agent_name"], item["symbol"], item["analysis_date"], item["degraded"]) for item in _data(_call(client, token, "list_analysis_reports", arguments))["items"]]

    # Dates far outside the default 30-day window stay reachable, and the date replaces the window.
    that_day = _data(_call(client, token, "list_analysis_reports", {"analysis_date": "2026-01-06"}))
    assert that_day["count"] == 3 and that_day["analysis_date"] == "2026-01-06"
    # Newest first: same-date rows fall back to the later insert (higher id).
    assert symbols({"analysis_date": "2026-01-06"}) == [
        ("tradingagents", "600519", "2026-01-06", False),
        ("premarket_outlook", "*", "2026-01-06", False),
        ("daily_report", "*", "2026-01-06", False),
    ]
    # symbol="*" keeps whole-instance reports only and flags a degraded one.
    assert symbols({"symbol": "*", "analysis_date": "2026-01-06"}) == [
        ("premarket_outlook", "*", "2026-01-06", False), ("daily_report", "*", "2026-01-06", False),
    ]
    assert symbols({"agent_name": "daily_report", "symbol": "*", "analysis_date": "2026-01-07"}) == [("daily_report", "*:degraded", "2026-01-07", True)]
    assert symbols({"agent_name": "daily_report", "symbol": "*", "analysis_date": "2026-01-05"}) == [("daily_report", "*", "2026-01-05", False)]
    assert "YYYY-MM-DD" in _error(_call(client, token, "list_analysis_reports", {"analysis_date": "2026-13-01"}))


def test_get_report_by_agent_date_or_symbol(client_and_session):
    client, session = client_and_session
    token = _create_pat(client)
    _seed(session,
        dict(agent_name="premarket_outlook", stock_symbol="*", analysis_date="2026-01-05", content="outlook 5"),
        dict(agent_name="premarket_outlook", stock_symbol="*", analysis_date="2026-01-06", content="outlook 6"),
        dict(agent_name="tradingagents", stock_symbol="00700", stock_market="HK", analysis_date="2026-01-06",
             content="HK deep dive", raw_data={"stock_market": "HK"}),
    )

    def report(arguments):
        return _data(_call(client, token, "get_analysis_report", arguments))["report"]

    assert report({"agent_name": "premarket_outlook"})["content"] == "outlook 6"
    assert report({"agent_name": "premarket_outlook", "analysis_date": "2026-01-05"})["content"] == "outlook 5"
    assert report({"symbol": "*", "agent_name": "premarket_outlook", "analysis_date": "2026-01-05"})["content"] == "outlook 5"
    deep = report({"symbol": "00700", "market": "HK"})
    assert deep["content"] == "HK deep dive" and deep["market"] == "HK"
    assert "未找到匹配的分析报告" in _error(_call(client, token, "get_analysis_report", {"agent_name": "premarket_outlook", "analysis_date": "2026-01-04"}))
    assert "请提供 report_id、symbol 或 agent_name" in _error(_call(client, token, "get_analysis_report", {}))


@pytest.mark.parametrize(("text", "masked"), [
    ("see https://open.feishu.cn/hook/abc123DEF now", "see https://open.feishu.cn/hook/*** now"),
    ("lark://open.feishu.cn/hook/abc123 rest", "lark://*** rest"),
    ("https://api.telegram.org/bot123456:ABC/send", "https://api.telegram.org/bot***/send"),
    ("https://sctapi.ftqq.com/SCT123abc.send", "https://sctapi.ftqq.com/***.send"),
    ("https://discord.com/api/webhooks/123456/abcdef", "https://discord.com/api/webhooks/123456/***"),
    ("https://example.com/a?access_token=xyz&id=2", "https://example.com/a?access_token=***&id=2"),
    ("https://user:pass@example.com/x", "https://***:***@example.com/x"),
    ("Support 150 HKD; resistance 160. Source https://xueqiu.com/S/a1b2", "Support 150 HKD; resistance 160. Source https://xueqiu.com/S/a1b2"),
])
def test_mask_report_text(text, masked):
    assert _mask_report_text(text) == masked
