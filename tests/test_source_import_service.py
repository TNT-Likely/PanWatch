"""File import contracts through authenticated HTTP routes and a real SQLite database."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.orm import sessionmaker

from src.modules.administration.api import auth
from src.modules.portfolio import source_import
from src.modules.portfolio.api import accounts as accounts_api
from src.modules.portfolio.api import source_imports
from src.platform.markets.scope import initialize_preferences, read_scope, store_preferences
from src.platform.persistence.database import Base, get_db
from src.platform.persistence.models import Account, Position, PriceAlertRule, SourceImportBinding, Stock


URL = "/api/source-imports"
LOGIN = {"username": "test-import", "password": "synthetic-only"}
TV_FILE = "###Watchlist,NASDAQ:AAPL,HKEX:700,HKEX:00700,SSE:600519,SSE:000001"
IBKR_FILE = (
    "ClientAccountID,AssetClass,CurrencyPrimary,Symbol,Conid,Quantity,CostBasisPrice,Side,ReportDate,"
    "LevelOfDetail,ListingExchange\n"
    "U90234,STK,USD,AAPL,101,0.12345678,121.545,Long,20261224,Summary,NASDAQ\n"
    "U90235,STK,HKD,700,202,2.5,350.25,Long,20261224,Summary,SEHK\n"
)


@pytest.fixture
def imports(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'source-imports.sqlite'}")

    @event.listens_for(engine, "connect")
    def configure(connection, _):
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as db:
        initialize_preferences(db)
    monkeypatch.setattr(auth, "_jwt_secret", "qa-import-signing-secret-for-tests-only")
    monkeypatch.setattr(source_import, "cached_security_catalog", lambda _markets: [])

    def isolated_session():
        with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(auth.router, prefix="/api/auth")
    app.include_router(accounts_api.router, prefix="/api")
    app.include_router(source_imports.create_router(
        get_current_user=auth.get_current_user, get_jwt_secret=auth.get_jwt_secret,
    ), prefix=URL)
    app.dependency_overrides[get_db] = isolated_session
    with TestClient(app, raise_server_exceptions=False) as client:
        setup = client.post("/api/auth/setup", json=LOGIN)
        assert setup.status_code == 200, setup.text
        client.headers.update(_bearer(setup.json()["token"]))
        yield client, sessions
    engine.dispose()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _snapshot(source="futu", *, time="2026-12-24T12:00:00Z", positions=None):
    return json.dumps({
        "schema_version": 1, "source": source, "source_version": "fixture.1", "captured_at": time,
        "account_key": "synthetic-f46d2-account", "positions": [_position()] if positions is None else positions,
    })


def _position(**fields):
    return {
        "symbol": "SPY", "market": "US", "asset_type": "etf", "currency": "USD",
        "quantity": "0.12345678", "cost_price": "501.23", **fields,
    }


def _preview(client, source, file, **options):
    response = client.post(f"{URL}/preview", json={"source": source, "text": file, **options})
    assert response.status_code == 200, response.text
    return response.json()


def _apply(client, result, **options):
    return client.post(f"{URL}/apply", json={"preview_id": result["preview_id"]}, **options)


def _count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def _error(response, code, status):
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code


def test_tradingview_preview_and_abandoned_selection_leave_watchlist_and_alerts_untouched(imports):
    client, sessions = imports
    with sessions.begin() as db:
        current = Stock(market="CN", symbol="600519", name="My watch", sort_order=12)
        db.add(current)
        db.flush()
        db.add(PriceAlertRule(stock_id=current.id, name="Existing alert"))

    preview = _preview(client, "tradingview", TV_FILE)
    assert preview["summary"] == {"new": 2, "update": 0, "unchanged": 1, "skipped": 2, "needs_review": 0}
    assert {row["section"] for row in preview["rows"]} == {"Watchlist"}
    empty = _preview(client, "tradingview", TV_FILE, selected=[])
    _error(_apply(client, empty), "source_import_nothing", 422)
    with sessions() as db:
        assert _count(db, Stock) == _count(db, PriceAlertRule) == 1
        assert _count(db, Position) == 0

    result = _apply(client, preview)
    assert result.status_code == 200, result.text
    assert result.json()["watch_added"] == 2
    assert [stock["symbol"] for stock in result.json()["stocks"]] == ["AAPL", "00700"]
    assert _apply(client, preview).json() == result.json()
    with sessions() as db:
        stocks = db.scalars(select(Stock).order_by(Stock.sort_order)).all()
        assert [(stock.symbol, stock.sort_order) for stock in stocks] == [("600519", 12), ("AAPL", 13), ("00700", 14)]
        assert stocks[0].name == "My watch"
        assert _count(db, PriceAlertRule) == 1


@pytest.mark.parametrize("source", ["ghostfolio", "futu", "ibkr"])
def test_position_sources_create_distinct_accounts_with_the_original_quantity_and_basis(imports, source):
    client, sessions = imports
    file = IBKR_FILE if source == "ibkr" else _snapshot(source)
    expected = [(0.12345678, 121.545), (2.5, 350.25)] if source == "ibkr" else [(0.12345678, 501.23)]
    preview = _preview(client, source, file)
    assert all(row.get("account") is None for row in preview["rows"])
    assert "U90234" not in json.dumps(preview)
    assert "synthetic-f46d2-account" not in json.dumps(preview)
    assert len(preview["accounts"]) == len(expected)
    with sessions() as db:
        assert _count(db, Account) == _count(db, Position) == 0

    result = _apply(client, preview)
    assert result.status_code == 200, result.text
    assert result.json()["created"] == len(expected)
    assert _preview(client, source, file)["summary"]["unchanged"] == len(expected)
    with sessions() as db:
        positions = db.scalars(select(Position).order_by(Position.id)).all()
        assert [(position.quantity, position.cost_price) for position in positions] == expected
        assert _count(db, Account) == len(expected)
        assert [binding.source for binding in db.scalars(select(SourceImportBinding))] == [source] * len(expected)


@pytest.mark.parametrize("reuse_token", [True, False])
def test_concurrent_apply_serializes_writes_and_retries_only_the_original_receipt(imports, reuse_token):
    client, sessions = imports
    first = _preview(client, "tradingview", "NASDAQ:AAPL")
    second = first if reuse_token else _preview(client, "tradingview", "NASDAQ:AAPL")
    barrier = Barrier(2)

    def apply_together(preview):
        barrier.wait(timeout=5)
        return _apply(client, preview)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(apply_together, [first, second]))
    if reuse_token:
        assert [response.status_code for response in results] == [200, 200]
        assert results[0].json() == results[1].json()
    else:
        assert sorted(response.status_code for response in results) == [200, 409]
        _error(next(response for response in results if response.status_code == 409), "source_import_conflict", 409)
    with sessions() as db:
        assert _count(db, Stock) == 1


def test_source_import_is_bound_to_an_authenticated_browser_session_and_market_revision(imports):
    client, sessions = imports
    preview = _preview(client, "tradingview", "NASDAQ:AAPL")
    login = client.post("/api/auth/login", json=LOGIN)
    assert login.status_code == 200, login.text
    other_session = _bearer(login.json()["token"])
    assert other_session["Authorization"] != client.headers["Authorization"]
    _error(_apply(client, preview, headers=other_session), "source_import_expired", 409)
    _error(_apply(client, preview, headers={"Authorization": ""}), "auth_required", 401)
    with sessions.begin() as db:
        scope = read_scope(db)
        store_preferences(db, revision=scope.revision, catalog_version=scope.catalog_version,
                          enabled_ids=["CN", "HK"], base_currency=scope.base_currency)
    _error(_apply(client, preview), "source_import_conflict", 409)
    refreshed = _preview(client, "tradingview", "NASDAQ:AAPL")
    assert refreshed["rows"][0]["reason"] == "market_disabled"
    with sessions() as db:
        assert _count(db, Stock) == 0


def test_missing_cost_can_enter_watchlist_only_with_explicit_selection(imports):
    client, sessions = imports
    file = _snapshot(positions=[_position(cost_price=None)])
    preview = _preview(client, "futu", file)
    row, = preview["rows"]
    assert (row["status"], row["reason"], row["can_watch"]) == ("needs_review", "cost_required", True)
    _error(_apply(client, preview), "source_import_nothing", 422)
    selected = _preview(client, "futu", file, selected=[row["id"]], watch_only=[row["id"]])
    response = _apply(client, selected)
    assert response.status_code == 200, response.text
    assert response.json()["watch_added"] == 1
    with sessions() as db:
        assert _count(db, Stock) == 1
        assert _count(db, Account) == _count(db, Position) == _count(db, SourceImportBinding) == 0


def test_detached_binding_reconnect_and_newer_snapshot_do_not_erase_unlisted_holdings(imports):
    client, sessions = imports
    old_file = _snapshot(positions=[_position(), _position(symbol="AAPL", asset_type="stock", quantity="1")])
    older = _preview(client, "futu", old_file)
    assert _apply(client, older).status_code == 200
    new_file = _snapshot(time="2026-12-25T12:00:00Z", positions=[_position(quantity="3.5")])
    newer = _preview(client, "futu", new_file)
    account, = newer["accounts"]
    account_id = account["target_id"]
    assert client.delete(f"{URL}/bindings/{account_id}").status_code == 200
    _error(_apply(client, newer), "source_import_conflict", 409)
    detached = _preview(client, "futu", new_file)
    assert detached["accounts"][0]["detached_id"] == account_id
    assert detached["rows"][0]["reason"] == "binding_detached"
    rebind = _preview(client, "futu", new_file, rebind=[account["key"]])
    result = _apply(client, rebind)
    assert result.status_code == 200, result.text
    assert result.json()["updated"] == 1
    assert {row["reason"] for row in _preview(client, "futu", old_file)["rows"]} == {"stale_snapshot"}
    with sessions() as db:
        assert _count(db, Account) == 1
        binding, = db.scalars(select(SourceImportBinding)).all()
        assert binding.account_id == account_id and binding.active
        assert {row.stock.symbol: row.quantity for row in db.scalars(select(Position))} == {"SPY": 3.5, "AAPL": 1}


def test_detached_binding_can_reconnect_with_an_identical_snapshot(imports):
    client, sessions = imports
    file = _snapshot()
    preview = _preview(client, "futu", file)
    assert _apply(client, preview).status_code == 200
    with sessions() as db:
        position, = db.scalars(select(Position)).all()
        saved = (position.id, position.quantity, position.cost_price, position.updated_at)
        account_id = position.account_id
    assert client.delete(f"{URL}/bindings/{account_id}").status_code == 200
    account, = preview["accounts"]
    reconnect = _preview(client, "futu", file, rebind=[account["key"]])
    assert reconnect["rows"][0]["reason"] == "binding_reconnect"
    result = _apply(client, reconnect)
    assert result.status_code == 200, result.text
    assert result.json()["updated"] == 0
    with sessions() as db:
        position, = db.scalars(select(Position)).all()
        binding, = db.scalars(select(SourceImportBinding)).all()
        assert (position.id, position.quantity, position.cost_price, position.updated_at) == saved
        assert binding.active and binding.account_id == account_id


def test_failed_write_rolls_back_stocks_account_bindings_and_positions(imports):
    client, sessions = imports
    file = _snapshot(positions=[_position(), _position(symbol="AAPL", asset_type="stock", quantity="2")])
    preview = _preview(client, "futu", file)
    with sessions.begin() as db:
        db.execute(text("""
            CREATE TRIGGER synthetic_failure BEFORE INSERT ON positions
            WHEN NEW.quantity = 2 BEGIN SELECT RAISE(ABORT, 'synthetic second-row failure'); END
        """))
    assert _apply(client, preview).status_code == 500
    with sessions.begin() as db:
        assert all(_count(db, model) == 0 for model in (Account, Stock, Position, SourceImportBinding))
        db.execute(text("DROP TRIGGER synthetic_failure"))
    recovered = _apply(client, preview)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["created"] == 2


def test_manual_invested_amount_blocks_update_until_cleared_via_position_api(imports):
    client, sessions = imports
    initial = _preview(client, "futu", _snapshot())
    assert _apply(client, initial).status_code == 200
    with sessions() as db:
        position_id = db.scalar(select(Position.id))

    set_override = client.put(f"/api/positions/{position_id}", json={"invested_amount": 500.0})
    assert set_override.status_code == 200 and set_override.json()["invested_amount"] == 500.0
    # Partial update omitting invested_amount keeps the manual override intact.
    keep_override = client.put(f"/api/positions/{position_id}", json={"trading_style": "long"})
    assert keep_override.status_code == 200 and keep_override.json()["invested_amount"] == 500.0

    updated_file = _snapshot(time="2026-12-25T12:00:00Z", positions=[_position(quantity="2", cost_price="510")])
    blocked = _preview(client, "futu", updated_file)
    assert blocked["rows"][0]["status"] == "needs_review"
    assert blocked["rows"][0]["reason"] == "manual_investment"

    cleared = client.put(f"/api/positions/{position_id}", json={"invested_amount": None})
    assert cleared.status_code == 200 and cleared.json()["invested_amount"] is None

    unblocked = _preview(client, "futu", updated_file)
    assert unblocked["rows"][0]["status"] == "update"
    applied = _apply(client, unblocked)
    assert applied.status_code == 200 and applied.json()["updated"] == 1
    with sessions() as db:
        position = db.get(Position, position_id)
        assert position.quantity == 2 and position.cost_price == 510 and position.invested_amount is None
        assert position.trading_style == "long"
