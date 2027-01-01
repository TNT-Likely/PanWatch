"""Opt-in mcp:write scope & business write MCP tools tests (in-memory DB)."""

import json

from src.platform.persistence.models import Account, Position, PriceAlertRule, Stock
from test_mcp_server import EXPECTED_READ_TOOLS, _create_pat, _rpc, client_and_session  # noqa: F401

EXPECTED_WRITE_TOOLS = {
    "add_to_watchlist", "remove_from_watchlist",
    "create_price_alert", "update_price_alert", "delete_price_alert",
    "create_account", "update_account", "upsert_position", "delete_position", "import_positions",
}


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


def test_write_scope_visibility_and_rejection(client_and_session):
    client, _ = client_and_session
    assert client.post("/api/pats", json={"name": "bad", "scopes": ["mcp:write"]}).status_code == 400
    read_tok = _create_pat(client, name="ro")
    write_tok = _create_pat(client, name="rw", scopes=["mcp:read", "mcp:write"])

    rw_tools = client.post("/mcp", json=_rpc("tools/list"), headers={"Authorization": f"Bearer {write_tok}"}).json()["result"]["tools"]
    assert {t["name"] for t in rw_tools} == (EXPECTED_READ_TOOLS | EXPECTED_WRITE_TOOLS)
    upsert = next(t for t in rw_tools if t["name"] == "upsert_position")
    assert "default" not in upsert["inputSchema"]["properties"]["trading_style"]

    denied = _call(client, read_tok, "create_account", {"name": "Blocked"}).json()
    assert denied["error"]["code"] == -32001
    logs = client.get("/api/pats/mcp-logs").json()["items"]
    assert logs[0]["tool_name"] == "create_account" and logs[0]["status"] == "error"


def test_alerts_accounts_positions_and_batch_import(client_and_session):
    client, TestSession = client_and_session
    tok = _create_pat(client, name="rw", scopes=["mcp:read", "mcp:write"])

    acc_id = _ok(_call(client, tok, "create_account", {"name": "IBKR", "available_funds": 12000}))["account"]["id"]
    assert _ok(_call(client, tok, "update_account", {"account_id": acc_id, "available_funds": 15000}))["account"]["available_funds"] == 15000.0

    pos = _ok(_call(client, tok, "upsert_position", {"account_id": acc_id, "symbol": "700.HK", "stock_name": "腾讯控股", "quantity": 12.12345678, "cost_price": 380.5}))
    assert pos["action"] == "created" and pos["position"]["symbol"] == "00700" and pos["position"]["quantity"] == 12.12345678
    pid = pos["position"]["position_id"]
    assert _ok(_call(client, tok, "upsert_position", {"account_id": acc_id, "symbol": "00700", "market": "HK", "quantity": 20, "cost_price": 390}))["action"] == "updated"
    assert _call(client, tok, "upsert_position", {"account_id": acc_id, "symbol": "AAPL", "market": "US", "quantity": 1.123456789, "cost_price": 200}).json()["result"]["isError"] is True
    assert _ok(_call(client, tok, "delete_position", {"position_id": pid}))["deleted_position_id"] == pid

    alert = _ok(_call(client, tok, "create_price_alert", {"symbol": "00700", "market": "HK", "direction": "below", "target_price": 360, "repeat_mode": "once"}))["alert"]
    rid = alert["rule_id"]
    assert _ok(_call(client, tok, "update_price_alert", {"rule_id": rid, "enabled": False}))["alert"]["enabled"] is False
    _ok(_call(client, tok, "delete_price_alert", {"rule_id": rid}))
    with TestSession() as db:
        assert db.query(PriceAlertRule).count() == 0

    with TestSession() as db:
        keep_stock = Stock(symbol="600036", name="招商银行", market="CN")
        db.add(keep_stock)
        db.flush()
        db.add(Position(account_id=acc_id, stock_id=keep_stock.id, quantity=500, cost_price=35.0))
        db.commit()

    batch = {"default_account_id": acc_id, "positions": [{"代码": "600519", "市场": "沪A", "名称": "贵州茅台", "数量": 100, "成本价": 1520}, {"symbol": "700.HK", "name": "腾讯控股", "quantity": 50, "cost_price": 395, "account": "港股账户"}]}
    preview = _ok(_call(client, tok, "import_positions", batch))
    assert preview["dry_run"] is True and preview["summary"]["to_create"] == 2
    with TestSession() as db:
        assert db.query(Position).count() == 1

    bad = _call(client, tok, "import_positions", {"dry_run": False, "default_account_id": acc_id, "positions": [{"symbol": "600519", "quantity": 100, "cost_price": 1500}, {"symbol": "000001", "quantity": -5, "cost_price": 10}]}).json()["result"]
    assert bad["isError"] is True
    with TestSession() as db:
        assert db.query(Position).count() == 1

    applied = _ok(_call(client, tok, "import_positions", {**batch, "dry_run": False}))
    assert applied["created"] == 2 and applied["updated"] == 0
    with TestSession() as db:
        assert db.query(Position).count() == 3
        assert db.query(Account).count() == 2


