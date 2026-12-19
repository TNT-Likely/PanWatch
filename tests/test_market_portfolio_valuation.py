from decimal import Decimal
from itertools import combinations

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.modules.portfolio.api import accounts as api
from src.modules.portfolio.position_import import PositionImportError, preview_or_apply_positions
from src.platform.marketdata.fx_service import fx_service
from src.platform.markets.scope import MarketScopeError, initialize_preferences, read_scope, store_preferences
from src.platform.persistence.database import Base, get_db
from src.platform.persistence.migrations import _m154_account_cash_currency
from src.platform.persistence.models import Account, Position, Stock
from src.platform.scheduling import trading_calendar


EXPECTED_ASSETS = {
    ("CN",): (2500, 3125, 333.33),
    ("HK",): (3500, 4375, 466.67),
    ("US",): (4500, 5625, 600),
    ("CN", "HK"): (4500, 5625, 600),
    ("CN", "US"): (5500, 6875, 733.33),
    ("HK", "US"): (6500, 8125, 866.67),
    ("CN", "HK", "US"): (7500, 9375, 1000),
}


@pytest.fixture
def portfolio(monkeypatch, portfolio_fx):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    rates, _ = portfolio_fx
    rates.update(fx_shkdcny=Decimal("0.8"), fx_susdcny=Decimal("7.5"))
    monkeypatch.setattr(trading_calendar, "market_status", lambda *_: "trading")
    quotes = {
        ("CN", "600000"): {"current_price": 100, "prev_close": 99},
        ("HK", "00700"): {"current_price": 25, "prev_close": 25.25},
        ("US", "AAPL"): {"current_price": 40, "prev_close": 39.6},
    }
    fetched = []

    def fetch(stocks):
        keys = [(s.market, s.symbol) for s in stocks]
        fetched.extend(market for market, _ in keys)
        return {key: quotes[key] for key in keys if key in quotes}

    monkeypatch.setattr(api, "_fetch_quotes_for_stocks", fetch)
    with Session(engine) as db:
        initialize_preferences(db)
        a = Account(name="A", available_funds=1000)
        b = Account(name="B", available_funds=500)
        c = Account(name="C", available_funds=9999, enabled=False)
        db.add_all([a, b, c])
        db.flush()
        positions = []
        for owner, market, symbol, cost, quantity in (
            (a, "CN", "600000", 90, 10),
            (a, "HK", "00700", 22.5, 100),
            (b, "US", "AAPL", 44, 10),
            (c, "CN", "601000", 32, 50),
        ):
            stock = Stock(market=market, symbol=symbol, name=symbol)
            positions.append(Position(account=owner, stock=stock, cost_price=cost, quantity=quantity))
        db.add_all(positions)
        db.commit()
        yield db, a, b, positions, fetched
    engine.dispose()


def _select(db, markets, currency):
    scope = read_scope(db)
    next_scope, _ = store_preferences(db, revision=scope.revision, catalog_version=scope.catalog_version,
                                     enabled_ids=list(markets), base_currency=currency)
    db.commit()
    return next_scope


@pytest.mark.parametrize("markets", [c for n in range(1, 4) for c in combinations(("CN", "HK", "US"), n)])
@pytest.mark.parametrize("currency,index", [("CNY", 0), ("HKD", 1), ("USD", 2)])
def test_all_market_and_currency_states(portfolio, markets, currency, index):
    db, _, b, positions, fetched = portfolio
    scope = _select(db, markets, currency)
    response = api.get_portfolio_summary(db=db, valuation="base")
    assert response["base_currency"] == currency
    assert response["revision"] == scope.revision
    assert response["total"]["assets"] == {"value": EXPECTED_ASSETS[markets][index], "coverage": "complete"}
    assert response["disabled_position_count"] == 3 - len(markets)
    assert set(fetched) == set(markets)

    visible = {p["id"] for a in response["accounts"] for p in a["positions"]}
    calls_before = fetched[:]
    archive = api.get_disabled_positions(db=db)
    archived = {p["id"] for p in archive["items"]}
    assert fetched == calls_before and set(archive) == {"items", "revision", "catalog_version"}
    assert visible.isdisjoint(archived)
    assert visible | archived == {p.id for p in positions[:3]}
    assert b.available_funds == 500 and b.cash_currency == "CNY"

    legacy = api.get_portfolio_summary(db=db)
    assert legacy["base_currency"] == "CNY"
    assert legacy["total"]["total_assets"] == EXPECTED_ASSETS[markets][0]


