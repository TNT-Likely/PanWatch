import json

from src.platform.persistence.models import AnalysisHistory, MCPCallLog
from test_mcp_server import _create_pat, _rpc, client_and_session


def test_read_saved_analysis_with_redaction(client_and_session):
    client, session = client_and_session
    token = _create_pat(client)
    with session() as db:
        db.add(AnalysisHistory(
            agent_name="daily_report",
            stock_symbol="*",
            analysis_date="2026-12-01",
            title="Example report",
            content="Synthetic result, Bearer fake.test.credential",
        ))
        db.commit()

    def call(name, arguments):
        response = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": name, "arguments": arguments}),
            headers={"Authorization": f"Bearer {token}"},
        )
        result = response.json()["result"]
        assert not result["isError"]
        text = result["content"][0]["text"]
        assert "fake.test.credential" not in text
        return json.loads(text.split("\n", 1)[1])

    listed = call("list_analysis_reports", {"agent_name": "daily_report", "symbol": "*"})
    report = call("get_analysis_report", {"report_id": listed["reports"][0]["id"]})
    assert report["report"]["content"] == "Synthetic result, Bearer ***"
    with session() as db:
        rows = {row.tool_name: row for row in db.query(MCPCallLog).all()}
        assert "agent_name=daily_report" in rows["list_analysis_reports"].args_summary
        assert f"report_id={listed['reports'][0]['id']}" in rows["get_analysis_report"].args_summary


def test_report_error_keeps_redacted_audit_diagnostics(client_and_session):
    client, session = client_and_session
    token = _create_pat(client)
    response = client.post(
        "/mcp",
        json=_rpc("tools/call", {
            "name": "get_analysis_report",
            "arguments": {"agent_name": "daily_report", "analysis_date": "2026-02-30",
                          "api_key": "synthetic-audit-only"},
        }),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"]
    assert "YYYY-MM-DD" in result["content"][0]["text"]
    with session() as db:
        row = db.query(MCPCallLog).one()
        assert "agent_name=daily_report" in row.args_summary
        assert "api_key=[redacted]" in row.args_summary
        assert "synthetic-audit-only" not in row.args_summary
        assert "YYYY-MM-DD" in row.error_message


def test_get_latest_market_report_and_cap_content(client_and_session):
    client, session = client_and_session
    token = _create_pat(client)
    with session() as db:
        for symbol, day in [("*", "2026-12-01"), ("*:degraded", "2026-12-02"), ("AAPL", "2026-12-03")]:
            db.add(AnalysisHistory(
                agent_name="daily_report", stock_symbol=symbol, analysis_date=day,
                title="Synthetic report", content="A" * 600,
            ))
        db.commit()
    response = client.post(
        "/mcp",
        json=_rpc("tools/call", {
            "name": "get_analysis_report",
            "arguments": {"agent_name": "daily_report", "max_chars": 500},
        }),
        headers={"Authorization": f"Bearer {token}"},
    )
    result = response.json()["result"]
    assert not result["isError"]
    report = json.loads(result["content"][0]["text"].split("\n", 1)[1])["report"]
    assert report["stock_symbol"] == "*:degraded"
    assert report["content_truncated"] is True
    assert len(report["content"]) == 500