def test_upsert_position_defaults_style_only_on_create(client_and_session):
    client, TestSession = client_and_session
    tok = _create_pat(client, scopes=["mcp:read", "mcp:write"])
    acc_id = _ok(_call(client, tok, "create_account", {"name": "Broker"}))["account"]["id"]
    row = {"account_id": acc_id, "symbol": "NOW", "market": "US", "stock_name": "NOW", "quantity": 3, "cost_price": 800}

    created = _ok(_call(client, tok, "upsert_position", row))
    assert created["position"]["trading_style"] == "swing"
    _ok(_call(client, tok, "upsert_position", {**row, "trading_style": "long", "invested_amount": 2400}))
    updated = _ok(_call(client, tok, "upsert_position", {**row, "quantity": 5, "cost_price": 805}))
    assert updated["action"] == "updated"
    assert updated["position"]["trading_style"] == "long"
    with TestSession() as db:
        pos = db.query(Position).one()
        assert (pos.quantity, pos.cost_price, pos.trading_style, pos.invested_amount) == (5, 805, "long", 2400)

    reset = _ok(_call(client, tok, "upsert_position", {**row, "trading_style": "swing"}))
    assert reset["position"]["trading_style"] == "swing"


def test_import_positions_previews_and_applies_per_holding_styles(client_and_session):
    client, TestSession = client_and_session
    tok = _create_pat(client, scopes=["mcp:read", "mcp:write"])
    acc_id = _ok(_call(client, tok, "create_account", {"name": "Broker"}))["account"]["id"]
    row = {"symbol": "NOW", "market": "US", "stock_name": "NOW", "quantity": 3, "cost_price": 800}
    _ok(_call(client, tok, "upsert_position", {**row, "account_id": acc_id, "trading_style": "long"}))
    batch = {"default_account_id": acc_id, "positions": [{**row, "quantity": 5}, {**row, "account_name": "Other"}]}

    preview = _ok(_call(client, tok, "import_positions", batch))
    assert [(i["action"], i["trading_style"]) for i in preview["items"]] == [("update", "long"), ("create", "swing")]
    with TestSession() as db:
        assert db.query(Position).one().quantity == 3

    _ok(_call(client, tok, "import_positions", {**batch, "dry_run": False}))
    with TestSession() as db:
        positions = {p.account.name: (p.quantity, p.trading_style) for p in db.query(Position)}
        assert positions == {"Broker": (5, "long"), "Other": (3, "swing")}

    override = {"positions": [{**row, "account_id": acc_id, "风格": "短线"}]}
    item = _ok(_call(client, tok, "import_positions", override))["items"][0]
    assert (item["previous_trading_style"], item["trading_style"]) == ("long", "short")
    _ok(_call(client, tok, "import_positions", {**override, "dry_run": False}))
    with TestSession() as db:
        assert db.query(Position).filter_by(account_id=acc_id).one().trading_style == "short"


def test_missing_import_style_preserves_an_unset_style_and_rejects_invalid_values(client_and_session):
    client, TestSession = client_and_session
    tok = _create_pat(client, scopes=["mcp:read", "mcp:write"])
    acc_id = _ok(_call(client, tok, "create_account", {"name": "Broker"}))["account"]["id"]
    row = {"account_id": acc_id, "symbol": "NOW", "market": "US", "stock_name": "NOW", "quantity": 3, "cost_price": 800}
    _ok(_call(client, tok, "upsert_position", row))
    with TestSession() as db:
        db.query(Position).one().trading_style = None  # Cleared in the Web UI.
        db.commit()

    batch = {"positions": [{**row, "quantity": 5, "style": "  "}]}
    assert _ok(_call(client, tok, "import_positions", batch))["items"][0]["trading_style"] is None
    _ok(_call(client, tok, "import_positions", {**batch, "dry_run": False}))
    bad = {**row, "symbol": "MSFT", "trading_style": "unknown"}
    assert _call(client, tok, "upsert_position", bad).json()["result"]["isError"] is True
    assert _call(client, tok, "import_positions", {"positions": [row, bad], "dry_run": False}).json()["result"]["isError"] is True
    with TestSession() as db:
        pos = db.query(Position).one()
        assert (pos.quantity, pos.trading_style) == (5, None)
        assert db.query(Stock).count() == 1


def test_watchlist_write_tools_and_position_guard(client_and_session):
    client, TestSession = client_and_session
    tok = _create_pat(client, name="rw", scopes=["mcp:read", "mcp:write"])

    added = _ok(_call(client, tok, "add_to_watchlist", {"symbol": "510300", "market": "CN", "name": "沪深300ETF", "asset_type": "etf"}))
    assert added["created"] is True and added["stock"]["asset_type"] == "etf"
    again = _ok(_call(client, tok, "add_to_watchlist", {"symbol": "510300", "market": "CN"}))
    assert again["created"] is False and again["stock"]["id"] == added["stock"]["id"]

    _ok(_call(client, tok, "create_price_alert", {"symbol": "510300", "market": "CN", "direction": "below", "target_price": 3.5}))
    acc_id = _ok(_call(client, tok, "create_account", {"name": "GuardAcc"}))["account"]["id"]
    pos_id = _ok(_call(client, tok, "upsert_position", {"account_id": acc_id, "symbol": "510300", "market": "CN", "quantity": 100, "cost_price": 3.8}))["position"]["position_id"]

    blocked = _call(client, tok, "remove_from_watchlist", {"symbol": "510300", "market": "CN"}).json()["result"]
    assert blocked["isError"] is True and "持仓" in blocked["content"][0]["text"]

    _ok(_call(client, tok, "delete_position", {"position_id": pos_id}))
    removed = _ok(_call(client, tok, "remove_from_watchlist", {"symbol": "510300", "market": "CN"}))
    assert removed["removed"]["symbol"] == "510300" and removed["removed_alert_rules"] == 1
    with TestSession() as db:
        assert db.query(Stock).filter(Stock.symbol == "510300").first() is None
        assert db.query(PriceAlertRule).count() == 0