def test_missing_fx_keeps_native_quote_and_marks_known_assets(portfolio, portfolio_fx):
    db, _, _, positions, _ = portfolio
    rates, _ = portfolio_fx
    rates.pop("fx_susdcny")
    _select(db, ["CN", "US"], "CNY")
    result = api.get_portfolio_summary(db=db, valuation="base")
    assert result["total"]["assets"] == {
        "value": None, "known_value": 2500, "coverage": "partial",
        "missing": [{"position_id": positions[2].id, "reason": "fx_missing", "from": "USD", "to": "CNY"}],
    }
    assert result["accounts"][1]["positions"][0]["market_value"] == 400
    assert result["accounts"][1]["positions"][0]["market_value_base"] is None


def test_closed_positions_reject_mutations_and_return_with_original_ids(portfolio):
    db, a, _, positions, _ = portfolio
    _select(db, ["CN", "US"], "USD")
    ident = positions[1].id
    with pytest.raises(MarketScopeError, match="已关闭"):
        api.delete_position(ident, db)
    db.rollback()
    with pytest.raises(MarketScopeError, match="已关闭"):
        api.delete_account(a.id, db)
    db.rollback()
    with pytest.raises(PositionImportError, match="未写入"):
        preview_or_apply_positions(db, [
            {"account_id": a.id, "symbol": "600000", "market": "CN", "quantity": 1, "cost_price": 1},
            {"account_id": a.id, "symbol": "00700", "market": "HK", "quantity": 1, "cost_price": 1},
        ], dry_run=False)
    assert positions[0].quantity == 10
    _select(db, ["HK"], "USD")
    summary = api.get_portfolio_summary(db=db, valuation="base")
    retained = summary["accounts"][0]["positions"][0]
    assert (retained["id"], retained["quantity"], retained["cost_price"]) == (ident, 100, 22.5)


def test_native_currency_update_and_correction(portfolio):
    db, _, _, _, _ = portfolio
    account = api.create_account(api.AccountCreate(name="USD", available_funds=100, cash_currency="USD"), db)
    account_id = account.id
    _select(db, ["CN"], "HKD")
    summary = api.get_portfolio_summary(db=db, valuation="base")
    assert summary["accounts"][-1]["cash"] == {"currency": "USD", "amount": 100, "amount_base": 937.5}
    assert api.get_account(account_id, db)["available_funds"] == 750
    assert api.get_account(account_id, db, amounts="native").available_funds == 100
    with pytest.raises(HTTPException) as exc:
        api.update_account(account_id, api.AccountUpdate(available_funds=750), db)
    assert exc.value.status_code == 409
    db.rollback()
    with pytest.raises(HTTPException) as exc:
        api.correct_cash_currency(account_id, api.CashCurrencyCorrection(
            expected_balance=99, expected_currency="USD", cash_currency="HKD"), db)
    assert exc.value.status_code == 409
    db.rollback()
    result = api.correct_cash_currency(account_id, api.CashCurrencyCorrection(
        expected_balance=100, expected_currency="USD", cash_currency="HKD"), db)
    assert result.available_funds == 100 and result.cash_currency == "HKD"


def test_old_cash_migration_is_idempotent():
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE accounts (id INT PRIMARY KEY, available_funds FLOAT)")
            conn.exec_driver_sql("INSERT INTO accounts VALUES (3, 123.45)")
            _m154_account_cash_currency(conn)
            _m154_account_cash_currency(conn)
            assert conn.exec_driver_sql("SELECT * FROM accounts").one() == (3, 123.45, "CNY")
    finally:
        engine.dispose()


def test_fx_identity_without_network_and_cross_pairs(portfolio_fx):
    rates, calls = portfolio_fx
    assert fx_service.snapshot({"USD"}, "USD").rate("USD") == Decimal(1)
    assert not calls
    rates.update(fx_shkdcny=Decimal("0.8"), fx_susdcny=Decimal("7.5"))
    snapshot = fx_service.snapshot({"USD", "CNY"}, "HKD")
    assert snapshot.rate("USD") == Decimal("9.375")
    assert snapshot.rate("CNY") == Decimal("1.25")
    before = len(calls)
    assert fx_service.snapshot({"USD"}, "HKD", refresh=False).rate("USD") == Decimal("9.375")
    assert len(calls) == before


