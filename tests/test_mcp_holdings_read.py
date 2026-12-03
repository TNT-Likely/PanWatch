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
from src.platform.persistence.models import Account, PaperTradingAccount, PaperTradingPosition, Position, Stock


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


def _token(client, scopes=("mcp:read",)) -> str:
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



def test_lists_live_and_paper_holdings_separately(client_and_session):
    client, session = client_and_session
    with session() as db:
        account = Account(name="Example")
        stock = Stock(symbol="700", name="Example stock", market="HK")
        db.add_all([account, stock, PaperTradingAccount(initial_capital=100, current_capital=100)])
        db.flush()
        db.add(Position(account_id=account.id, stock_id=stock.id, quantity=0.125, cost_price=10))
        db.add(PaperTradingPosition(stock_symbol="AAPL", stock_market="US", stock_name="Example paper stock",
                                    quantity=2, entry_price=10))
        db.commit()

    token = _token(client)
    accounts = _body(_call(client, token, "list_accounts", {}))["accounts"]
    assert [item["kind"] for item in accounts] == ["live", "paper"]
    assert _body(_call(client, token, "list_accounts", {"kind": "paper"}))["accounts"] == accounts[1:]
    live = _body(_call(client, token, "list_positions", {"account": "Example", "symbol": "00700.HK"}))
    assert [(p["kind"], p["symbol"], p["quantity"]) for p in live["positions"]] == [("live", "700", 0.125)]
    assert _body(_call(client, token, "list_positions", {"market": "US"}))["positions"] == []
    paper = _body(_call(client, token, "list_positions", {"kind": "paper"}))
    assert [(p["kind"], p["symbol"]) for p in paper["positions"]] == [("paper", "AAPL")]
