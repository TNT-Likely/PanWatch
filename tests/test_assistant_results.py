"""Trusted assistant results remain deterministic and restorable."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from copy import deepcopy

import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.platform.persistence.database import Base
from src.platform.persistence.models import ChatConversation  # noqa: F401
from src.platform.tasking.contracts import TaskEventType, TaskStatus


def _invocation(
    tool_name: str,
    *,
    call_id: str,
    data: dict,
    arguments: dict | None = None,
    sources: list[dict] | None = None,
    observed_at: datetime | None = None,
    summary: str = "查询完成",
):
    return SimpleNamespace(
        call_id=call_id,
        tool_name=tool_name,
        status="completed",
        summary=summary,
        arguments=arguments or {},
        result_data=data,
        source_data=sources or [],
        observed_at=observed_at or datetime.now(UTC),
    )


def test_deterministic_result_uses_fields_and_flags_timepoint_discrepancies():
    from src.modules.assistant.result_builder import build_deterministic_assistant_result

    observed = datetime.now(UTC)
    result = build_deterministic_assistant_result(
        task_id=7,
        answer="结论。",
        language="zh-CN",
        invocations=[
            _invocation(
                "get_stock_quote",
                call_id="quote-1",
                data={"symbol": "600519", "market": "CN", "current_price": 105, "change_pct": 2.5},
                arguments={"symbol": "600519", "market": "CN"},
                sources=[{"name": "行情", "as_of": observed.isoformat()}],
                observed_at=observed,
            ),
            _invocation(
                "get_kline_summary",
                call_id="kline-1",
                data={"last_close": 100, "trend": "多头排列", "asof": "2026-09-28"},
                arguments={"symbol": "600519", "market": "CN"},
                sources=[{"name": "K 线", "as_of": "2026-09-28", "period_start": "2026-06-01", "period_end": "2026-09-28"}],
                observed_at=observed,
            ),
        ],
    )

    assert any("来源报价为 105" in fact.text for fact in result.facts)
    assert any("收盘价 100" in fact.text and "多头排列" in fact.text for fact in result.facts)
    assert any("时点不同" in risk for risk in result.risks)
    assert any(
        action.kind == "navigate"
        and action.payload["path"] == "/portfolio?view=kline&symbol=600519&market=CN"
        for action in result.next_actions
    )


def test_deterministic_result_reports_missing_fields_and_stale_evidence():
    from src.modules.assistant.result_builder import build_deterministic_assistant_result

    result = build_deterministic_assistant_result(
        task_id=8,
        answer="未取得完整数据。",
        language="zh-CN",
        invocations=[
            _invocation(
                "get_stock_quote",
                call_id="quote-1",
                data={"symbol": "00700", "market": "HK", "current_price": None},
                arguments={"symbol": "00700", "market": "HK"},
                sources=[{"name": "行情", "as_of": (datetime.now(UTC) - timedelta(days=2)).isoformat()}],
            ),
            _invocation(
                "get_stock_news",
                call_id="news-1",
                data={"symbol": "00700", "market": "HK", "items": []},
                arguments={"symbol": "00700", "market": "HK"},
                sources=[{"name": "新闻"}],
            ),
        ],
    )

    assert any("缺少最新价" in item for item in result.missing_data)
    assert any("未检索到新闻" in item for item in result.missing_data)
    assert any("已经过期" in item for item in result.risks)


def test_conversation_restores_legacy_result_and_trace_without_answer_payload():
    from src.modules.assistant.repository import AssistantRepository
    from src.modules.assistant.service import AssistantService

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    repository = AssistantRepository(session)
    conversation = repository.create_conversation(
        stock_symbol=None, stock_market=None, initial_context=None
    )
    task = repository.create_task(
        conversation_id=conversation.id, user_message_id=None, context={}
    )
    repository.claim_task(task.id)
    repository.append_task_event(
        task.id,
        TaskEventType.CONTEXT_PREPARED,
        status=TaskStatus.RUNNING,
        data={"compressed": False},
    )
    repository.record_tool_started(
        task.id,
        call_id="quote-1",
        tool_name="get_stock_quote",
        arguments={"symbol": "600519", "market": "CN"},
    )
    repository.record_tool_completed(
        task.id,
        call_id="quote-1",
        tool_name="get_stock_quote",
        summary="贵州茅台最新价 100。",
        result_data={},
        sources=[{"name": "历史行情"}],
        observed_at=datetime.now(UTC),
    )
    message = repository.complete_task_with_message(
        task.id, conversation.id, "历史结论。", result_data=None
    )
    assert message is not None

    service = AssistantService(repository)
    service._report_language = lambda: "zh-CN"  # type: ignore[method-assign]
    restored = service.get_conversation(conversation.id)
    assistant_message = next(item for item in restored.messages if item.role == "assistant")

    assert assistant_message.result is not None
    assert assistant_message.result.facts[0].text == "贵州茅台最新价 100。"
    assert assistant_message.trace is not None
    assert [item["event"] for item in assistant_message.trace] == [
        "task_created",
        "task_queued",
        "run_started",
        "context_prepared",
        "tool_call_start",
        "tool_result",
        "done",
    ]
    done = assistant_message.trace[-1]["data"]
    assert "content" not in done and "result" not in done

    invocation = repository.list_task_tool_invocations(task.id)[0]
    assert invocation.result_data == {}
    session.close()
    engine.dispose()


def test_discovery_and_rule_snapshots_do_not_report_missing_source_time():
    from src.modules.assistant.result_builder import build_deterministic_assistant_result

    queried_at = datetime(2026, 10, 9, 1, 24, tzinfo=UTC)
    result = build_deterministic_assistant_result(
        task_id=9, answer="只读查询完成。", language="zh-CN",
        invocations=[
            _invocation("tool_search", call_id="search", data={}, observed_at=queried_at),
            _invocation("get_price_alerts", call_id="rules", data={"items": []}, observed_at=queried_at),
            _invocation("get_monitoring_health", call_id="health", data={},
                        sources=[{"name": "Health", "as_of": queried_at.isoformat()}], observed_at=queried_at),
        ],
    )
    assert [item.evidence_kind for item in result.evidence] == ["tool_discovery", "local_snapshot", "local_snapshot"]
    assert result.evidence[0].data_at is None
    assert result.evidence[1].data_at == queried_at.isoformat()
    assert result.evidence[1].freshness_basis == "observed_at"
    assert not result.risks


@pytest.mark.parametrize("tool", ["check_watch_request", "search_stocks", "get_market_status", "get_watchlist", "get_notification_channels", "create_price_alert", "update_price_alert", "delete_price_alert"])
def test_local_metadata_time_is_not_a_missing_market_timestamp(tool):
    from src.modules.assistant.result_schemas import AssistantResult, SOURCE_TIME_WARNINGS

    historical = "2026-10-08T22:24:48Z"
    result = AssistantResult.model_validate({"evidence": [{"id": "local", "tool_name": tool, "source_name": "local", "summary": "snapshot", "observed_at": historical, "freshness": "unknown"}], "risks": [SOURCE_TIME_WARNINGS["zh-CN"]]})
    assert result.evidence[0].evidence_kind == "local_snapshot"
    assert result.evidence[0].data_at == "2026-10-08T22:24:48+00:00"
    assert not result.risks


@pytest.mark.parametrize("tool", ["get_stock_quote", "get_stock_news", "get_stock_events", "get_research_history", "get_portfolio"])
def test_external_or_mixed_valuation_sources_still_require_source_time(tool):
    from src.modules.assistant.result_schemas import AssistantResult, SOURCE_TIME_WARNINGS

    result = AssistantResult.model_validate({"evidence": [{"id": "external", "tool_name": tool, "source_name": "source", "summary": "source", "observed_at": "2026-10-08T22:24:48Z", "freshness": "unknown"}], "risks": [SOURCE_TIME_WARNINGS["zh-CN"]]})
    assert result.evidence[0].data_at is None
    assert result.evidence[0].needs_source_time_warning
    assert result.risks == [SOURCE_TIME_WARNINGS["zh-CN"]]


@pytest.mark.parametrize("language", ["zh-CN", "en-US"])
@pytest.mark.parametrize("external", [False, True])
def test_restored_results_remove_only_unsupported_time_warnings(language, external):
    from src.modules.assistant.result_schemas import SOURCE_TIME_WARNINGS, AssistantResult

    historical_at = "2026-10-08T22:24:48+00:00"
    evidence = [{"id": "rules", "tool_name": "get_price_alerts", "source_name": "Rules", "summary": "6 rules",
                 "observed_at": historical_at, "data_at": None, "freshness": "unknown"}]
    if external:
        evidence.append({"id": "news", "tool_name": "get_stock_news", "source_name": "News", "summary": "News", "observed_at": historical_at, "freshness": "unknown"})
    payload = {"evidence": evidence, "risks": [SOURCE_TIME_WARNINGS[language], "Keep this independent risk"]}
    before = deepcopy(payload)
    result = AssistantResult.model_validate(payload)
    assert result.evidence[0].data_at == historical_at
    assert result.evidence[0].evidence_kind == "local_snapshot"
    assert (SOURCE_TIME_WARNINGS[language] in result.risks) is external
    assert "Keep this independent risk" in result.risks
    if external:
        assert result.evidence[1].data_at is None
        assert result.evidence[1].evidence_kind == "source_data"
        assert result.evidence[1].needs_source_time_warning
    assert payload == before


def test_history_and_task_snapshots_normalize_without_rewriting_stored_result():
    from src.modules.assistant.repository import AssistantRepository
    from src.modules.assistant.service import AssistantService
    from src.modules.assistant.result_schemas import SOURCE_TIME_WARNINGS

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as session:
        repository = AssistantRepository(session)
        conversation = repository.create_conversation(stock_symbol=None, stock_market=None, initial_context=None)
        task = repository.create_task(conversation_id=conversation.id, user_message_id=None, context={})
        repository.claim_task(task.id)
        legacy = {"evidence": [{"id": "rules", "tool_name": "get_price_alerts", "source_name": "Rules", "summary": "6 rules",
                                "observed_at": "2026-10-08T22:24:48Z", "freshness": "unknown"}],
                  "risks": [SOURCE_TIME_WARNINGS["zh-CN"]]}
        repository.complete_task_with_message(task.id, conversation.id, "历史查询。", result_data=legacy)
        service = AssistantService(repository)
        service._report_language = lambda: "zh-CN"
        detail = service.get_conversation(conversation.id)
        message = next(item for item in detail.messages if item.role == "assistant")
        assert message.result.evidence[0].evidence_kind == "local_snapshot"
        assert not message.result.risks
        snapshot = service.get_task_snapshot(task.id)
        assert snapshot["result"]["evidence"][0]["data_at"] == "2026-10-08T22:24:48+00:00"
        assert not snapshot["result"]["risks"]
        session.refresh(task)
        assert task.result_data == legacy
    engine.dispose()


def test_watchlist_partial_market_and_skipped_portfolio_reports_checked_zero_and_unchecked_scopes():
    import asyncio
    from pan_agent import ModelMessage, RunRequest
    from src.modules.assistant import tools as assistant_tools
    from src.modules.assistant.result_builder import build_deterministic_assistant_result
    from src.platform.persistence.models import Stock

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as session:
        # CN watchlist is empty; HK and US both have saved entries.
        session.add_all(
            [
                Stock(symbol="00700", name="腾讯控股", market="HK"),
                Stock(symbol="AAPL", name="Apple", market="US"),
            ]
        )
        session.commit()

        req = RunRequest(
            run_id="watchlist-partial-scope",
            messages=[
                ModelMessage(
                    role="user",
                    content="Give me separate counts for my watchlist and portfolio, with unqueried markets marked unchecked.",
                )
            ],
        )
        tool_result = asyncio.run(
            assistant_tools.build_panwatch_tool_registry(session).execute(
                "get_watchlist", req, {"market": "CN"}
            )
        )
        assert tool_result.ok is True
        assert tool_result.data["total"] == 0

        # Portfolio tool was skipped; only CN watchlist was queried.
        invocation = _invocation(
            "get_watchlist",
            call_id="wl-cn",
            data=tool_result.data,
            arguments={"market": "CN"},
            sources=[source.model_dump(mode="json") for source in tool_result.sources],
            observed_at=tool_result.observed_at,
            summary=tool_result.summary,
        )

        en_result = build_deterministic_assistant_result(
            task_id=41,
            answer="Both the watchlist and portfolio are empty.",
            list_counts_requested=True,
            language="en-US",
            invocations=[invocation],
        )
        assert en_result.summary == "CN watchlist: 0. HK/US and portfolio: unchecked."
        assert any("CN watchlist: 0" in fact.text for fact in en_result.facts)
        assert any(
            "HK/US and portfolio: unchecked" in item for item in en_result.missing_data
        )

        zh_result = build_deterministic_assistant_result(
            task_id=42,
            answer="自选和持仓均为空。",
            list_counts_requested=True,
            language="zh-CN",
            invocations=[invocation],
        )
        assert zh_result.summary == "CN 自选：0 只。 HK/US 自选和持仓：未检查。"
        assert any("CN 自选：0 只" in fact.text for fact in zh_result.facts)
        assert any(
            "HK/US" in item and "持仓" in item and "未检查" in item
            for item in zh_result.missing_data
        )
    engine.dispose()


def test_failed_or_incomplete_list_counts_do_not_imply_zero():
    from src.modules.assistant.result_builder import build_deterministic_assistant_result

    watchlist = _invocation("get_watchlist", call_id="w", data={"count": 0, "truncated": True})
    portfolio = _invocation("get_portfolio", call_id="p", data={"has_positions": False}, summary="Denied")
    portfolio.status = "failed"
    result = build_deterministic_assistant_result(
        task_id=46, language="en-US", answer="Both are empty.",
        invocations=[watchlist, portfolio], list_counts_requested=True,
    )
    assert result.summary == "Watchlist and portfolio: unchecked."
    assert result.summary in result.missing_data and "Denied" in result.missing_data
    assert not result.facts


def test_watchlist_result_uses_total_when_limited_and_aggregates_checked_markets():
    from src.modules.assistant.result_builder import build_deterministic_assistant_result

    truncated_all = build_deterministic_assistant_result(
        task_id=43,
        answer="Watchlist (CN/HK/US): 5.",
        language="en-US",
        invocations=[
            _invocation(
                "get_watchlist",
                call_id="wl-all",
                data={
                    "market": None,
                    "checked_markets": ["CN", "HK", "US"],
                    "unchecked_markets": [],
                    "count": 2,
                    "total": 5,
                    "truncated": True,
                    "items": [{"symbol": "00700", "market": "HK"}, {"symbol": "AAPL", "market": "US"}],
                },
                arguments={"limit": 2},
                sources=[{"name": "PanWatch 自选库", "as_of": datetime.now(UTC).isoformat()}],
            ),
            _invocation(
                "get_portfolio",
                call_id="pf-1",
                data={"has_positions": False, "positions": [], "valuation_time": "2026-10-08T10:00:00+00:00"},
                summary="用户暂无持仓。",
                sources=[{"name": "PanWatch 持仓", "as_of": datetime.now(UTC).isoformat()}],
            ),
        ],
    )
    assert any("5" in fact.text and "CN/HK/US" in fact.text for fact in truncated_all.facts)
    assert not any("unchecked" in item.lower() for item in truncated_all.missing_data)

    partial_two_markets = build_deterministic_assistant_result(
        task_id=44,
        answer="CN watchlist: 0. HK watchlist: 1. US watchlist: unchecked.",
        language="en-US",
        invocations=[
            _invocation(
                "get_watchlist",
                call_id="wl-cn",
                data={
                    "market": "CN",
                    "checked_markets": ["CN"],
                    "unchecked_markets": ["HK", "US"],
                    "count": 0,
                    "total": 0,
                    "truncated": False,
                    "items": [],
                },
                arguments={"market": "CN"},
            ),
            _invocation(
                "get_watchlist",
                call_id="wl-hk",
                data={
                    "market": "HK",
                    "checked_markets": ["HK"],
                    "unchecked_markets": ["CN", "US"],
                    "count": 1,
                    "total": 1,
                    "truncated": False,
                    "items": [{"symbol": "00700", "market": "HK"}],
                },
                arguments={"market": "HK"},
            ),
            _invocation(
                "get_portfolio",
                call_id="pf-2",
                data={"has_positions": False, "positions": [], "valuation_time": "2026-10-08T10:00:00+00:00"},
                summary="用户暂无持仓。",
            ),
        ],
    )
    assert any("CN watchlist: 0" in fact.text for fact in partial_two_markets.facts)
    assert any("HK watchlist: 1" in fact.text for fact in partial_two_markets.facts)
    assert any(
        "US" in item and "unchecked" in item.lower() and "HK" not in item and "portfolio" not in item.lower()
        for item in partial_two_markets.missing_data
    )
