"""Tests for CSV/paste and screenshot OCR portfolio position import APIs."""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.modules.portfolio.api.accounts import router as accounts_router
from src.platform.persistence.database import Base, get_db
from src.platform.persistence.models import Account, Position, Stock

_TINY_PNG = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00"
    b"\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")
_TINY_PNG_URL = f"data:image/png;base64,{_TINY_PNG}"


@pytest.fixture
def import_client():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    app = FastAPI()
    app.include_router(accounts_router, prefix="/api")

    def _override_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    with TestClient(app) as client:
        yield client, TestSession
    engine.dispose()


def test_csv_template_preview_and_atomic_apply_preserves_existing(import_client):
    client, TestSession = import_client

    tpl = client.get("/api/positions/import/template")
    assert tpl.status_code == 200
    assert "symbol,market,name,quantity,cost_price" in tpl.json()["content"]

    with TestSession() as db:
        acc = Account(name="默认账户", available_funds=10000.0, enabled=True)
        existing_stock = Stock(symbol="600036", name="招商银行", market="CN")
        db.add_all([acc, existing_stock])
        db.flush()
        db.add(Position(account_id=acc.id, stock_id=existing_stock.id, quantity=500, cost_price=34.5))
        db.commit()

    csv_text = (
        "\ufeff代码,市场,名称,数量,成本价,账户,风格\n"
        "600519.SH,,贵州茅台,100,¥1520.50,默认账户,长线\n"
        "700.HK,,腾讯控股,50,395.00,港股账户,波段\n"
        "AAPL,US,Apple,10.5,$215.25,美股账户,swing\n"
    )
    prev = client.post("/api/positions/import/parse-csv", json={"csv_text": csv_text})
    assert prev.status_code == 200, prev.text
    body = prev.json()
    assert body["dry_run"] is True
    assert body["summary"]["to_create"] == 3
    assert body["summary"]["error_count"] == 0
    assert body["summary"]["preserves_unspecified_holdings"] is True
    assert {i["symbol"] for i in body["items"]} == {"600519", "00700", "AAPL"}

    with TestSession() as db:
        assert db.query(Position).count() == 1

    # Atomicity: invalid batch must not write anything
    bad_apply = client.post(
        "/api/positions/import/apply",
        json={"positions": [{"symbol": "600519", "quantity": 100, "cost_price": 1520}, {"symbol": "000001", "quantity": -1, "cost_price": 10}]},
    )
    assert bad_apply.status_code == 400
    with TestSession() as db:
        assert db.query(Position).count() == 1

    applied = client.post("/api/positions/import/apply", json={"positions": body["items"]})
    assert applied.status_code == 200, applied.text
    assert applied.json()["created"] == 3
    with TestSession() as db:
        assert db.query(Position).count() == 4
        assert db.query(Account).count() == 3

    # Re-importing same row switches preview action to update
    prev2 = client.post(
        "/api/positions/import/parse-csv",
        json={"csv_text": "symbol,market,quantity,cost_price,account\n600519,CN,200,1500,默认账户"},
    )
    assert prev2.status_code == 200
    assert prev2.json()["summary"]["to_update"] == 1
    items = prev2.json()["items"]
    assert items[0]["previous_trading_style"] == "long"
    assert "trading_style" not in items[0]
    with TestSession() as db:
        pos = db.query(Position).join(Stock).filter(Stock.symbol == "600519").one()
        pos.trading_style = "short"
        db.commit()
    assert client.post("/api/positions/import/apply", json={"positions": items}).json()["updated"] == 1
    with TestSession() as db:
        pos = db.query(Position).join(Stock).filter(Stock.symbol == "600519").one()
        assert (pos.quantity, pos.trading_style) == (200, "short")


def test_screenshot_import_validation_missing_model_and_mocked_ocr(import_client):
    client, _ = import_client

    # Invalid mime rejected
    bad_mime = client.post("/api/positions/import/parse-screenshot", json={"image_data_url": "data:text/plain;base64,aGVsbG8="})
    assert bad_mime.status_code == 400

    # No AI model configured returns structured ai_model_not_configured error
    no_model = client.post("/api/positions/import/parse-screenshot", json={"image_data_url": _TINY_PNG_URL})
    assert no_model.status_code == 400
    assert no_model.json()["detail"]["code"] == "ai_model_not_configured"

    # Mocked vision LLM output parsed into preview items
    fake_reply = '```json\n[{"symbol":"600519","market":"CN","name":"贵州茅台","quantity":100,"cost_price":1520},{"symbol":"700.HK","name":"腾讯控股","quantity":50,"cost_price":395}]\n```'
    with patch("src.modules.portfolio.position_import._call_vision_model", new=AsyncMock(return_value=fake_reply)):
        ok = client.post("/api/positions/import/parse-screenshot", json={"image_data_url": _TINY_PNG_URL})
    assert ok.status_code == 200, ok.text
    data = ok.json()
    assert data["dry_run"] is True
    assert data["summary"]["to_create"] == 2
    assert [(i["market"], i["symbol"]) for i in data["items"]] == [("CN", "600519"), ("HK", "00700")]