def test_retained_holdings_require_login_and_return_read_only_dto(portfolio, monkeypatch):
    from src.bootstrap.application import app
    from src.modules.administration.api.auth import hash_password, set_password_hash, set_stored_username

    db, _, _, positions, fetched = portfolio
    _select(db, ["CN", "US"], "USD")
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    client = TestClient(app)
    archive_path = "/api/portfolio/disabled-positions"
    assert client.get(archive_path).status_code == 401
    set_stored_username(db, "Portfolio-fixture")
    set_password_hash(db, hash_password("Portfolio-fixture-password-123"))
    login = client.post("/api/auth/login", json={
        "username": "Portfolio-fixture", "password": "Portfolio-fixture-password-123",
    })
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['data']['token']}"}
    archived = client.get(archive_path, headers=headers)
    assert archived.status_code == 200
    item, = archived.json()["data"]["items"]
    assert item["id"] == positions[1].id and item["currency"] == "HKD" and item["cost_amount"] == 2250
    assert not fetched
    rejected = client.delete(f"/api/positions/{positions[1].id}", headers=headers)
    assert rejected.status_code == 409 and rejected.json()["error_code"] == "market_disabled"
    active = client.get("/api/portfolio/summary?valuation=base", headers=headers)
    assert active.status_code == 200 and active.json()["data"]["total"]["assets"]["value"] == 733.33


def _signed_client(db, monkeypatch):
    from src.bootstrap.application import app
    from src.modules.administration.api.auth import hash_password, set_password_hash, set_stored_username

    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    client = TestClient(app)
    set_stored_username(db, "Portfolio-fixture")
    set_password_hash(db, hash_password("Portfolio-fixture-password-123"))
    login = client.post("/api/auth/login", json={
        "username": "Portfolio-fixture", "password": "Portfolio-fixture-password-123",
    })
    return client, {"Authorization": f"Bearer {login.json()['data']['token']}"}


def test_position_list_keeps_disabled_accounts_and_hides_closed_markets(portfolio, monkeypatch):
    """The position list keeps the positions of disabled accounts; closed markets move to the archive."""
    db, _, _, positions, _ = portfolio
    client, headers = _signed_client(db, monkeypatch)
    disabled_account = positions[3].account_id
    listed = client.get("/api/positions", headers=headers).json()["data"]
    assert [row["id"] for row in listed] == [position.id for position in positions]
    own = client.get("/api/positions", headers=headers, params={"account_id": disabled_account}).json()["data"]
    assert [row["id"] for row in own] == [positions[3].id]

    _select(db, ["CN", "US"], "CNY")
    listed = client.get("/api/positions", headers=headers).json()["data"]
    assert [row["id"] for row in listed] == [positions[0].id, positions[2].id, positions[3].id]
    archived = client.get("/api/portfolio/disabled-positions", headers=headers).json()["data"]["items"]
    assert [row["id"] for row in archived] == [positions[1].id]
    # A position of a disabled account can still be edited, so the list has to keep showing it.
    changed = client.put(f"/api/positions/{positions[3].id}", headers=headers, json={"cost_price": 33})
    assert changed.status_code == 200


def test_default_account_view_reports_cny_cash_as_stored(portfolio, monkeypatch):
    """The default account view is what released clients read and write back: CNY cash is not rounded."""
    db, a, b, _, _ = portfolio
    a.available_funds, b.available_funds = 70.125, 100
    b.cash_currency = "HKD"
    db.commit()
    client, headers = _signed_client(db, monkeypatch)
    rows = {row["id"]: row for row in client.get("/api/accounts", headers=headers).json()["data"]}
    assert (rows[a.id]["available_funds"], rows[a.id]["cash_currency"]) == (70.125, "CNY")
    assert rows[b.id]["available_funds"] == 80  # 100 HKD at the fixture rate of 0.8
    single = client.get(f"/api/accounts/{a.id}", headers=headers).json()["data"]
    assert single["available_funds"] == 70.125
    native = client.get("/api/accounts", headers=headers, params={"amounts": "native"}).json()["data"]
    assert [row["available_funds"] for row in native[:2]] == [70.125, 100]
