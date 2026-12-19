"""共用 pytest fixtures。

默认情况下所有通知发送函数被替换为 no-op，避免单测误发通知。
传入 --notify 参数可恢复真实发送（用于集成测试）。
"""

from __future__ import annotations

import atexit
import os
import tempfile
from unittest.mock import AsyncMock

# Set before importing application modules; never initialize a developer database.
_TEST_DATA = tempfile.TemporaryDirectory(prefix="panwatch-pytest-")
os.environ["DATA_DIR"] = _TEST_DATA.name
atexit.register(_TEST_DATA.cleanup)

import pytest


def pytest_itemcollected(item):
    """用测试函数的中文 docstring 替换 pytest -v 输出中的节点名。"""
    doc = (item.function.__doc__ or "").strip().split("\n")[0]
    if doc:
        item._nodeid = f"{item.parent.nodeid}::{doc}"


def pytest_addoption(parser: pytest.Parser):
    parser.addoption(
        "--notify",
        action="store_true",
        default=False,
        help="启用真实通知发送（默认关闭）",
    )


@pytest.fixture
def portfolio_fx(monkeypatch):
    """Serve deterministic portfolio FX quotes at the provider boundary."""
    from decimal import Decimal
    from src.platform.marketdata.fx_service import FxQuote, fx_service

    rates = {"fx_shkdcny": Decimal("0.9"), "fx_susdcny": Decimal("7")}
    calls = []

    def fetch(ticker, now):
        calls.append(ticker)
        rate = rates.get(ticker)
        return FxQuote(rate, now, source="test") if rate is not None else None

    monkeypatch.setattr(fx_service, "_fetch", fetch)
    monkeypatch.setattr(fx_service, "_quotes", {})
    monkeypatch.setattr(fx_service, "_last_attempt", {})
    return rates, calls


@pytest.fixture(autouse=True)
def _suppress_notifications(request, monkeypatch):
    """自动屏蔽通知发送，除非传入 --notify。"""
    if request.config.getoption("--notify"):
        return

    # patch NotifierManager.notify / notify_with_result
    monkeypatch.setattr(
        "src.platform.notifications.notifier.NotifierManager.notify",
        AsyncMock(return_value=None),
        raising=False,
    )
    monkeypatch.setattr(
        "src.platform.notifications.notifier.NotifierManager.notify_with_result",
        AsyncMock(return_value={"success": True, "suppressed": True}),
        raising=False,
    )


@pytest.fixture(autouse=True)
def _mock_stock_link_platform(monkeypatch):
    """避免 stock_link 模块访问数据库读取平台设置。"""
    monkeypatch.setattr(
        "src.modules.administration.stock_link.get_platform",
        lambda: "xueqiu",
    )


@pytest.fixture(autouse=True)
def _clear_market_caches():
    """清空采集层内存缓存,避免用例间互相污染(K线/报价/资金流等现按 TTL 缓存)。"""
    from src.platform.marketdata.collectors import (
        capital_flow_collector,
        kline_collector,
    )
    from src.modules.market.api import market as market_api

    def _clear():
        kline_collector.clear_kline_cache()
        capital_flow_collector._FLOW_CACHE.clear()
        market_api.clear_indices_cache()

    _clear()
    yield
    _clear()


@pytest.fixture(autouse=True, scope="session")
def _ensure_db_schema():
    """确保真实 DB 引擎已建表。

    少数用例直接用 SessionLocal 传给 async 接口(只读查询),CI 全新环境的
    data/panwatch.db 无表会报 'no such table: stocks'。这里在会话开始时幂等建表
    (本地已有表则无副作用),与各用例自建的内存库互不影响。
    """
    import src.platform.persistence.models  # noqa: F401  注册所有 ORM 模型到 Base.metadata
    from src.platform.persistence.database import Base, engine

    Base.metadata.create_all(engine)
    yield


# ---------------------------------------------------------------------------
# 共用工厂 fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_account() -> dict:
    """模拟盘账户数据。"""
    return {
        "id": 1,
        "name": "测试账户",
        "initial_capital": 100_000.0,
        "current_capital": 100_000.0,
    }


@pytest.fixture
def mock_signal() -> dict:
    """模拟策略信号。"""
    return {
        "strategy": "trend_follow",
        "symbol": "002837",
        "market": "CN",
        "action": "BUY",
        "confidence": 0.85,
        "reason": "趋势向上突破",
    }
