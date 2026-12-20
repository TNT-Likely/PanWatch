from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from src.platform.marketdata.collectors.kline_collector import KlineCollector
from src.platform.marketdata.outcome_prices import completed_outcome_bar
from src.modules.research.context_store import (
    list_pending_prediction_outcomes,
    mark_agent_prediction_outcome,
)
from src.platform.marketdata.models import MarketCode
from src.platform.markets.scope import active_scope

logger = logging.getLogger(__name__)


def _parse_day(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except Exception:
            continue
    return None


def _to_market(value: str) -> MarketCode:
    return MarketCode(value.strip().upper())


def _pick_close_on_or_before(klines: list, target: date) -> float | None:
    if not klines:
        return None
    rows: list[tuple[date, float]] = []
    for k in klines:
        d = _parse_day(getattr(k, "date", None))
        c = getattr(k, "close", None)
        if d is None or c is None:
            continue
        try:
            rows.append((d, float(c)))
        except Exception:
            continue
    if not rows:
        return None
    rows.sort(key=lambda x: x[0])
    for d, c in reversed(rows):
        if d <= target:
            return c
    return None


def _latest_kline_day_on_or_before(klines: list, target: date) -> date | None:
    """找建议日可见的最后一个实际交易日，用作交易日计数起点。"""
    found = None
    for k in klines or []:
        day = _parse_day(getattr(k, "date", None))
        if day is not None and day <= target and (found is None or day > found):
            found = day
    return found


def _find_close_after_n_trading_days(
    klines: list,
    base_day: date,
    horizon: int,
) -> float | None:
    """从基准交易日严格往后数 N 条实际 K 线，返回对应收盘价。

    K 线序列本身就是交易日历：停牌、周末、节假日不会占用 horizon。
    """
    rows: list[tuple[date, float]] = []
    for k in klines or []:
        day = _parse_day(getattr(k, "date", None))
        close = getattr(k, "close", None)
        if day is None or close is None:
            continue
        try:
            rows.append((day, float(close)))
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda item: item[0])
    future_rows = [item for item in rows if item[0] > base_day]
    index = max(1, int(horizon)) - 1
    if index >= len(future_rows):
        return None
    return future_rows[index][1]


def evaluate_pending_prediction_outcomes(
    *,
    max_horizon_days: int = 10,
    limit: int = 300,
) -> dict:
    scope = active_scope()
    pending = list_pending_prediction_outcomes(
        max_horizon_days=max_horizon_days,
        limit=limit,
        scope=scope,
    )
    stats = {
        "total_pending": len(pending),
        "eligible": 0,
        "evaluated": 0,
        "skipped_not_due": 0,
        "skipped_invalid_date": 0,
        "skipped_no_price": 0,
    }
    if not pending:
        return stats

    today = date.today()
    kline_cache: dict[tuple[str, str], list] = {}

    for rec in pending:
        if active_scope().revision != scope.revision:
            break
        pred_day = _parse_day(rec.prediction_date)
        if pred_day is None:
            stats["skipped_invalid_date"] += 1
            continue

        horizon = max(1, int(rec.horizon_days or 1))
        market = _to_market(rec.stock_market)
        cache_key = (rec.stock_symbol, market.value)
        if cache_key not in kline_cache:
            lookback_days = max(120, (today - pred_day).days + 30)
            try:
                kline_cache[cache_key] = KlineCollector(market).get_klines(
                    rec.stock_symbol,
                    days=min(lookback_days, 600),
                )
            except Exception as e:
                logger.warning(
                    "评估建议获取K线失败: %s %s - %s",
                    rec.stock_symbol,
                    market.value,
                    e,
                )
                kline_cache[cache_key] = []

        klines = kline_cache[cache_key]
        horizon_unit = getattr(rec, "horizon_unit", None) or "calendar_days_legacy"
        if horizon_unit == "trading_days":
            base_day = _latest_kline_day_on_or_before(klines, pred_day)
            if base_day is None:
                stats["skipped_no_price"] += 1
                continue
            bar = completed_outcome_bar(klines, base_day, horizon, market)
            outcome_price = bar[1] if bar else None
        else:
            target_day = pred_day + timedelta(days=horizon)
            if target_day > today:
                stats["skipped_not_due"] += 1
                continue
            outcome_price = _pick_close_on_or_before(klines, target_day)
        if outcome_price is None:
            stats["skipped_not_due" if horizon_unit == "trading_days" else "skipped_no_price"] += 1
            continue

        stats["eligible"] += 1

        base_price = None
        if rec.trigger_price is not None and rec.trigger_price > 0:
            try:
                base_price = float(rec.trigger_price)
            except Exception:
                base_price = None
        if base_price is None:
            base_price = _pick_close_on_or_before(klines, pred_day)

        if base_price is None or base_price <= 0:
            ok = mark_agent_prediction_outcome(
                record_id=rec.id,
                outcome_price=outcome_price,
                outcome_return_pct=None,
                status="no_base_price",
                scope=scope,
            )
        else:
            outcome_ret = (outcome_price - base_price) / base_price * 100
            ok = mark_agent_prediction_outcome(
                record_id=rec.id,
                outcome_price=outcome_price,
                outcome_return_pct=outcome_ret,
                status="evaluated",
                scope=scope,
            )
        if ok:
            stats["evaluated"] += 1

    return stats
