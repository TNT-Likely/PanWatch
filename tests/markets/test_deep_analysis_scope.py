"""Deep analysis keeps its result only while the target market stays in its starting state."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine, select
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
