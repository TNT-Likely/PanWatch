"""Deep analysis keeps its result only while the target market stays in its starting state."""

import asyncio
from pathlib import Path
from shutil import copyfile, copytree
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from src.modules.automation import base as agent_base
from src.modules.automation.base import AgentContext, PortfolioInfo
from src.modules.automation import suggestion_pool
from src.modules.automation.tradingagents import agent as agent_module
from src.modules.automation.tradingagents.agent import TradingAgentsAgent
from src.modules.market.api.markets import SettingsUpdate, put_market_settings
from src.modules.research import analysis_history
from src.modules.research.analysis_history import AnalysisHistory
from src.platform.markets.scope import read_scope
from src.platform.marketdata.models import MarketCode
from src.platform.persistence.database import Base
from src.platform.persistence.models import StockSuggestion
from src.platform.runtime.config import AppConfig, Settings, StockConfig

STATE = {"decision": "BUY", "final_state": {"final_trade_decision": "估值修复 + 资金流持续净流入"}, "cost_usd": 0.0}


@pytest.fixture
def instance(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'deep-analysis.sqlite'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    def scope():
        with factory() as session:
            return read_scope(session)

    def change(enabled):
        with factory() as session:
            current = read_scope(session)
            put_market_settings(SettingsUpdate(revision=current.revision, catalog_version=current.catalog_version,
                                               enabled_ids=enabled, base_currency=current.base_currency), session)

    for module in (analysis_history, suggestion_pool):
        monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(agent_module, "SessionLocal", factory)
    monkeypatch.setattr(agent_module, "active_scope", scope)
    monkeypatch.setattr(agent_base, "check_and_mark_notify", lambda **kwargs: True)
    # The upstream library is not needed here. Importing it before a later test first loads
    # WeasyPrint crashes that load on a host without Pango, so keep it out of the process.
    monkeypatch.setattr(TradingAgentsAgent, "_check_availability", lambda self: (True, ""))
    agent = TradingAgentsAgent()

    async def collect(context):
        return {"stock": context.config.watchlist[0], "quote": {"current_price": 100}}

    agent.collect = collect
    yield agent, factory, change, []
    engine.dispose()


def analyse(instance, during=None):
    """Run the deep analysis for one mainland stock; the model graph is replaced by a fixed result."""
    agent, _, _, calls = instance

    def graph(**kwargs):
        calls.append(kwargs["symbol"])
        if during:
            during()
        return STATE

    agent._run_tradingagents_sync = graph
    context = AgentContext(
        MagicMock(base_url="https://api.example.com", model="script", api_key="sk-test"),
        SimpleNamespace(notify_with_result=AsyncMock(return_value={"success": True})),
        AppConfig(Settings(_env_file=None), [StockConfig(symbol="600519", market=MarketCode.CN, name="Synthetic")]),
        portfolio=PortfolioInfo(),
    )
    return asyncio.run(agent.run(context)), context



@pytest.mark.parametrize("transition", ["target_closed", "closed_and_reopened"])
def test_deep_analysis_is_discarded_when_its_market_changes_during_the_run(instance, transition):
    agent, factory, change, calls = instance

    def during():
        change(["HK", "US"])
        if transition == "closed_and_reopened":
            change(["CN", "HK", "US"])

    result, context = analyse(instance, during)
    assert calls == ["600519"]
    assert result.raw_data["skipped"] is True and result.raw_data["research_reason"] == "market_scope_changed"
    context.notifier.notify_with_result.assert_not_awaited()
    with factory() as db:
        assert db.scalars(select(AnalysisHistory)).first() is None
        assert db.scalars(select(StockSuggestion)).first() is None


def test_deep_analysis_is_kept_when_only_another_market_changes(instance):
    agent, factory, change, calls = instance
    result, context = analyse(instance, lambda: change(["CN", "US"]))
    assert calls == ["600519"] and "skipped" not in result.raw_data
    context.notifier.notify_with_result.assert_awaited_once()
    with factory() as db:
        assert db.scalars(select(AnalysisHistory)).one().raw_data["market_revisions"] == {"CN": ""}
        assert db.scalars(select(StockSuggestion)).one().stock_market == "CN"


def test_same_day_cache_expires_when_its_market_is_switched(instance):
    agent, factory, change, calls = instance
    result, _ = analyse(instance)
    assert "from_cache" not in result.raw_data
    result, _ = analyse(instance)
    assert calls == ["600519"] and result.raw_data["from_cache"] is True

    change(["HK", "US"])
    change(["CN", "HK", "US"])
    result, _ = analyse(instance)
    assert calls == ["600519", "600519"] and "from_cache" not in result.raw_data
    with factory() as db:
        history = db.scalars(select(AnalysisHistory)).one()
        assert history.raw_data["market_revisions"] == {"CN": dict(read_scope(db).closed_revisions)["CN"]}


def test_market_switch_during_diagnostics_prevents_all_business_writes(instance, monkeypatch):
    agent, factory, change, _ = instance
    monkeypatch.setattr(agent, "_collect_toolkit_diagnostic", lambda _trace: change(["HK", "US"]))

    result, context = analyse(instance)
    assert result.raw_data["research_reason"] == "market_scope_changed"
    context.notifier.notify_with_result.assert_not_awaited()
    with factory() as db:
        assert db.query(AnalysisHistory).count() == db.query(StockSuggestion).count() == 0


def test_market_switch_after_commit_suppresses_notification_before_dispatch(instance, monkeypatch):
    _, factory, change, _ = instance

    def check_notify(**kwargs):
        change(["HK", "US"])
        change(["CN", "HK", "US"])
        return True

    monkeypatch.setattr(agent_base, "check_and_mark_notify", check_notify)
    result, context = analyse(instance)
    assert result.raw_data["notify_skipped"] == "market_scope_changed"
    context.notifier.notify_with_result.assert_not_awaited()
    with factory() as db:
        assert db.query(AnalysisHistory).count() == db.query(StockSuggestion).count() == 1


def test_same_ticker_keeps_separate_dispatch_history_cache_and_active_trace(instance, tmp_path, monkeypatch):
    from src.modules.automation.agent_runs import find_active_tradingagents_trace, new_tradingagents_trace
    from src.modules.automation.api.agents import get_tradingagents_latest
    from src.platform.markets import registry
    from src.platform.persistence.models import AgentRun

    agent, factory, change, _ = instance
    definitions = tmp_path / "definitions"
    copytree(registry._DEFINITIONS_ROOT, definitions)
    sample = definitions / "zz" / "market.yaml"
    sample.parent.mkdir()
    copyfile(Path(__file__).resolve().parents[2] / "frontend/public/guides/market.example.yaml", sample)
    monkeypatch.setattr(registry, "_DEFINITIONS_ROOT", definitions)
    registry.get_registry.cache_clear()
    try:
        change(["HK", "ZZ"])
        calls = []
        stocks = [StockConfig(symbol="00700", market=MarketCode(market), name=market) for market in ("HK", "ZZ")]

        def graph(**kwargs):
            calls.append(kwargs["market"])
            return STATE

        monkeypatch.setattr(agent, "_run_tradingagents_sync", graph)
        context = AgentContext(
            MagicMock(base_url="https://api.example.com", model="script", api_key="qa-key"),
            SimpleNamespace(notify_with_result=AsyncMock(return_value={"success": True})),
            AppConfig(Settings(_env_file=None), stocks),
        )
        asyncio.run(agent.run_single(context, "00700", market="HK"))
        asyncio.run(agent.run_single(context, "00700", market="ZZ"))
        cached = asyncio.run(agent.run_single(context, "00700", market="HK"))
        assert calls == ["HK", "ZZ"]
        assert cached.raw_data["from_cache"] is True and cached.raw_data["stock_market"] == "HK"

        traces = {market: new_tradingagents_trace("00700", market) for market in ("HK", "ZZ")}
        with factory.begin() as db:
            assert {row.stock_market for row in db.scalars(select(AnalysisHistory))} == {"HK", "ZZ"}
            assert {row.stock_market for row in db.scalars(select(StockSuggestion))} == {"HK", "ZZ"}
            for market, trace in traces.items():
                db.add(AgentRun(agent_name="tradingagents", status="running", trace_id=trace))
                db.flush()
                assert find_active_tradingagents_trace(db, "00700", market) == trace
                assert get_tradingagents_latest("00700", db=db, market=market)["stock_market"] == market
    finally:
        registry.get_registry.cache_clear()


def test_history_migration_preserves_old_rows_and_can_store_same_symbol_in_two_markets():
    from src.platform.persistence.migrations import _m155_analysis_history_market

    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE stocks (symbol VARCHAR, market VARCHAR)"))
            conn.execute(text("""
                CREATE TABLE analysis_history (id INTEGER PRIMARY KEY, agent_name VARCHAR NOT NULL,
                    stock_symbol VARCHAR NOT NULL, analysis_date VARCHAR NOT NULL, raw_data JSON, content VARCHAR,
                    CONSTRAINT uq_agent_stock_date UNIQUE (agent_name, stock_symbol, analysis_date))
            """))
            conn.execute(text("CREATE INDEX history_date ON analysis_history (analysis_date)"))
            conn.execute(text("""
                INSERT INTO analysis_history (id, agent_name, stock_symbol, analysis_date, raw_data, content)
                VALUES (7, 'tradingagents', '00700', '2026-12-18', :scope, 'Hong Kong analysis'),
                       (8, 'daily_report', '*', '2026-12-18', '{}', 'Daily report')
            """), {"scope": '{"market_revisions": {"HK": ""}}'})
            _m155_analysis_history_market(conn)
            _m155_analysis_history_market(conn)
            conn.execute(text("""
                INSERT INTO analysis_history (agent_name, stock_symbol, stock_market, analysis_date, content)
                VALUES ('tradingagents', '00700', 'ZZ', '2026-12-18', 'Example market analysis')
            """))
            rows = conn.execute(text("SELECT id, stock_market, content FROM analysis_history ORDER BY id"))
            assert rows.all() == [(7, "HK", "Hong Kong analysis"), (8, "", "Daily report"), (9, "ZZ", "Example market analysis")]
            assert "history_date" in {row[1] for row in conn.execute(text("PRAGMA index_list(analysis_history)"))}
    finally:
        engine.dispose()
