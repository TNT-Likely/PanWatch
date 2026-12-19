"""交易日历与非交易日通知守卫单元测试。"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.platform.scheduling import trading_calendar as tc
from src.platform.marketdata.models import MARKETS, MarketCode

@pytest.fixture(autouse=True)
def _reset_calendar():
    tc.reset_cache()
    yield
    tc.reset_cache()


@pytest.fixture
def loaded_calendar():
    assert tc.refresh_blocking() is True


# ---------------------------------------------------------------------------
# is_trading_day
# ---------------------------------------------------------------------------


def test_周末不是交易日_无需日历():
    """周末即使没有日历也判为非交易日(零依赖、永远准确)。"""
    assert tc.is_trading_day(MarketCode.CN, date(2026, 8, 8)) is False  # 周六
    assert tc.is_trading_day(MarketCode.CN, date(2026, 8, 9)) is False  # 周日
    assert tc.is_trading_day(MarketCode.HK, date(2026, 8, 8)) is False
    assert tc.is_trading_day(MarketCode.US, date(2026, 8, 9)) is False


def test_工作日是交易日(loaded_calendar):
    """日历已加载时,普通工作日判为交易日。"""
    assert tc.is_trading_day(MarketCode.CN, date(2026, 8, 10)) is True  # 周一


def test_法定节假日不是交易日(loaded_calendar):
    """国庆(10/1 周四)靠日历识别为休市 —— 周末判断抓不到这一类。"""
    assert tc.is_trading_day(MarketCode.CN, date(2026, 10, 1)) is False
    assert tc.is_trading_day(MarketCode.CN, date(2026, 10, 2)) is False
    assert tc.is_trading_day(MarketCode.CN, date(2026, 10, 8)) is True  # 节后首个交易日


def test_日历缺失时使用内置年度日历():
    """在线日历尚未加载时仍能正确识别已公布的休市日。"""
    assert tc._RECENT_OPEN_DAYS == {}
    assert tc.is_trading_day(MarketCode.CN, date(2026, 10, 1)) is False  # 离线兜底识别国庆
    assert tc.is_trading_day(MarketCode.CN, date(2026, 8, 8)) is False  # 但周末照样拦住


def test_未公布年度不能授权自动执行(loaded_calendar):
    """未覆盖的工作日明确为未知,不会猜测开市。"""
    uncovered = date(2030, 3, 1)  # Friday, beyond the bundled calendars.
    assert tc.is_trading_day(MarketCode.CN, uncovered) is False
    assert tc.calendar_known("CN", uncovered) is False


@pytest.mark.parametrize("market", ["CN", "HK", "US"])
def test_new_year_recognizes_closed_day_and_first_session(market):
    assert tc.calendar_known(market, date(2027, 1, 1))
    assert not tc.is_trading_day(market, date(2027, 1, 1))
    first_session = datetime(2027, 1, 4, 10, tzinfo=ZoneInfo(MARKETS[market].timezone))
    assert tc.market_eligible(market, first_session, phase="trading")


@pytest.mark.parametrize("market", ["CN", "HK", "US"])
def test_bundled_calendars_reach_the_next_quarter(market):
    """内置日历须提前一个季度覆盖到位,避免再次出现整年缺失。"""
    horizon = date.today() + timedelta(days=90)
    while horizon.weekday() >= 5:  # Weekends are known closed without a calendar.
        horizon += timedelta(days=1)
    assert tc.calendar_known(market, horizon), f"{market} 日历未覆盖 {horizon},请补充该年度文件"


def test_2027_holidays_and_special_closes_are_market_specific():
    assert not tc.is_trading_day("CN", date(2027, 2, 5))
    assert not tc.is_trading_day("CN", date(2027, 5, 8))  # Holiday makeup workday.
    assert tc.trading_sessions("HK", date(2027, 2, 5))[-1].end.hour == 12
    assert tc.trading_sessions("US", date(2027, 11, 26))[-1].end.hour == 13
    assert not tc.is_trading_day("US", date(2027, 12, 24))
    assert tc.trading_sessions("US", date(2027, 12, 31))[-1].end.hour == 16


def test_各市场使用独立休市日历(loaded_calendar):
    """A 股日历不套用到港美股,按各交易所休市安排判断。"""
    # 10/1 港股休市、美股开市;10/2 港股正常开市。
    assert tc.is_trading_day(MarketCode.US, date(2026, 10, 1)) is True
    assert tc.is_trading_day(MarketCode.HK, date(2026, 10, 1)) is False
    assert tc.is_trading_day(MarketCode.HK, date(2026, 10, 2)) is True


def test_接受字符串市场码与datetime(loaded_calendar):
    """market 接受字符串,日期接受 datetime(按市场时区归到当地日)。"""
    assert tc.is_trading_day("CN", date(2026, 10, 1)) is False
    dt = datetime(2026, 10, 1, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert tc.is_trading_day("CN", dt) is False


def test_any_market_trading_day(loaded_calendar):
    """周末三市场全休 → False;工作日至少一个开市 → True。"""
    assert tc.any_market_trading_day(date(2026, 8, 8)) is False  # 周六
    assert tc.any_market_trading_day(date(2026, 8, 10)) is True  # 周一
    # A股国庆休市但美股开市 → 仍为 True
    assert tc.any_market_trading_day(date(2026, 10, 1)) is True


def test_近期预热不请求网络且范围有限(monkeypatch):
    from unittest.mock import Mock
    import requests
    network = Mock(side_effect=AssertionError("calendar warmup must not fetch history"))
    monkeypatch.setattr(requests, "get", network)
    assert asyncio.run(tc.refresh()) is True
    assert all(len(days) <= 121 for days in tc._RECENT_OPEN_DAYS.values())
    network.assert_not_called()


# ---------------------------------------------------------------------------
# is_trading_time 复用交易日历(一处修复,全线受益)
# ---------------------------------------------------------------------------


def test_交易时段判断在法定节假日返回False(loaded_calendar):
    """节假日的 10:00 处在时段区间内,但不是交易日 → 非交易时间。"""
    md = MARKETS[MarketCode.CN]
    holiday_10am = datetime(2026, 10, 1, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert md.is_trading_time(holiday_10am) is False


def test_交易时段判断在正常交易日返回True(loaded_calendar):
    """交易日 10:00 在时段内 → 交易中。"""
    md = MARKETS[MarketCode.CN]
    trading_10am = datetime(2026, 8, 10, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert md.is_trading_time(trading_10am) is True


def test_交易日的非时段时间返回False(loaded_calendar):
    """交易日的 08:00 不在时段内 → 非交易时间。"""
    md = MARKETS[MarketCode.CN]
    before_open = datetime(2026, 8, 10, 8, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert md.is_trading_time(before_open) is False


# ---------------------------------------------------------------------------
# 模拟盘定时通知的非交易日守卫(用户报告的 bug)
# ---------------------------------------------------------------------------


def _patch_notifiers(monkeypatch) -> dict[str, int]:
    """把两个通知函数替换成计数器,用于断言是否被调用。"""
    calls = {"premarket": 0, "summary": 0}

    async def _fake_premarket(**kwargs):
        calls["premarket"] += 1

    async def _fake_summary(**kwargs):
        calls["summary"] += 1

    monkeypatch.setattr(
        "src.modules.paper_trading.paper_trading_notifier.send_premarket_plan", _fake_premarket
    )
    monkeypatch.setattr(
        "src.modules.paper_trading.paper_trading_notifier.send_daily_summary", _fake_summary
    )
    return calls


def test_周末不发盘前计划和日终摘要(monkeypatch):
    """周末两条模拟盘定时通知都必须跳过 —— 这是用户报告的 bug。"""
    from src.modules.paper_trading.paper_trading_scheduler import PaperTradingScheduler

    calls = _patch_notifiers(monkeypatch)
    saturday = datetime(2026, 8, 8, 22, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(tc, "_now_in_market_tz", lambda code: saturday.astimezone(tc._market_tz(code)))

    sched = PaperTradingScheduler(timezone="Asia/Shanghai")
    asyncio.run(sched._premarket_job())
    asyncio.run(sched._summary_job())

    assert calls == {"premarket": 0, "summary": 0}


def test_法定节假日不发盘前计划和日终摘要(monkeypatch, loaded_calendar):
    """A股国庆期间(美股也休市的那几天)同样跳过。"""
    from src.modules.paper_trading.paper_trading_scheduler import PaperTradingScheduler

    calls = _patch_notifiers(monkeypatch)
    # 10/3 是周六:三市场全休 → 必须跳过
    holiday = datetime(2026, 10, 3, 22, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(tc, "_now_in_market_tz", lambda code: holiday.astimezone(tc._market_tz(code)))

    sched = PaperTradingScheduler(timezone="Asia/Shanghai")
    asyncio.run(sched._premarket_job())
    asyncio.run(sched._summary_job())

    assert calls == {"premarket": 0, "summary": 0}


def test_交易日照常发盘前计划和日终摘要(monkeypatch, loaded_calendar):
    """交易日不受守卫影响,通知照常发送。"""
    from src.modules.paper_trading.paper_trading_scheduler import PaperTradingScheduler

    calls = _patch_notifiers(monkeypatch)
    monday = datetime(2026, 8, 10, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(tc, "_now_in_market_tz", lambda code: monday.astimezone(tc._market_tz(code)))

    sched = PaperTradingScheduler(timezone="Asia/Shanghai")
    asyncio.run(sched._premarket_job())
    asyncio.run(sched._summary_job())

    assert calls == {"premarket": 1, "summary": 1}


# ---------------------------------------------------------------------------
# 机会刷新的非交易日守卫(周末重算全市场只是白烧资源)
# ---------------------------------------------------------------------------


def test_周末跳过机会刷新(monkeypatch):
    """周末不重算机会池 —— 行情没变,扫全市场纯属浪费。"""
    from src.modules.research.context_scheduler import ContextMaintenanceScheduler

    calls = {"n": 0}

    def _fake_refresh(**kwargs):
        calls["n"] += 1
        return {"count": 0}

    monkeypatch.setattr(
        "src.modules.research.context_scheduler.refresh_strategy_signals", _fake_refresh
    )
    saturday = datetime(2026, 8, 8, 22, 15, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(tc, "_now_in_market_tz", lambda code: saturday.astimezone(tc._market_tz(code)))

    sched = ContextMaintenanceScheduler(timezone="Asia/Shanghai")
    asyncio.run(sched._refresh_opportunities_job())

    assert calls["n"] == 0


def test_交易日照常刷新机会(monkeypatch, loaded_calendar):
    """交易日机会刷新不受守卫影响。"""
    from src.modules.research.context_scheduler import ContextMaintenanceScheduler

    calls = {"n": 0}

    def _fake_refresh(**kwargs):
        calls["n"] += 1
        return {"count": 3, "snapshot_date": "2026-08-10"}

    monkeypatch.setattr(
        "src.modules.research.context_scheduler.refresh_strategy_signals", _fake_refresh
    )
    monday = datetime(2026, 8, 10, 9, 15, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(tc, "_now_in_market_tz", lambda code: monday.astimezone(tc._market_tz(code)))

    sched = ContextMaintenanceScheduler(timezone="Asia/Shanghai")
    asyncio.run(sched._refresh_opportunities_job())

    assert calls["n"] == 1


def test_手动刷新机会不受非交易日守卫影响(monkeypatch):
    """手动触发是用户显式意图,周末也必须能跑。"""
    from src.modules.research.context_scheduler import ContextMaintenanceScheduler

    calls = {"n": 0}

    def _fake_refresh(**kwargs):
        calls["n"] += 1
        return {"count": 1}

    monkeypatch.setattr(
        "src.modules.research.context_scheduler.refresh_strategy_signals", _fake_refresh
    )
    saturday = datetime(2026, 8, 8, 22, 15, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(tc, "_now_in_market_tz", lambda code: saturday.astimezone(tc._market_tz(code)))

    sched = ContextMaintenanceScheduler(timezone="Asia/Shanghai")
    asyncio.run(sched.refresh_opportunities_once())

    assert calls["n"] == 1


def test_上下文后验评估仅在夜间运行且不启动补跑(monkeypatch):
    """长时间后验评估不应在 Web 服务启动后立即抢占 SQLite。"""
    from src.modules.research.context_scheduler import ContextMaintenanceScheduler

    sched = ContextMaintenanceScheduler(timezone="Asia/Shanghai")
    monkeypatch.setattr(sched.scheduler, "start", lambda: None)
    monkeypatch.setattr(
        "src.platform.scheduling.scheduler_registry.register", lambda *_args: None
    )

    sched.start()

    jobs = {job.id: job for job in sched.scheduler.get_jobs()}
    assert "context_maintenance_bootstrap_evaluate" not in jobs

    evaluate_job = jobs["context_maintenance_evaluate"]
    fields = {field.name: str(field) for field in evaluate_job.trigger.fields}
    assert fields["hour"] == "4"
    assert fields["minute"] == "30"
