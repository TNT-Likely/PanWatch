"""MCP holdings tools: same PAT gate as the read tools, idempotent live import."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.modules.administration.api import mcp as mcp_api
from src.modules.administration.api import pats as pats_api
from src.modules.administration.mcp_tools import MCP_TOOLS, execute_mcp_tool
from src.platform.persistence.database import Base, get_db
from src.platform.persistence.models import Account, MCPCallLog, Position, Stock


@pytest.fixture()
def client_and_session(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine)

    def _db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(mcp_api, "SessionLocal", TestSession)
    app = FastAPI()
    app.include_router(pats_api.router, prefix="/api/pats")
    app.include_router(mcp_api.router, prefix="/mcp")
    app.dependency_overrides[get_db] = _db
    return TestClient(app), TestSession


def _rpc(method, params=None, rid=1):
    body = {"jsonrpc": "2.0", "method": method, "id": rid}
    if params is not None:
        body["params"] = params
    return body


def _token(client, scopes=("mcp:read", "mcp:write")) -> str:
    response = client.post("/api/pats", json={"name": "holdings", "scopes": list(scopes)})
    assert response.status_code == 200, response.text
    return response.json()["token"]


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


def test_import_schema_does_not_delete_by_default():
    tool = next(item for item in MCP_TOOLS if item["function"]["name"] == "import_positions")
    assert tool["function"]["parameters"]["properties"]["remove_missing"]["default"] is False


def test_import_requires_pat(client_and_session):
    client, TestSession = client_and_session
    missing = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "import_positions", "arguments": {"positions": []}}),
    )
    assert missing.status_code == 401
    jwt = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "create_account", "arguments": {"name": "不应创建"}}),
        headers={"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.fake.jwt"},
    )
    assert jwt.status_code == 403
    db = TestSession()
    try:
        assert db.query(Account).count() == 0
    finally:
        db.close()


def test_import_upsert_is_idempotent_and_keeps_unspecified_positions(client_and_session):
    client, TestSession = client_and_session
    token = _token(client)
    first = _call(
        client,
        token,
        "import_positions",
        {
            "account": "国泰海通",
            "positions": [
                {
                    "证券代码": "600519",
                    "证券名称": "贵州茅台",
                    "市场": "沪A",
                    "成本价": "1,500.50",
                    "持仓数量": "100",
                },
                {
                    "symbol": "700",
                    "name": "腾讯控股",
                    "market": "港股",
                    "cost_price": 300,
                    "quantity": 200,
                },
            ],
        },
    )
    imported = _body(first)
    assert imported["remove_missing"] is False
    assert imported["accounts"][0]["created"] == 2
    assert imported["accounts"][0]["updated"] == 0
    symbols = {item["symbol"] for item in imported["accounts"][0]["positions"]}
    assert symbols == {"600519", "00700"}

    extra = _call(
        client,
        token,
        "create_position",
        {
            "account": "国泰海通",
            "symbol": "AAPL",
            "name": "苹果",
            "market": "US",
            "cost_price": 180,
            "quantity": 10,
        },
    )
    assert _body(extra)["position"]["symbol"] == "AAPL"

    second = _call(
        client,
        token,
        "import_positions",
        {
            "account": "国泰海通",
            "positions": [
                {"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1600, "quantity": 80},
                {"symbol": "00700.HK", "name": "腾讯控股", "market": "HK", "cost_price": 310, "quantity": 200},
            ],
        },
    )
    updated = _body(second)
    assert updated["accounts"][0]["created"] == 0
    assert updated["accounts"][0]["updated"] == 2
    assert updated["accounts"][0]["deleted"] == 0

    listed = _body(_call(client, token, "list_positions", {"account": "国泰海通"}))
    by_symbol = {item["symbol"]: item for item in listed["positions"]}
    assert set(by_symbol) == {"600519", "00700", "AAPL"}
    assert by_symbol["600519"]["cost_price"] == 1600
    assert by_symbol["600519"]["quantity"] == 80
    assert by_symbol["00700"]["cost_price"] == 310

    watchlist = _call(client, token, "get_watchlist", {})
    assert watchlist.status_code == 200
    assert watchlist.json()["result"]["isError"] is False
    assert "600519" in watchlist.json()["result"]["content"][0]["text"]

    removed = _body(
        _call(
            client,
            token,
            "import_positions",
            {
                "account": "国泰海通",
                "remove_missing": True,
                "positions": [
                    {"symbol": "600519", "market": "CN", "cost_price": 1600, "quantity": 80},
                ],
            },
        )
    )
    assert removed["accounts"][0]["deleted"] == 2
    remaining = _body(_call(client, token, "list_positions", {"account": "国泰海通"}))
    assert [item["symbol"] for item in remaining["positions"]] == ["600519"]

    db = TestSession()
    try:
        logs = db.query(MCPCallLog).filter(MCPCallLog.tool_name == "import_positions").all()
        assert logs
        assert all(log.status == "ok" for log in logs)
        assert db.query(Position).count() == 1
        assert db.query(Account).count() == 1
    finally:
        db.close()


def test_rejected_import_does_not_persist(client_and_session):
    client, TestSession = client_and_session
    token = _token(client)
    response = _call(
        client,
        token,
        "import_positions",
        {
            "account": "国泰海通",
            "positions": [
                {"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 1},
                {"symbol": "600519.SH", "name": "贵州茅台", "market": "CN", "cost_price": 2, "quantity": 2},
            ],
        },
    )
    assert response.json()["result"]["isError"] is True
    mismatch = _call(
        client,
        token,
        "import_positions",
        {
            "account": "国泰海通",
            "positions": [
                {"symbol": "00700.HK", "name": "腾讯控股", "market": "CN", "cost_price": 1, "quantity": 1},
            ],
        },
    )
    assert mismatch.json()["result"]["isError"] is True
    db = TestSession()
    try:
        assert db.query(Account).count() == 0
        assert db.query(Position).count() == 0
        assert db.query(Stock).count() == 0
    finally:
        db.close()


def test_live_account_is_distinct_from_paper(client_and_session):
    client, _ = client_and_session
    token = _token(client)
    live = _body(_call(client, token, "create_account", {"name": "国泰海通", "available_funds": 20}))
    assert live["kind"] == "live"
    assert live["created"] is True
    paper = _call(client, token, "create_account", {"kind": "paper"})
    assert paper.json()["result"]["isError"] is True

    renamed = _body(
        _call(
            client,
            token,
            "update_account",
            {"account": "国泰海通", "name": "海通实盘", "available_funds": 50},
        )
    )
    assert renamed["kind"] == "live"
    assert renamed["name"] == "海通实盘"
    assert renamed["available_funds"] == 50

    paper_update = _call(client, token, "update_account", {"kind": "paper"})
    assert paper_update.json()["result"]["isError"] is True

    refused = _call(
        client,
        token,
        "create_position",
        {"kind": "paper", "symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 1},
    )
    assert refused.json()["result"]["isError"] is True
    assert "不下单" in refused.json()["result"]["content"][0]["text"]


def test_update_and_delete_position_by_symbol(client_and_session):
    client, _ = client_and_session
    token = _token(client)
    created = _body(
        _call(
            client,
            token,
            "create_position",
            {
                "account": "国泰海通",
                "create_account": True,
                "symbol": "SH600519",
                "name": "贵州茅台",
                "cost_price": 10,
                "quantity": 100,
            },
        )
    )
    assert created["position"]["symbol"] == "600519"
    changed = _body(
        _call(
            client,
            token,
            "update_position",
            {"account": "国泰海通", "symbol": "600519", "market": "CN", "quantity": 40, "cost_price": 12},
        )
    )
    assert changed["position"]["quantity"] == 40
    deleted = _body(
        _call(
            client,
            token,
            "delete_position",
            {"position_id": created["position"]["id"]},
        )
    )
    assert deleted["deleted"] is True
    listed = _body(_call(client, token, "list_positions", {"account": "国泰海通"}))
    assert listed["positions"] == []


def test_import_matches_existing_hk_symbol_without_leading_zeros(client_and_session):
    client, TestSession = client_and_session
    token = _token(client)
    _body(_call(client, token, "create_account", {"name": "国泰海通"}))
    db = TestSession()
    try:
        account = db.query(Account).one()
        stock = Stock(symbol="700", name="腾讯控股", market="HK")
        db.add(stock)
        db.flush()
        db.add(Position(account_id=account.id, stock_id=stock.id, cost_price=1, quantity=1))
        db.commit()
    finally:
        db.close()

    updated = _body(
        _call(
            client,
            token,
            "import_positions",
            {
                "account": "国泰海通",
                "positions": [
                    {"symbol": "00700", "name": "腾讯控股", "market": "HK", "cost_price": 320, "quantity": 50},
                ],
            },
        )
    )
    assert updated["accounts"][0]["created"] == 0
    assert updated["accounts"][0]["updated"] == 1
    listed = _body(_call(client, token, "list_positions", {"account": "国泰海通", "symbol": "700", "market": "HK"}))
    assert len(listed["positions"]) == 1
    assert listed["positions"][0]["quantity"] == 50
    assert listed["positions"][0]["cost_price"] == 320


def test_execute_mcp_tool_direct_rollback(client_and_session):
    _client, TestSession = client_and_session
    db = TestSession()
    try:
        import asyncio

        text = asyncio.run(
            execute_mcp_tool(
                db,
                "import_positions",
                {
                    "account": "国泰海通",
                    "positions": [
                        {"symbol": "1", "name": "坏代码", "market": "CN", "cost_price": 1, "quantity": -1},
                    ],
                },
            )
        )
        assert text.startswith("工具执行出错")
        assert db.query(Account).count() == 0
    finally:
        db.close()


def test_tools_list_and_writes_reject_missing_pat_and_jwt(client_and_session):
    client, TestSession = client_and_session
    _token(client)
    listing = client.post("/mcp", json=_rpc("tools/list"))
    assert listing.status_code == 401
    jwt_headers = {"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.fake.jwt"}
    assert client.post("/mcp", json=_rpc("tools/list"), headers=jwt_headers).status_code == 403
    for name, arguments in (
        ("create_position", {"account": "x", "create_account": True, "symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 1}),
        ("update_account", {"kind": "paper", "enabled": False}),
        ("import_positions", {"account": "x", "positions": [{"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 1}]}),
    ):
        body = _rpc("tools/call", {"name": name, "arguments": arguments})
        assert client.post("/mcp", json=body).status_code == 401
        assert client.post("/mcp", json=body, headers=jwt_headers).status_code == 403
    db = TestSession()
    try:
        assert db.query(Account).count() == 0
        assert db.query(Position).count() == 0
        assert db.query(Stock).count() == 0
    finally:
        db.close()


def test_paper_positions_are_list_only(client_and_session):
    client, TestSession = client_and_session
    token = _token(client)
    db = TestSession()
    try:
        from src.platform.persistence.models import PaperTradingPosition

        db.add(PaperTradingPosition(stock_symbol="600519", stock_market="CN", stock_name="贵州茅台", quantity=100, entry_price=10))
        db.commit()
    finally:
        db.close()
    row = {"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 1}
    for name, arguments in (
        ("import_positions", {"kind": "paper", "account": "模拟盘", "positions": [row]}),
        ("update_position", {"kind": "paper", "account": "模拟盘", "symbol": "600519", "market": "CN", "quantity": 1}),
        ("delete_position", {"kind": "paper", "account": "模拟盘", "symbol": "600519", "market": "CN"}),
    ):
        result = _call(client, token, name, arguments).json()["result"]
        assert result["isError"] is True, name
    listed = _body(_call(client, token, "list_positions", {"kind": "paper"}))
    assert [(item["symbol"], item["quantity"]) for item in listed["positions"]] == [("600519", 100)]
    db = TestSession()
    try:
        from src.platform.persistence.models import PaperTradingPosition

        assert db.query(PaperTradingPosition).one().quantity == 100
        assert db.query(Account).count() == 0
        assert db.query(Position).count() == 0
    finally:
        db.close()


def test_excess_quantity_precision_is_rejected_without_partial_write(client_and_session):
    client, TestSession = client_and_session
    token = _token(client)
    response = _call(
        client,
        token,
        "import_positions",
        {
            "account": "国泰海通",
            "positions": [
                {"证券代码": "600519", "证券名称": "贵州茅台", "市场": "沪A", "成本价": "1500", "持仓数量": "100"},
                {"证券代码": "510300", "证券名称": "沪深300ETF", "市场": "沪A", "成本价": "4", "持仓数量": "12.123456789"},
            ],
        },
    )
    result = response.json()["result"]
    assert result["isError"] is True
    assert "8" in result["content"][0]["text"]
    db = TestSession()
    try:
        assert db.query(Account).count() == 0
        assert db.query(Stock).count() == 0
    finally:
        db.close()


def test_failure_after_first_write_rolls_back_whole_import(client_and_session):
    client, TestSession = client_and_session
    token = _token(client)
    response = _call(
        client,
        token,
        "import_positions",
        {
            "account": "国泰海通",
            "positions": [
                {"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 1},
                # A new instrument without a name fails inside the write loop.
                {"symbol": "000001", "market": "CN", "cost_price": 1, "quantity": 1},
            ],
        },
    )
    assert response.json()["result"]["isError"] is True
    db = TestSession()
    try:
        assert db.query(Account).count() == 0
        assert db.query(Position).count() == 0
        assert db.query(Stock).count() == 0
    finally:
        db.close()


def test_import_rejects_missing_account_when_create_account_false(client_and_session):
    client, TestSession = client_and_session
    token = _token(client)
    response = _call(
        client,
        token,
        "import_positions",
        {
            "account": "不存在",
            "create_account": False,
            "positions": [{"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 1}],
        },
    )
    assert response.json()["result"]["isError"] is True
    db = TestSession()
    try:
        assert db.query(Account).count() == 0
    finally:
        db.close()


def test_same_account_by_id_and_name_is_one_batch(client_and_session):
    """remove_missing must not let one reference of an account delete rows written via another."""
    client, _ = client_and_session
    token = _token(client)
    account = _body(_call(client, token, "create_account", {"name": "国泰海通"}))
    response = _call(
        client,
        token,
        "import_positions",
        {
            "account_id": account["id"],
            "remove_missing": True,
            "positions": [
                {"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 100},
                {"账户": "国泰海通", "证券代码": "00700", "证券名称": "腾讯控股", "市场": "港股通", "成本价": 300, "持仓数量": 200},
            ],
        },
    )
    imported = _body(response)
    assert len(imported["accounts"]) == 1
    assert imported["accounts"][0]["created"] == 2
    assert imported["accounts"][0]["deleted"] == 0
    listed = _body(_call(client, token, "list_positions", {"account": "国泰海通"}))
    assert {item["symbol"] for item in listed["positions"]} == {"600519", "00700"}

    duplicate = _call(
        client,
        token,
        "import_positions",
        {
            "account_id": account["id"],
            "positions": [
                {"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 100},
                {"account": "国泰海通", "symbol": "600519", "market": "CN", "cost_price": 2, "quantity": 50},
            ],
        },
    )
    assert duplicate.json()["result"]["isError"] is True
    still = _body(_call(client, token, "list_positions", {"account": "国泰海通", "symbol": "600519", "market": "CN"}))
    assert still["positions"][0]["quantity"] == 100


def test_hk_import_reuses_unpadded_watchlist_row(client_and_session):
    client, TestSession = client_and_session
    token = _token(client)
    db = TestSession()
    try:
        db.add(Stock(symbol="700", name="腾讯控股", market="HK", sort_order=3))
        db.commit()
    finally:
        db.close()
    imported = _body(
        _call(
            client,
            token,
            "import_positions",
            {
                "account": "国泰海通",
                "positions": [
                    {"证券代码": "00700", "证券名称": "腾讯控股", "市场": "港股通（沪）", "成本价": 300, "持仓数量": 100},
                    {"证券代码": "600519", "证券名称": "贵州茅台", "市场": "上海Ａ股", "成本价": 1500, "持仓数量": 100},
                ],
            },
        )
    )
    assert imported["accounts"][0]["created"] == 2
    db = TestSession()
    try:
        hk = db.query(Stock).filter(Stock.market == "HK").all()
        assert [row.symbol for row in hk] == ["700"]
        cn = db.query(Stock).filter(Stock.market == "CN").one()
        assert cn.sort_order == 4
    finally:
        db.close()


def test_read_only_token_cannot_see_or_call_write_tools(client_and_session):
    from src.modules.administration.mcp_tools import MCP_WRITE_TOOL_NAMES

    client, TestSession = client_and_session
    read_only = _token(client, scopes=("mcp:read",))
    writer = _token(client)
    headers = {"Authorization": f"Bearer {read_only}"}
    names = {t["name"] for t in client.post("/mcp", json=_rpc("tools/list"), headers=headers).json()["result"]["tools"]}
    assert not names & MCP_WRITE_TOOL_NAMES
    assert {"get_portfolio", "list_accounts", "list_positions"} <= names
    writer_names = {
        t["name"]
        for t in client.post(
            "/mcp", json=_rpc("tools/list"), headers={"Authorization": f"Bearer {writer}"}
        ).json()["result"]["tools"]
    }
    assert MCP_WRITE_TOOL_NAMES <= writer_names

    row = {"symbol": "600519", "name": "贵州茅台", "market": "CN", "cost_price": 1, "quantity": 1}
    for name, arguments in (
        ("import_positions", {"account": "国泰海通", "positions": [row]}),
        ("create_account", {"name": "国泰海通"}),
        ("create_position", {"account": "国泰海通", "create_account": True, **row}),
        ("update_account", {"kind": "paper", "enabled": False}),
        ("update_position", {"position_id": 1, "quantity": 2}),
        ("delete_position", {"position_id": 1}),
    ):
        response = _call(client, read_only, name, arguments)
        assert response.status_code == 200
        assert response.json()["error"]["code"] == -32001, name
    assert _body(_call(client, read_only, "list_accounts", {}))["accounts"] == []
    db = TestSession()
    try:
        assert db.query(Account).count() == 0
        assert db.query(Stock).count() == 0
        denied = db.query(MCPCallLog).filter(MCPCallLog.error_message == "mcp:write required").count()
        assert denied == 6
    finally:
        db.close()


def test_pat_scopes_write_implies_read_and_unknown_rejected(client_and_session):
    client, _ = client_and_session
    created = client.post("/api/pats", json={"name": "w", "scopes": ["mcp:write"]})
    assert created.status_code == 200
    assert created.json()["scopes"] == ["mcp:read", "mcp:write"]
    assert client.post("/api/pats", json={"name": "d"}).json()["scopes"] == ["mcp:read"]
    bad = client.post("/api/pats", json={"name": "x", "scopes": ["mcp:admin"]})
    assert bad.status_code == 400



def test_preview_and_apply_fractional_holding(client_and_session):
    client, session = client_and_session
    token = _token(client)
    row = {"证券代码": "510300", "证券名称": "Example ETF", "市场": "沪A", "成本价": "4.25", "持仓数量": "0.12345678"}
    args = {"account": "Example", "positions": [row]}
    preview = _body(_call(client, token, "import_positions", {**args, "preview": True}))
    assert preview["preview"] is True
    assert preview["accounts"][0]["positions"][0]["quantity"] == 0.12345678
    with session() as db:
        assert db.query(Account).count() == db.query(Position).count() == db.query(Stock).count() == 0

    applied = _body(_call(client, token, "import_positions", args))
    assert applied["preview"] is False
    assert applied["accounts"][0]["positions"][0]["cost_price"] == 4.25
    with session() as db:
        assert db.query(Position).one().quantity == 0.12345678
