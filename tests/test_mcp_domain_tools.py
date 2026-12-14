"""MCP domain read/write tools & audit endpoint tests (in-memory DB, zero network)."""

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


def _ok_body(response) -> dict:
    assert response.status_code == 200, response.text
    payload = response.json()
    assert "result" in payload, payload
    result = payload["result"]
    text = result["content"][0]["text"]
    assert result["isError"] is False, text
    return json.loads(text.split("\n", 1)[1])


def test_read_domain_tools_and_redaction(client_and_session, monkeypatch):
    client, TestSession = client_and_session
    token = _create_pat(client, name="reader")

    with TestSession() as db:
        acc = Account(name="招商证券", available_funds=50000.0, enabled=True)
        stock = Stock(symbol="600519", name="贵州茅台", market="CN", asset_type="stock")
        db.add_all([acc, stock])
        db.flush()
        db.add(Position(account_id=acc.id, stock_id=stock.id, quantity=100, cost_price=1500.0, trading_style="long"))
        db.add(
            PaperTradingPosition(
                stock_symbol="AAPL",
                stock_name="Apple",
                stock_market="US",
                quantity=10,
                entry_price=210.0,
                current_price=220.0,
                status="open",
            )
        )
        db.add(
            NotifyChannel(
                name="私有飞书",
                type="lark",
                config={"webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/secret-xyz"},
                enabled=True,
                is_default=True,
            )
        )
        db.add(
            AnalysisHistory(
                agent_name="tradingagents",
                stock_symbol="600519",
                analysis_date=datetime.now(timezone.utc).date().isoformat(),
                title="茅台深度研究",
                content="核心结论：看多。调试残留 api_key=sk-secret99999 不应泄露。",
                raw_data={"market": "CN"},
            )
        )
        db.commit()

    monkeypatch.setattr(
        "src.modules.administration.mcp_domain_tools.fetch_stock_catalog",
        lambda q, m, limit: [{"symbol": "600519", "name": "贵州茅台", "market": "CN", "asset_type": "stock"}],
    )
    monkeypatch.setattr(
        "src.modules.administration.mcp_domain_tools.fetch_fundamentals",
        lambda sym, mkt: [SimpleNamespace(symbol=sym, market=mkt, pe_ttm=22.5, pb=7.8)],
    )

    searched = _ok_body(_call(client, token, "search_stocks", {"query": "茅台"}))
    assert searched["items"][0]["symbol"] == "600519"

    status = _ok_body(_call(client, token, "get_market_status"))
    assert {m["market"] for m in status["markets"]} == {"CN", "HK", "US"}

    fund = _ok_body(_call(client, token, "get_stock_fundamentals", {"symbol": "600519"}))
    assert fund["fundamentals"]["pe_ttm"] == 22.5

    channels = _ok_body(_call(client, token, "get_notification_channels"))
    assert channels["items"][0]["name"] == "私有飞书"
    assert "config" not in channels["items"][0]
    assert "secret-xyz" not in json.dumps(channels)

    accounts = _ok_body(_call(client, token, "list_accounts"))
    assert accounts["items"][0]["name"] == "招商证券"
    assert accounts["items"][0]["position_count"] == 1

    positions = _ok_body(_call(client, token, "list_positions", {"scope": "all"}))
    assert len(positions["live_positions"]) == 1
    assert positions["live_positions"][0]["symbol"] == "600519"
    assert len(positions["paper_positions"]) == 1
    assert positions["paper_positions"][0]["symbol"] == "AAPL"

    reports = _ok_body(_call(client, token, "list_analysis_reports", {"symbol": "600519"}))
    assert reports["count"] == 1
    report_id = reports["items"][0]["id"]
    assert "sk-secret99999" not in json.dumps(reports)

    full = _ok_body(_call(client, token, "get_analysis_report", {"report_id": report_id}))
    assert full["report"]["agent_name"] == "tradingagents"
    assert "sk-secret99999" not in full["report"]["content"]
    assert "[redacted]" in full["report"]["content"]

    health = _ok_body(_call(client, token, "get_monitoring_health"))
    assert health["scope"] == "price_alerts"


