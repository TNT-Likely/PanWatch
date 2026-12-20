import asyncio

import pytest

from src.modules.assistant import tool_adapters
from src.platform.marketdata.collectors.kline_collector import KlineCollector
from src.platform.marketdata.models import MarketCode

# KlineCollector.get_kline_summary 当前返回的扁平摘要（节选）
FLAT_SUMMARY = {
    "asof": "2026-12-18",
    "last_close": 141.22,
    "trend": "空头排列",
    "macd_status": "金叉(2日)",
    "rsi6": 74.25,
    "rsi_status": "偏强",
    "kdj_status": "金叉/超买",
    "boll_status": "开口放大",
    "ma5": 129.02,
    "ma10": 129.18,
    "ma20": 139.39,
    "ma60": 183.79,
    "support": 118.25,
    "resistance": 171.5,
    "atr": 7.8,
    "atr_pct": 5.53,
    "change_5d": 10.73,
    "change_20d": -3.26,
    "volume_ratio": 1.19,
    "kline_pattern": None,
}


def _patch_summary(monkeypatch, result, calls):
    def fake(self, symbol):
        calls.append((self.market, symbol))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(KlineCollector, "get_kline_summary", fake)


@pytest.mark.parametrize(
    ("symbol", "market", "expected"),
    [
        ("NVDA", "US", MarketCode.US),
        ("600519", "CN", MarketCode.CN),
        ("00700", "HK", MarketCode.HK),
    ],
)
def test_technical_context_reads_flat_kline_summary(monkeypatch, symbol, market, expected):
    calls = []
    _patch_summary(monkeypatch, FLAT_SUMMARY, calls)

    text = asyncio.run(tool_adapters.fetch_technical_context(symbol, market))

    assert calls == [(expected, symbol)]
    assert "截至 2026-12-18" in text
    assert "趋势 空头排列" in text
    assert "MACD 金叉(2日)" in text
    assert "RSI6 74.25（偏强）" in text
    assert "MA60 183.79" in text
    assert "支撑位 118.25，压力位 171.50" in text
    assert "K线形态 --" in text


def test_technical_context_empty_when_no_klines(monkeypatch):
    _patch_summary(monkeypatch, {"error": "无K线数据"}, [])
    assert asyncio.run(tool_adapters.fetch_technical_context("ZZZZQ", "US")) == ""


def test_technical_context_failure_is_logged_not_raised(monkeypatch, caplog):
    _patch_summary(monkeypatch, RuntimeError("source down"), [])
    with caplog.at_level("WARNING", logger=tool_adapters.logger.name):
        assert asyncio.run(tool_adapters.fetch_technical_context("NVDA", "US")) == ""
    assert "source down" in caplog.text
