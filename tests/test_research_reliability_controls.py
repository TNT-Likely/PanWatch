"""Tests for decoupled research deadlines, streaming idle timeouts, schema failover, prior_plan caching, and DB log retention."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.modules.automation.daily_report import DailyReportAgent
from src.modules.research.orchestration import evidence, service
from src.modules.research.orchestration.gateway import ResearchModelGateway
from src.modules.research.orchestration.policies import MAX_SESSION_TIMEOUTS, PREPARE_TIMEOUTS, SESSION_TIMEOUTS, validate_config
from src.platform.ai.reasoning import clear_thinking_cache
from src.platform.observability.log_handler import DBLogHandler, INFRA_LOGGER_PREFIXES
from src.platform.persistence.database import Base
from src.platform.persistence.models import LogEntry
from test_investment_research_integration import collected, configure, host, make_context, scripts


def test_session_timeouts_no_longer_silently_cap_user_deadlines_at_180():
    assert SESSION_TIMEOUTS["daily_report"] == 600
    assert SESSION_TIMEOUTS["premarket_outlook"] == 480
    assert SESSION_TIMEOUTS["intraday_monitor"] == 120
    assert PREPARE_TIMEOUTS["daily_report"] == 45
    assert MAX_SESSION_TIMEOUTS["daily_report"] == 900

    _, policy = validate_config({"budget_enabled": True, "deadline_seconds": 720, "thinking_mode": "off"}, "daily_report")
    assert policy.deadline_seconds == 720
    assert policy.thinking_mode == "off"


def test_service_honors_explicit_deadline_beyond_180_and_records_diagnostics(host, monkeypatch):
    engine, model = host
    agent = DailyReportAgent()
    configure(engine, agent.name, budget_enabled=True, deadline_seconds=720, thinking_mode="off")
    monkeypatch.setattr(agent, "collect", collected)

    seen_timeouts = []
    orig_complete = model.complete

    async def spy_complete(**kwargs):
        seen_timeouts.append(kwargs.get("timeout"))
        return await orig_complete(**kwargs)

    monkeypatch.setattr(model, "complete", spy_complete)
    result = asyncio.run(agent.run(make_context("long-deadline")))
    assert result.raw_data["completion"] == "complete"
    assert seen_timeouts and seen_timeouts[0] > 600
    rt = result.raw_data["research_report"]["runtime"]
    assert rt["deadline_seconds"] == 720
    assert rt["prepare_seconds"] >= 0


def test_gateway_streaming_allows_slow_steady_tokens_and_fails_over_on_idle_stall(monkeypatch):
    clear_thinking_cache()
    monkeypatch.setattr("src.modules.research.orchestration.gateway.STREAM_IDLE_TIMEOUT_S", 0.08)

    async def stalled_stream(**kwargs):
        async def gen():
            await asyncio.sleep(0.5)
            yield SimpleNamespace(model="slow", usage=None, choices=[])
        return gen()

    async def steady_stream(**kwargs):
        async def gen():
            for piece in ('{"sum', 'mary":"', 'steady"}'):
                await asyncio.sleep(0.03)
                yield SimpleNamespace(
                    model="healthy-stream",
                    usage=None,
                    choices=[SimpleNamespace(finish_reason=None, delta=SimpleNamespace(content=piece, reasoning_content="think", tool_calls=[]))],
                )
            yield SimpleNamespace(
                model="healthy-stream",
                usage=SimpleNamespace(prompt_tokens=15, completion_tokens=8, completion_tokens_details=SimpleNamespace(reasoning_tokens=3)),
                choices=[SimpleNamespace(finish_reason="stop", delta=SimpleNamespace(content="", tool_calls=[]))],
            )
        return gen()

    def make_candidate(fn, name, thinking_mode="default"):
        sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(side_effect=fn))))
        return SimpleNamespace(
            model=name,
            base_url=f"https://{name}.test/v1",
            thinking_mode=thinking_mode,
            stream_research=True,
            client=SimpleNamespace(with_options=lambda **opts: sdk),
        )

    c1 = make_candidate(stalled_stream, "stalled-primary")
    c2 = make_candidate(steady_stream, "steady-backup")
    gw = ResearchModelGateway(SimpleNamespace(_iter_candidates=lambda: [(c1, "p/stalled"), (c2, "p/steady")]))
    reply = asyncio.run(gw.complete(role="technical", messages=[], tools=[], schema={}, max_output_tokens=1024, timeout=5, before_attempt=AsyncMock()))
    assert reply.content == '{"summary":"steady"}'
    assert reply.model == "healthy-stream"
    assert gw.reasoning_tokens == 3
    assert gw.failover_events and gw.failover_events[0]["from"] == "p/stalled"


def test_schema_validation_failure_demotes_weak_candidate_and_completes_on_healthy_fallback(host, monkeypatch):
    """Exercises real ResearchModelGateway demotion when a weak fallback returns invalid schema JSON."""
    engine, _ = host
    agent = DailyReportAgent()
    configure(engine, agent.name, budget_enabled=False)
    monkeypatch.setattr(agent, "collect", collected)

    healthy_model = scripts.Model()
    weak_calls = 0

    async def weak_create(**kwargs):
        nonlocal weak_calls
        weak_calls += 1
        # Invalid contract: summary is a dict instead of string (real glm-4v-flash failure mode)
        return SimpleNamespace(
            model="glm-4v-flash",
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=30),
            choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(
                content='{"summary":{"CN:600519":{"trend":"up"}},"claims":[],"verdict":"ready"}',
                tool_calls=[],
            ))],
        )

    async def healthy_create(**kwargs):
        # Delegate to scripts.Model to produce valid role contract JSON
        messages = kwargs["messages"]
        sys_msg = messages[0]["content"]
        role = sys_msg.split("You are the ", 1)[1].split(" research agent", 1)[0]
        reply = await healthy_model.complete(
            role=role, messages=messages, tools=kwargs.get("tools") or [],
            schema={}, max_output_tokens=kwargs.get("max_tokens"), timeout=10,
            before_attempt=AsyncMock(),
        )
        return SimpleNamespace(
            model="deepseek-v4-flash",
            usage=SimpleNamespace(prompt_tokens=120, completion_tokens=40),
            choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=reply.content, tool_calls=[]))],
        )

    def fake_client(fn, name):
        sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(side_effect=fn))))
        return SimpleNamespace(model=name, base_url=f"https://{name}.test/v1", client=SimpleNamespace(with_options=lambda **opts: sdk))

    c_weak = fake_client(weak_create, "glm-4v-flash")
    c_ok = fake_client(healthy_create, "deepseek-v4-flash")
    failover = SimpleNamespace(_iter_candidates=lambda: [(c_weak, "Zhipu/glm-4v-flash"), (c_ok, "DeepSeek/deepseek-v4-flash")])
    gw = ResearchModelGateway(failover)
    monkeypatch.setattr(service, "ResearchModelGateway", lambda _: gw)

    result = asyncio.run(agent.run(make_context("schema-switch")))
    assert result.raw_data["completion"] == "complete", result.raw_data.get("research_reason")
    assert weak_calls >= 2
    assert "Zhipu/glm-4v-flash" in gw.demoted_candidates
    assert any(ev["from"] == "Zhipu/glm-4v-flash" for ev in result.raw_data["research_report"]["runtime"]["failover_events"])


def test_log_handler_expanded_infra_prefixes_and_bounded_cleanup():
    assert "httpcore2" in INFRA_LOGGER_PREFIXES
    assert "apscheduler" in INFRA_LOGGER_PREFIXES
    assert "openai" in INFRA_LOGGER_PREFIXES

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    now = datetime.now(timezone.utc)
    db.bulk_insert_mappings(LogEntry, [
        {"timestamp": now, "level": "DEBUG", "logger_name": "httpcore2.http11", "message": f"m{i}"}
        for i in range(15)
    ])
    db.commit()

    handler = DBLogHandler.__new__(DBLogHandler)
    import src.platform.observability.log_handler as lh
    orig_infra, orig_total, orig_batch = lh.MAX_INFRA_LOG_ENTRIES, lh.MAX_LOG_ENTRIES_TOTAL, lh.CLEANUP_BATCH_LIMIT
    try:
        lh.MAX_INFRA_LOG_ENTRIES = 5
        lh.MAX_LOG_ENTRIES_TOTAL = 8
        lh.CLEANUP_BATCH_LIMIT = 4
        handler._cleanup(db)
        remaining = db.query(LogEntry).count()
        assert remaining < 15
    finally:
        lh.MAX_INFRA_LOG_ENTRIES, lh.MAX_LOG_ENTRIES_TOTAL, lh.CLEANUP_BATCH_LIMIT = orig_infra, orig_total, orig_batch
        db.close()


def test_migration_153_creates_real_history_and_run_indexes():
    from sqlalchemy import create_engine, text
    from src.platform.persistence.migrations import _m153_research_history_lookup_indexes
    from src.platform.persistence.models import Base

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        _m153_research_history_lookup_indexes(conn)
        indexes = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='index'")).fetchall()
        }
    assert "ix_analysis_history_agent_updated" in indexes
    assert "ix_research_runs_agent_finished" in indexes