def test_write_price_alerts_and_portfolio_crud(client_and_session):
    client, TestSession = client_and_session
    token = _create_pat(client, name="agent-rw", scopes=["mcp:read", "mcp:write"])

    # Create & update account
    created_acc = _ok_body(_call(client, token, "create_account", {"name": "IBKR", "available_funds": 12000}))
    acc_id = created_acc["account"]["id"]
    updated_acc = _ok_body(_call(client, token, "update_account", {"account_id": acc_id, "available_funds": 15000}))
    assert updated_acc["account"]["available_funds"] == 15000.0

    # Upsert fractional position + HK zero-padding
    pos1 = _ok_body(
        _call(
            client,
            token,
            "upsert_position",
            {
                "account_id": acc_id,
                "symbol": "700.HK",
                "stock_name": "腾讯控股",
                "quantity": 12.12345678,
                "cost_price": 380.5,
                "trading_style": "long",
            },
        )
    )
    assert pos1["action"] == "created"
    assert pos1["position"]["symbol"] == "00700"
    assert pos1["position"]["market"] == "HK"
    assert pos1["position"]["quantity"] == 12.12345678
    pos_id = pos1["position"]["position_id"]

    # Idempotent update
    pos2 = _ok_body(
        _call(
            client,
            token,
            "upsert_position",
            {
                "account_id": acc_id,
                "symbol": "00700",
                "market": "HK",
                "quantity": 20,
                "cost_price": 390.0,
            },
        )
    )
    assert pos2["action"] == "updated"
    assert pos2["position"]["position_id"] == pos_id
    assert pos2["position"]["quantity"] == 20

    # Reject > 8 decimal places
    too_precise = _call(
        client,
        token,
        "upsert_position",
        {"account_id": acc_id, "symbol": "AAPL", "market": "US", "quantity": 1.123456789, "cost_price": 200},
    ).json()["result"]
    assert too_precise["isError"] is True

    # Delete position
    deleted_pos = _ok_body(_call(client, token, "delete_position", {"position_id": pos_id}))
    assert deleted_pos["deleted_position_id"] == pos_id

    # Price alert CRUD
    alert = _ok_body(
        _call(
            client,
            token,
            "create_price_alert",
            {
                "symbol": "00700",
                "market": "HK",
                "direction": "below",
                "target_price": 360.0,
                "name": "腾讯回踩提醒",
                "repeat_mode": "once",
            },
        )
    )["alert"]
    rule_id = alert["rule_id"]
    assert alert["target_price"] == 360.0
    assert alert["direction"] == "below"

    listed = _ok_body(_call(client, token, "list_price_alerts", {"symbol": "700.HK"}))
    assert listed["count"] == 1

    updated_alert = _ok_body(
        _call(client, token, "update_price_alert", {"rule_id": rule_id, "target_price": 350.0, "enabled": False})
    )["alert"]
    assert updated_alert["target_price"] == 350.0
    assert updated_alert["enabled"] is False

    _ok_body(_call(client, token, "delete_price_alert", {"rule_id": rule_id}))
    with TestSession() as db:
        assert db.query(PriceAlertRule).count() == 0


def test_import_positions_preview_rollback_and_preserve(client_and_session):
    client, TestSession = client_and_session
    token = _create_pat(client, name="importer", scopes=["mcp:read", "mcp:write"])

    with TestSession() as db:
        acc = Account(name="主账户", available_funds=1000.0, enabled=True)
        keep_stock = Stock(symbol="600036", name="招商银行", market="CN")
        db.add_all([acc, keep_stock])
        db.flush()
        db.add(Position(account_id=acc.id, stock_id=keep_stock.id, quantity=500, cost_price=35.0))
        db.commit()

    # Default dry_run=True makes zero DB writes
    preview = _ok_body(
        _call(
            client,
            token,
            "import_positions",
            {
                "default_account_name": "主账户",
                "positions": [
                    {"代码": "600519", "市场": "沪A", "名称": "贵州茅台", "数量": 100, "成本价": 1520},
                    {"symbol": "700.HK", "name": "腾讯控股", "quantity": 50, "cost_price": 395, "account": "港股账户"},
                ],
            },
        )
    )
    assert preview["dry_run"] is True
    assert preview["summary"]["to_create"] == 2
    assert preview["summary"]["error_count"] == 0
    assert "港股账户" in preview["summary"]["accounts_to_create"]
    with TestSession() as db:
        assert db.query(Position).count() == 1

    # Invalid row aborts whole batch with zero writes
    bad = _call(
        client,
        token,
        "import_positions",
        {
            "dry_run": False,
            "default_account_name": "主账户",
            "positions": [
                {"symbol": "600519", "quantity": 100, "cost_price": 1500},
                {"symbol": "000001", "quantity": -5, "cost_price": 10},
            ],
        },
    ).json()["result"]
    assert bad["isError"] is True
    with TestSession() as db:
        assert db.query(Position).count() == 1

    # Apply transactionally & verify unspecified holding (600036) is preserved
    applied = _ok_body(
        _call(
            client,
            token,
            "import_positions",
            {
                "dry_run": False,
                "default_account_name": "主账户",
                "positions": [
                    {"代码": "600519", "市场": "沪A", "名称": "贵州茅台", "数量": 100, "成本价": 1520},
                    {"symbol": "700.HK", "name": "腾讯控股", "quantity": 50, "cost_price": 395, "account": "港股账户"},
                ],
            },
        )
    )
    assert applied["created"] == 2
    assert applied["updated"] == 0
    with TestSession() as db:
        symbols = {s.symbol for s in db.query(Stock).all()}
        assert {"600036", "600519", "00700"}.issubset(symbols)
        assert db.query(Position).count() == 3

    # Verify audit log API returns recorded calls
    logs_resp = client.get("/api/pats/mcp-logs?limit=10")
    assert logs_resp.status_code == 200
    logs_data = logs_resp.json()
    assert logs_data["total"] >= 3
    assert any(item["tool_name"] == "import_positions" and item["status"] == "ok" for item in logs_data["items"])


def test_public_skill_and_registry_manifest_stay_in_sync():
    from pathlib import Path
    import re
    from src.modules.administration.api import mcp as mcp_api

    root = Path(__file__).resolve().parents[1]
    skill_md = (root / "skills" / "panwatch" / "SKILL.md").read_text(encoding="utf-8")
    assert skill_md.startswith("---\n")
    assert "name: panwatch" in skill_md
    assert (root / "skills" / "panwatch" / "references" / "workflows.md").is_file()
    tool_ref = (root / "skills" / "panwatch" / "references" / "tool-reference.md").read_text(encoding="utf-8")
    for tool_name in mcp_api._MCP_TOOLS:
        assert f"`{tool_name}`" in tool_ref, f"Missing tool `{tool_name}` in skill tool-reference.md"

    manifest = json.loads((root / "server.json").read_text(encoding="utf-8"))
    assert manifest["remotes"][0]["type"] == "streamable-http"
    assert any(h["name"] == "Authorization" and h["isSecret"] for h in manifest["remotes"][0]["headers"])
    assert re.match(r"^[0-9]+\.[0-9]+\.[0-9]+", manifest["version"])

