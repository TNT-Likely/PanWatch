"""首页聚合 API（轻量版：不包含机会消息中心）。"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from src.platform.runtime.config import Settings
from src.modules.portfolio.valuation import value_portfolio
from src.platform.markets.scope import read_scope, require_enabled
from src.modules.strategy.strategy_engine import get_strategy_stats, list_strategy_signals
from src.platform.ai.ai_failover import get_configured_failover_client
from src.platform.persistence.database import get_db
from src.platform.persistence.models import (
    AnalysisHistory,
    EntryCandidate,
    LogEntry,
    MarketScanSnapshot,
    NewsTopicSnapshot,
    Stock,
)

router = APIRouter()


def _format_datetime(dt) -> str:
    if not dt:
        return ""
    tz_name = Settings().app_timezone or "UTC"
    try:
        tzinfo = ZoneInfo(tz_name)
    except Exception:
        tzinfo = timezone.utc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tzinfo).isoformat(timespec="seconds")


def _action_priority(item: dict) -> int:
    action = str(item.get("action") or "").lower()
    if action == "buy":
        return 3
    if action == "add":
        return 2
    if action in ("watch", "hold"):
        return 1
    return 0


def _group_signals(items: list[dict]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for row in items or []:
        key = f"{row.get('stock_market') or 'CN'}:{row.get('stock_symbol') or ''}"
        if ":" == key[-1]:
            continue
        prev = grouped.get(key)
        if not prev:
            row["strategy_count"] = 1
            grouped[key] = row
            continue
        prev["strategy_count"] = int(prev.get("strategy_count") or 1) + 1
        choose_next = False
        prev_active = str(prev.get("status") or "inactive") == "active"
        cur_active = str(row.get("status") or "inactive") == "active"
        if cur_active and not prev_active:
            choose_next = True
        elif _action_priority(row) > _action_priority(prev):
            choose_next = True
        elif float(row.get("rank_score") or 0) > float(prev.get("rank_score") or 0):
            choose_next = True
        if choose_next:
            row["strategy_count"] = int(prev.get("strategy_count") or 1)
            grouped[key] = row
    return list(grouped.values())


def _summarize_topics(raw_topics) -> list[dict]:
    out: list[dict] = []
    topics = raw_topics if isinstance(raw_topics, list) else []
    for item in topics:
        if isinstance(item, dict):
            name = str(item.get("topic") or item.get("name") or "").strip()
            if not name:
                continue
            out.append(
                {
                    "name": name,
                    "score": float(item.get("score") or 0.0),
                    "sentiment": str(item.get("sentiment") or "neutral"),
                }
            )
        elif isinstance(item, str):
            text = item.strip()
            if text:
                out.append({"name": text, "score": 0.0, "sentiment": "neutral"})
        if len(out) >= 8:
            break
    return out


def _load_latest_insights(db: Session) -> list[dict]:
    out = []
    agents = (
        ("premarket_outlook", "盘前分析"),
        ("daily_report", "收盘复盘"),
    )
    for agent_name, label in agents:
        row = (
            db.query(AnalysisHistory)
            .filter(AnalysisHistory.agent_name == agent_name)
            .order_by(
                AnalysisHistory.analysis_date.desc(),
                AnalysisHistory.updated_at.desc(),
                AnalysisHistory.id.desc(),
            )
            .first()
        )
        if not row:
            continue
        out.append(
            {
                "id": int(row.id),
                "agent_name": agent_name,
                "agent_label": label,
                "analysis_date": row.analysis_date or "",
                "title": row.title or "",
                "updated_at": _format_datetime(row.updated_at),
            }
        )
    return out


@router.get("/overview")
def get_dashboard_overview(
    market: str = Query("ALL", description="市场 ID 或 ALL"),
    action_limit: int = Query(6, ge=3, le=20),
    risk_limit: int = Query(6, ge=3, le=20),
    days: int = Query(45, ge=7, le=365),
    db: Session = Depends(get_db),
    valuation: Literal["legacy", "base"] = "legacy",
):
    scope = read_scope(db)
    mkt = (market or "ALL").strip().upper()
    if mkt == "ALL":
        market_ids = scope.enabled_ids
    else:
        market_ids = (require_enabled(scope, mkt),)
    currency = scope.base_currency if valuation == "base" else "CNY"

    def scoped_signals(**kwargs):
        return [row for code in market_ids
                for row in (list_strategy_signals(market=code, **kwargs).get("items") or [])
                if row.get("stock_market") == code]

    stats = get_strategy_stats(days=days)
    coverage = stats.get("coverage") if isinstance(stats.get("coverage"), dict) else {}
    snapshot_date = str(coverage.get("snapshot_date") or "")

    # Action list: unheld, active, executable first.
    unheld = scoped_signals(
        status="active",
        min_score=55,
        limit=max(30, int(action_limit) * 10),
        snapshot_date=snapshot_date,
        source_pool="all",
        holding="unheld",
        strategy_code="",
        risk_level="all",
        include_payload=False,
    )
    grouped_unheld = _group_signals(unheld)
    executable = [
        x
        for x in grouped_unheld
        if str(x.get("action") or "").lower() in ("buy", "add")
        and (x.get("entry_low") is not None or x.get("entry_high") is not None)
    ]
    executable.sort(key=lambda x: float(x.get("rank_score") or 0.0), reverse=True)
    if len(executable) < int(action_limit):
        remaining = sorted(
            [x for x in grouped_unheld if x not in executable],
            key=lambda x: (
                0 if str(x.get("status") or "") == "active" else 1,
                -float(x.get("rank_score") or 0.0),
            ),
        )
        executable.extend(remaining[: max(0, int(action_limit) - len(executable))])
    action_items = executable[: int(action_limit)]

    # Risk list: held symbols with risk flags.
    held = scoped_signals(
        status="all",
        min_score=0,
        limit=max(40, int(risk_limit) * 12),
        snapshot_date=snapshot_date,
        source_pool="all",
        holding="held",
        strategy_code="",
        risk_level="all",
        include_payload=False,
    )
    grouped_held = _group_signals(held)
    risk_items: list[dict] = []
    for row in grouped_held:
        flags: list[str] = []
        if bool(row.get("constrained")):
            flags.append("组合约束")
        if str(row.get("risk_level") or "").lower() == "high":
            flags.append("高风险")
        if str(row.get("status") or "").lower() != "active":
            flags.append("非活跃状态")
        if float(row.get("rank_score") or 0.0) < 68:
            flags.append("信号转弱")
        if not flags:
            continue
        risk_items.append({**row, "risk_flags": flags})
    risk_items.sort(
        key=lambda x: (
            -len(list(x.get("risk_flags") or [])),
            float(x.get("rank_score") or 0.0),
        )
    )
    risk_items = risk_items[: int(risk_limit)]

    summary, _, _ = value_portfolio(db, scope, target=currency, include_quotes=False, refresh_fx=False)
    positions = [row for account in summary["accounts"] for row in account["positions"]]
    by_market: dict[str, dict] = {}
    for position in positions:
        market_id = position["market"]
        bucket = by_market.setdefault(market_id, {"market": market_id, "positions": 0, "invested_cost": 0.0})
        bucket["positions"] += 1
        cost = position["cost_base"]
        if cost is None:
            bucket["invested_cost"] = None
        elif bucket["invested_cost"] is not None:
            bucket["invested_cost"] += cost
    watchlist_count = db.query(func.count(Stock.id)).filter(Stock.market.in_(scope.enabled_ids)).scalar() or 0
    totals = summary["total"]

    def metric(name):
        value = totals[name]["value"]
        if valuation == "legacy" and value is None:
            return totals[name]["known_value"]
        return value

    invested_cost = metric("cost")
    total_available = metric("cash")
    assets = round(total_available + invested_cost, 2) if None not in (total_available, invested_cost) else None

    # Market pulse from latest market scan snapshot (stable even without外网).
    pulse_query = db.query(MarketScanSnapshot).filter(MarketScanSnapshot.stock_market.in_(market_ids))
    if snapshot_date:
        pulse_query = pulse_query.filter(MarketScanSnapshot.snapshot_date == snapshot_date)
    else:
        latest_pulse = (
            db.query(MarketScanSnapshot.snapshot_date)
            .filter(MarketScanSnapshot.stock_market.in_(market_ids))
            .order_by(MarketScanSnapshot.snapshot_date.desc())
            .first()
        )
        if latest_pulse:
            pulse_query = pulse_query.filter(MarketScanSnapshot.snapshot_date == latest_pulse[0])
    pulse_rows = (
        pulse_query.order_by(MarketScanSnapshot.score_seed.desc(), MarketScanSnapshot.updated_at.desc())
        .limit(18)
        .all()
    )
    hot_stocks = []
    for row in pulse_rows:
        quote = row.quote if isinstance(row.quote, dict) else {}
        hot_stocks.append(
            {
                "symbol": row.stock_symbol,
                "market": row.stock_market,
                "name": row.stock_name or row.stock_symbol,
                "score_seed": round(float(row.score_seed or 0.0), 2),
                "change_pct": quote.get("change_pct"),
                "turnover": quote.get("turnover"),
                "source": row.source or "market_scan",
            }
        )

    latest_topic = (
        db.query(NewsTopicSnapshot)
        .order_by(NewsTopicSnapshot.snapshot_date.desc(), NewsTopicSnapshot.id.desc())
        .first()
    )
    hot_topics = _summarize_topics(latest_topic.topics if latest_topic else [])

    # 3-day strategy win rate.
    rows_3d = [
        x for x in (stats.get("by_strategy") or []) if int(x.get("horizon_days") or 0) == 3
    ]
    sample_3d = sum(int(x.get("sample_size") or 0) for x in rows_3d)
    wins_3d = sum(int(x.get("wins") or 0) for x in rows_3d)
    win_rate_3d = round((wins_3d / sample_3d) * 100.0, 2) if sample_3d > 0 else None

    latest_history_updated_at = (
        db.query(func.max(AnalysisHistory.updated_at)).scalar()
    )
    latest_entry_snapshot = (
        db.query(EntryCandidate.snapshot_date)
        .order_by(EntryCandidate.snapshot_date.desc())
        .first()
    )
    latest_market_scan_snapshot = (
        db.query(MarketScanSnapshot.snapshot_date)
        .order_by(MarketScanSnapshot.snapshot_date.desc())
        .first()
    )
    error_24h = int(
        db.query(func.count(LogEntry.id))
        .filter(
            LogEntry.timestamp >= (datetime.now(timezone.utc) - timedelta(hours=24)),
            LogEntry.level.in_(("ERROR", "CRITICAL")),
        )
        .scalar()
        or 0
    )

    top_strategy_rows = sorted(
        list(stats.get("by_strategy") or []),
        key=lambda x: (
            int(x.get("sample_size") or 0),
            float(x.get("win_rate") or 0.0),
            float(x.get("avg_return_pct") or 0.0),
        ),
        reverse=True,
    )[:8]

    return {
        "generated_at": _format_datetime(datetime.now(timezone.utc)),
        "market": mkt,
        "snapshot_date": snapshot_date,
        "revision": scope.revision,
        "catalog_version": scope.catalog_version,
        "data_freshness": {
            "strategy_snapshot_date": snapshot_date,
            "entry_snapshot_date": latest_entry_snapshot[0] if latest_entry_snapshot else "",
            "market_scan_snapshot_date": latest_market_scan_snapshot[0]
            if latest_market_scan_snapshot
            else "",
            "latest_history_updated_at": _format_datetime(latest_history_updated_at),
        },
        "kpis": {
            "watchlist_count": watchlist_count,
            "positions_count": len(positions),
            "available_funds": total_available,
            "invested_cost": invested_cost,
            "total_assets_estimate": assets,
            "currency": currency,
            "executable_opportunities": len(action_items),
            "risk_positions": len(risk_items),
            "win_rate_3d": win_rate_3d,
            "win_sample_3d": sample_3d,
            "errors_24h": error_24h,
        },
        "portfolio": {
            "positions_count": len(positions),
            "watchlist_count": watchlist_count,
            "available_funds": total_available,
            "invested_cost": invested_cost,
            "currency": currency,
            "by_market": sorted(list(by_market.values()), key=lambda x: x["market"]),
        },
        "action_center": {
            "opportunities": action_items,
            "risk_items": risk_items,
        },
        "market_pulse": {
            "hot_stocks": hot_stocks,
            "hot_topics": hot_topics,
        },
        "strategy": {
            "coverage": stats.get("coverage") or {},
            "factor_stats": stats.get("factor_stats") or {},
            "by_market": stats.get("by_market") or [],
            "top_by_strategy": top_strategy_rows,
        },
        "insights": _load_latest_insights(db),
    }


logger = logging.getLogger(__name__)


# ── 今日必读 AI 策展(Phase C)────────────────────────────────────────────
class CurateCandidate(BaseModel):
    type: str
    symbol: str = ""
    name: str = ""
    market: str = "CN"
    signal: str = ""
    change_pct: float | None = None


class CurateRequest(BaseModel):
    candidates: list[CurateCandidate]
    model_id: int | None = None


@router.post("/curate")
async def curate_today(req: CurateRequest, db: Session = Depends(get_db)):
    """把首页候选事件交 AI 排序+精炼,返回 [{index, importance, why}];AI 失败按原序兜底。"""
    cands = req.candidates[:20]
    if not cands:
        return {"items": []}
    scope = read_scope(db)
    for candidate in cands:
        require_enabled(scope, candidate.market)

    listing = "\n".join(
        f"{i}. [{c.type}] {c.name or c.symbol}"
        + (f" {c.change_pct:+.2f}%" if c.change_pct is not None else "")
        + (f" {c.signal}" if c.signal else "")
        for i, c in enumerate(cands)
    )
    from src.platform.language import resolve_report_language

    english = resolve_report_language(db) == "en-US"
    system_prompt = (
        "You are a market-monitoring assistant. Rank the user's candidate events by importance, prioritizing triggered alerts, large moves in holdings, and portfolio risk. "
        "Write the explanation in English even when an input description is Chinese. Output one item per line using: index|importance (integer 0-100)|one-sentence reason. Do not explain the format or invent facts."
        if english
        else "你是盯盘助手。从用户今日候选事件里挑出最值得关注的,按重要度排序,重点关照:已触发的提醒、持仓的大幅异动、组合风险。只输出每条一行,格式: 序号|重要度(0-100整数)|一句话说明为什么值得看。不解释、不臆造。"
    )
    user_content = (
        f"Today's candidates (from this user's holdings, watchlist, alerts, and opportunities):\n{listing}"
        if english else f"今日候选(均来自该用户的持仓/自选/提醒/机会):\n{listing}"
    )

    items: list[dict] = []
    try:
        content = await get_configured_failover_client(db, req.model_id).chat(
            system_prompt, user_content, temperature=0.3
        )
        for line in (content or "").splitlines():
            parts = line.split("|")
            idx_raw = parts[0].strip().rstrip(".、) ")
            if len(parts) >= 3 and idx_raw.isdigit():
                i = int(idx_raw)
                if 0 <= i < len(cands):
                    try:
                        imp = int(re.sub(r"[^0-9]", "", parts[1]) or 0)
                    except Exception:
                        imp = 0
                    items.append({"index": i, "importance": imp, "why": parts[2].strip()})
    except Exception as e:
        logger.debug(f"curate AI 失败,按原序兜底: {e}")

    if not items:  # 兜底:原序 + 递减重要度
        items = [
            {"index": i, "importance": max(0, 100 - i * 5), "why": c.signal or ""}
            for i, c in enumerate(cands)
        ]
    items.sort(key=lambda x: x["importance"], reverse=True)
    return {"items": items}


@router.get("/brief")
def get_brief(type: str = Query("eod", description="premarket | eod"), db: Session = Depends(get_db)):
    """盘前/盘后 AI 简报(复用 premarket_outlook / daily_report agent 的最新报告)。"""
    agent = "premarket_outlook" if type == "premarket" else "daily_report"
    label = "盘前分析" if type == "premarket" else "收盘复盘"
    row = (
        db.query(AnalysisHistory)
        .filter(AnalysisHistory.agent_name == agent)
        .order_by(
            AnalysisHistory.analysis_date.desc(),
            AnalysisHistory.updated_at.desc(),
            AnalysisHistory.id.desc(),
        )
        .first()
    )
    if not row:
        return {"empty": True, "type": type, "agent_label": label}
    return {
        "type": type,
        "agent_label": label,
        "title": row.title or "",
        "content": row.content or "",
        "date": row.analysis_date or "",
        "updated_at": _format_datetime(row.updated_at),
    }
