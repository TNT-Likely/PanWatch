"""Instance settings, per-market visibility and one-winner concurrency."""

from concurrent.futures import ThreadPoolExecutor
from itertools import combinations, product
from threading import Barrier

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from src.modules.market.api.markets import SettingsUpdate, put_market_settings
from src.platform.markets.scope import MarketScopeError, initialize_preferences, read_scope
from src.platform.persistence.database import Base
from src.platform.persistence.models import AppSettings


@pytest.fixture
def sessions(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'preferences.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        initialize_preferences(db)
    yield factory
    engine.dispose()


def save(db, scope, enabled, currency):
    return put_market_settings(SettingsUpdate(
        revision=scope.revision, catalog_version=scope.catalog_version,
        enabled_ids=list(enabled), base_currency=currency,
    ), db)


def test_all_market_combinations_and_base_currencies(sessions):
    markets = ("CN", "HK", "US")
    variants = [variant for n in range(1, 4) for variant in combinations(markets, n)]
    with sessions() as db:
        start = initialize_preferences(db)
        assert start.enabled_ids == markets and start.base_currency == "CNY"
        for enabled, currency in product(variants, ("CNY", "HKD", "USD")):
            previous = read_scope(db)
            result = save(db, previous, enabled, currency)
            current = read_scope(db)
            assert result["enabled_ids"] == current.enabled_ids == enabled
            assert result["base_currency"] == current.base_currency == currency
            assert set(current.disabled_ids) == set(markets).difference(enabled)
            assert save(db, current, enabled, currency)["revision"] == current.revision
        assert len(db.scalars(select(AppSettings)).all()) == 1


@pytest.mark.parametrize(("enabled", "currency", "error"), [
    ([], "CNY", "market_selection_empty"),
    (["CN", "CN"], "CNY", "market_duplicate"),
    (["ALL"], "CNY", "market_unknown"),
    (["CN"], "EUR", "base_currency_unsupported"),
])
def test_invalid_settings_leave_entire_row_unchanged(sessions, enabled, currency, error):
    with sessions() as db:
        before = read_scope(db)
        with pytest.raises(MarketScopeError) as caught:
            save(db, before, enabled, currency)
        assert caught.value.code == error
        assert read_scope(db) == before


def test_concurrent_updates_one_winner(sessions):
    barrier = Barrier(2)

    def switch(market):
        with sessions() as db:
            previous = read_scope(db)
            barrier.wait(timeout=5)
            try:
                return save(db, previous, [market], "USD")["enabled_ids"]
            except MarketScopeError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(switch, ("US", "HK")))
    assert result.count("market_settings_conflict") == 1
    with sessions() as db:
        assert read_scope(db).enabled_ids in result
        assert read_scope(db).base_currency == "USD"
