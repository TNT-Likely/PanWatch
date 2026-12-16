"""Research actions and derived output respect the saved market set."""

from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.modules.research import context_store
from src.modules.research.api import insights, recommendations
from src.modules.strategy import entry_candidates, strategy_catalog, strategy_engine
from src.platform.markets.scope import MarketScopeError, initialize_preferences, store_preferences
from src.platform.persistence import database
from src.platform.persistence.models import AgentPredictionOutcome, EntryCandidate, MarketRegimeSnapshot, StrategySignalRun


@pytest.fixture
def scoped_database(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'research.sqlite'}")
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    for module in (database, context_store, entry_candidates, strategy_catalog, strategy_engine, recommendations):
        monkeypatch.setattr(module, "SessionLocal", factory)
    with factory() as session:
        old = initialize_preferences(session)
        scope, _ = store_preferences(session, revision=old.revision, catalog_version=old.catalog_version,
                                     enabled_ids=["US"], base_currency="CNY")
        session.commit()
    yield factory, old, scope
    engine.dispose()


def test_closed_market_in_batch_is_rejected_before_market_data(scoped_database, monkeypatch):
    factory, _, _ = scoped_database
    monkeypatch.setattr(insights, "md_quote_rows", lambda *args: pytest.fail("quote fetch attempted"))
    with factory() as session, pytest.raises(MarketScopeError) as exc:
        insights.insights_batch(insights.InsightsBatchRequest(items=[
            insights.InsightItem(market="US", symbol="AAPL"),
            insights.InsightItem(market="HK", symbol="00700"),
        ]), session)
    assert exc.value.code == "market_disabled"


def test_latest_snapshot_ignores_closed_market_rows(scoped_database):
    factory, _, _ = scoped_database
    previous = (date.today() - timedelta(days=1)).isoformat()
    current = date.today().isoformat()
    with factory.begin() as session:
        for symbol, market, snapshot in (("00700", "HK", current), ("AAPL", "US", previous)):
            session.add(EntryCandidate(stock_symbol=symbol, stock_market=market, snapshot_date=snapshot))
            session.add(StrategySignalRun(stock_symbol=symbol, stock_market=market, snapshot_date=snapshot,
                                          strategy_code="fixture"))
            session.add(MarketRegimeSnapshot(market=market, snapshot_date=snapshot))

    assert recommendations._latest_strategy_snapshot() == previous
    assert entry_candidates.list_entry_candidates()["snapshot_date"] == previous
    assert strategy_engine.list_strategy_signals()["snapshot_date"] == previous
    assert [row["market"] for row in strategy_engine.list_market_regime_snapshots()["items"]] == ["US"]
    assert entry_candidates.list_entry_candidates(market="HK")["items"] == []


def test_prediction_queue_filters_market_and_rejects_stale_write(scoped_database):
    factory, old, scope = scoped_database
    previous = (date.today() - timedelta(days=10)).isoformat()
    with factory.begin() as session:
        for symbol, market in (("00700", "HK"), ("AAPL", "US")):
            session.add(AgentPredictionOutcome(agent_name="fixture", stock_symbol=symbol, stock_market=market,
                                               prediction_date=previous, horizon_days=1))

    pending = context_store.list_pending_prediction_outcomes(scope=scope)
    assert len(pending) == 1 and pending[0].stock_market == "US"
    outcome_id = pending[0].id
    details = {"record_id": outcome_id, "outcome_price": 110, "outcome_return_pct": 10}
    assert not context_store.mark_agent_prediction_outcome(**details, scope=old)
    assert context_store.mark_agent_prediction_outcome(**details, scope=scope)
    assert not context_store.mark_agent_prediction_outcome(**details, scope=scope)
    with factory() as session:
        hk = session.query(AgentPredictionOutcome).filter_by(stock_market="HK").one()
        assert hk.outcome_status == "pending"
