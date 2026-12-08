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
        assert all(row.args_summary is None for row in db.query(MCPCallLog).all())
