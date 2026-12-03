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
    client, TestSession = client_and_session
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
    with client_and_session[1]() as db:
        assert db.query(Position).count() == 0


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
    for name, arguments in (
        ("update_position", {"kind": "paper", "account": "模拟盘", "symbol": "600519", "market": "CN", "quantity": 1}),
        ("delete_position", {"kind": "paper", "account": "模拟盘", "symbol": "600519", "market": "CN"}),
    ):
        result = _call(client, token, name, arguments).json()["result"]
        assert result["isError"] is True, name
    db = TestSession()
    try:
        from src.platform.persistence.models import PaperTradingPosition

        assert db.query(PaperTradingPosition).one().quantity == 100
        assert db.query(Account).count() == 0
        assert db.query(Position).count() == 0
    finally:
        db.close()



def test_read_only_pat_cannot_discover_or_call_holdings_writers(client_and_session):
    client, session = client_and_session
    tools = {'update_position', 'update_account', 'delete_position', 'create_account', 'create_position'}
    for scopes, expected in [(("mcp:read",), False), (("mcp:read", "mcp:write"), True)]:
        token = _token(client, scopes)
        headers = {"Authorization": f"Bearer {token}"}
        response = client.post("/mcp", json=_rpc("tools/list"), headers=headers)
        names = {tool["name"] for tool in response.json()["result"]["tools"]}
        assert "get_portfolio" in names
        assert tools & names == (tools if expected else set())
        if not expected:
            for name in tools:
                assert _call(client, token, name, {}).json()["error"]["code"] == -32001

    with session() as db:
        assert db.query(Account).count() == db.query(Stock).count() == db.query(Position).count() == 0
        assert db.query(MCPCallLog).filter_by(error_message="mcp:write required").count() == len(tools)


def test_pat_scopes_write_implies_read_and_unknown_rejected(client_and_session):
    client, _ = client_and_session
    created = client.post("/api/pats", json={"name": "w", "scopes": ["mcp:write"]})
    assert created.status_code == 200
    assert created.json()["scopes"] == ["mcp:read", "mcp:write"]
    assert client.post("/api/pats", json={"name": "d"}).json()["scopes"] == ["mcp:read"]
    bad = client.post("/api/pats", json={"name": "x", "scopes": ["mcp:admin"]})
    assert bad.status_code == 400
