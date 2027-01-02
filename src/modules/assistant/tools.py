"""PanWatch business adapters for the framework-free PanAgent runtime."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from typing import Any

from pan_agent import (
    RunRequest,
    ToolExposure,
    ToolRegistry,
    ToolResult,
    ToolRisk,
    ToolSpec,
)
from sqlalchemy.orm import Session

from src.modules.market.price_alert_service import (
    compact_alert_rule,
    create_alert_rule,
    delete_alert_rule,
    get_alert_rule,
    list_alert_rules,
    update_alert_rule,
    validate_condition_group,
    validate_channel_ids,
    nonnegative_integer,
    parse_expire_at,
)
from src.modules.portfolio import build_portfolio_service
from src.modules.strategy.strategy_engine import list_strategy_signals
from src.platform.markets.scope import active_scope
from src.platform.marketdata.collectors.discovery_collector import (
    EastMoneyDiscoveryCollector,
)
from src.platform.marketdata.collectors.kline_collector import KlineCollector
from src.platform.marketdata.marketdata_client import (
    get_market_data,
    md_news,
    md_quote_rows,
)
from src.platform.marketdata.models import MARKETS, MarketCode
from src.platform.marketdata.quote_display import assistant_quote_fields
from src.platform.marketdata.stock_list import search_stocks
from src.platform.persistence.models import Stock, NotifyChannel
from src.platform.persistence.worker import run_db_operation
from src.platform.runtime.config import Settings
from src.platform.language import resolve_report_language

from .tool_metadata import localized_input_schema, localized_tool_presentation
from .context_tools import register_context_tools
from .watch_request import inspect_watch_request, original_user_text, alert_capability_error, condition_summary


def _symbol_and_market(arguments: dict[str, Any]) -> tuple[str, MarketCode] | None:
    """Validate the small symbol contract shared by all market tools."""
    symbol = str(arguments.get("symbol") or "").strip().upper()
    try:
        market = MarketCode(str(arguments.get("market") or "CN").strip().upper())
    except ValueError:
        return None
    return (symbol, market) if symbol else None


def _failure_for_symbol(arguments: dict[str, Any]) -> ToolResult:
    if not str(arguments.get("symbol") or "").strip():
        return ToolResult.failure(
            summary="请提供要查询的股票代码。", error_code="symbol_required"
        )
    return ToolResult.failure(summary="不支持的市场代码。", error_code="market_invalid")


def _optional_market(arguments: dict[str, Any]) -> MarketCode | None:
    """Parse an optional market filter without forcing queries to one market."""
    raw = str(arguments.get("market") or "").strip().upper()
    if not raw:
        return None
    try:
        return MarketCode(raw)
    except ValueError:
        return None


def _alert_condition_summary(item: dict[str, Any]) -> str:
    if item.get("condition_group"):
        return condition_summary(item["condition_group"])
    direction = "≥" if item.get("direction") == "above" else "≤"
    target = item.get("target_price")
    if target is None:
        return "条件未知"
    return f"价格 {direction} {target:g}"


def _published_at(value: object) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value or "")


def _data_as_of(data: object, *keys: str) -> str | None:
    if not isinstance(data, dict):
        return None
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return _published_at(value)[:200]
    return None


def _json_safe(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value):
        return {key: _json_safe(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _market_argument(arguments: dict[str, Any], default: str = "CN") -> MarketCode | None:
    raw = str(arguments.get("market") or default).strip().upper()
    try:
        return MarketCode(raw)
    except ValueError:
        return None


def _discovery_collector() -> EastMoneyDiscoveryCollector:
    return EastMoneyDiscoveryCollector(proxy=Settings().http_proxy.strip() or None)


def _hot_stock_payload(item: object) -> dict[str, object]:
    return {
        "symbol": str(getattr(item, "symbol", "") or ""),
        "market": str(getattr(item, "market", "") or ""),
        "name": str(getattr(item, "name", "") or ""),
        "price": getattr(item, "price", None),
        "change_pct": getattr(item, "change_pct", None),
        "turnover": getattr(item, "turnover", None),
        "volume": getattr(item, "volume", None),
    }


def _hot_board_payload(item: object) -> dict[str, object]:
    return {
        "code": str(getattr(item, "code", "") or ""),
        "name": str(getattr(item, "name", "") or ""),
        "change_pct": getattr(item, "change_pct", None),
        "change_amount": getattr(item, "change_amount", None),
        "turnover": getattr(item, "turnover", None),
    }


def _format_candidate_price(value: object) -> str:
    if value is None:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.4f}".rstrip("0").rstrip(".")


def _compact_research_candidate(item: dict[str, Any]) -> dict[str, Any]:
    entry_low = item.get("entry_low")
    entry_high = item.get("entry_high")
    if entry_low is not None or entry_high is not None:
        entry_range = f"{_format_candidate_price(entry_low) or '--'} ~ {_format_candidate_price(entry_high) or '--'}"
    else:
        entry_range = ""
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    source_meta = payload.get("source_meta") if isinstance(payload.get("source_meta"), dict) else {}
    quote = source_meta.get("quote") if isinstance(source_meta.get("quote"), dict) else {}
    return {
        "symbol": str(item.get("stock_symbol") or ""),
        "market": str(item.get("stock_market") or "CN"),
        "name": str(item.get("stock_name") or item.get("stock_symbol") or ""),
        "score": item.get("rank_score", item.get("score")),
        "action": item.get("action_label") or item.get("action") or "观望",
        "risk": item.get("risk_level_label") or item.get("risk_level") or "未知",
        "source": item.get("source_pool_label") or item.get("source_pool") or "未知",
        "signal": item.get("signal") or "",
        "reason": item.get("reason") or "",
        "entry_range": entry_range,
        "target_price": item.get("target_price"),
        "stop_loss": item.get("stop_loss"),
        "invalidation": item.get("invalidation") or "",
        "current_price": quote.get("current_price"),
        "change_pct": quote.get("change_pct"),
    }


def build_panwatch_tool_registry(session: Session) -> ToolRegistry:
    """Register the host-owned market and portfolio tools for an assistant run."""
    registry = ToolRegistry()
    db_bind = session.get_bind()
    language = resolve_report_language(session)

    def current_scope():
        with Session(bind=db_bind) as db:
            return active_scope(db)

    def market_is_closed(market):
        return not current_scope().contains(market)

    def market_closed():
        return ToolResult.failure(summary="该市场已关闭。", error_code="market_disabled")

    def tool_spec(
        *,
        name: str,
        title: str,
        description: str,
        **kwargs: Any,
    ) -> ToolSpec:
        localized_title, localized_description = localized_tool_presentation(
            name, title, description, language
        )
        input_schema = kwargs.pop("input_schema", None)
        if input_schema is not None:
            kwargs["input_schema"] = localized_input_schema(input_schema, language)
        return ToolSpec(
            name=name,
            title=localized_title,
            description=localized_description,
            **kwargs,
        )

    async def get_portfolio(_request: RunRequest, _arguments: dict) -> ToolResult:
        def load(db):
            snapshot = build_portfolio_service(db).build_assistant_snapshot()
            positions = [{
                "position_id": row.id, "account_id": row.account_id,
                "symbol": stock.symbol, "market": stock.market,
                "quantity": row.quantity, "cost_price": row.cost_price,
                "updated_at": row.updated_at.replace(tzinfo=UTC).isoformat() if row.updated_at else None,
            } for row, stock in snapshot.real_positions]
            return snapshot.summary, positions, snapshot.paper_count
        summary, positions, paper_count = await run_db_operation(db_bind, load)
        observed_at = datetime.now(UTC)
        return ToolResult.success(
            summary=summary or "用户暂无持仓。",
            data={"has_positions": bool(positions or paper_count), "positions": positions,
                  "real_count": len(positions), "paper_count": paper_count,
                  "positions_scope": "real_accounts", "summary_scope": "real_and_paper", "valuation_time": "unknown"},
            sources=[{"name": "PanWatch 持仓", "as_of": observed_at.isoformat()}],
            observed_at=observed_at,
        )

    async def find_research_candidates(_request: RunRequest, arguments: dict) -> ToolResult:
        market = str(arguments.get("market") or "").strip().upper()
        holding = str(arguments.get("holding") or "unheld").strip().lower()
        risk_level = str(arguments.get("risk_level") or "").strip().lower()
        try:
            min_score = float(arguments.get("min_score", 70))
            limit = int(arguments.get("limit", 5))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="机会筛选参数无效。",
                error_code="candidate_filter_invalid",
            )
        if (
            (market and market not in {"CN", "HK", "US"})
            or holding not in {"all", "held", "unheld"}
            or (risk_level and risk_level not in {"all", "low", "medium", "high"})
            or not 0 <= min_score <= 100
            or not 1 <= limit <= 10
        ):
            return ToolResult.failure(
                summary="机会筛选参数无效。",
                error_code="candidate_filter_invalid",
            )

        try:
            result = await asyncio.to_thread(
                list_strategy_signals,
                market=market,
                status="active",
                min_score=min_score,
                limit=limit,
                source_pool="all",
                holding=holding,
                risk_level=risk_level,
                include_payload=True,
            )
        except Exception:  # noqa: BLE001 - provider/database failures become controlled tool results
            return ToolResult.failure(
                summary="机会数据暂时不可用。",
                error_code="candidate_data_unavailable",
            )

        items = [_compact_research_candidate(item) for item in result.get("items", [])]
        names = "、".join(item["name"] for item in items[:3])
        summary = (
            f"找到 {len(items)} 个研究候选：{names}。"
            if items
            else "暂无符合条件的研究候选。"
        )
        return ToolResult.success(
            summary=summary,
            data={
                "snapshot_date": result.get("snapshot_date") or "",
                "count": len(items),
                "items": items,
            },
            sources=[{"name": "PanWatch 机会信号"}],
            observed_at=datetime.now(UTC),
        )

    async def get_stock_quote(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        if market_is_closed(market):
            return market_closed()
        try:
            rows = await asyncio.to_thread(md_quote_rows, [symbol], market.value)
        except Exception:  # noqa: BLE001 - provider failures become controlled tool results
            return ToolResult.failure(
                summary="行情数据暂时不可用。", error_code="quote_unavailable"
            )
        quote = next(
            (row for row in rows if str(row.get("symbol") or "") == symbol), None
        )
        if quote is None:
            return ToolResult.failure(
                summary=f"未找到 {market.value}:{symbol} 的行情。",
                error_code="quote_unavailable",
            )
        data = {
            key: quote.get(key)
            for key in (
                "symbol",
                "name",
                "market",
                "current_price",
                "change_pct",
                "change_amount",
                "prev_close",
                "open_price",
                "high_price",
                "low_price",
                "volume",
                "turnover",
                "turnover_rate",
                "volume_ratio",
                "quote_date",
                "source_timestamp",
                "source",
                "pe_ratio",
                "total_market_value",
                "circulating_market_value",
            )
        }
        name = data.get("name") or symbol
        observed_at = datetime.now(UTC)
        data.update(assistant_quote_fields(market.value, quote, observed_at))
        time_label = data.get("source_timestamp") or data.get("quote_date") or "时间未知"
        return ToolResult.success(
            summary=(
                f"{name}（{market.value}:{symbol}）来源报价 {data.get('current_price')}，"
                f"数据时点 {time_label}；市场 {data['market_status']}，时效 {data['freshness']}。"
                + (f"涨跌幅 {data.get('change_pct')}%。" if data['is_realtime'] else "不能视为当前实时行情。")
            ),
            data=data,
            sources=[{"name": data.get("source") or "PanWatch 行情数据", "as_of": data.get("source_timestamp") or data.get("quote_date")}],
            observed_at=observed_at,
        )

    async def get_kline_summary(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        if market_is_closed(market):
            return market_closed()
        try:
            summary = await asyncio.to_thread(
                KlineCollector(market).get_kline_summary, symbol
            )
        except Exception:  # noqa: BLE001 - source issues must not abort an agent run
            return ToolResult.failure(
                summary="K 线数据暂时不可用。", error_code="kline_unavailable"
            )
        if not isinstance(summary, dict) or not summary:
            return ToolResult.failure(
                summary=f"未找到 {market.value}:{symbol} 的 K 线摘要。",
                error_code="kline_unavailable",
            )
        return ToolResult.success(
            summary=f"{market.value}:{symbol} 的 K 线摘要已就绪：{summary}",
            data=summary,
            sources=[{
                "name": "PanWatch K 线数据",
                "as_of": _data_as_of(
                    summary,
                    "asof",
                    "date",
                    "trade_date",
                    "latest_date",
                    "period_end",
                    "end_date",
                ),
                "period_start": _data_as_of(summary, "period_start", "start_date"),
                "period_end": _data_as_of(summary, "period_end", "end_date", "asof"),
            }],
            observed_at=datetime.now(UTC),
        )

    async def get_stock_news(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        if market_is_closed(market):
            return market_closed()
        try:
            limit = max(1, min(int(arguments.get("limit") or 5), 10))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="新闻条数必须是数字。", error_code="limit_invalid"
            )
        try:
            articles = await asyncio.to_thread(
                md_news, [symbol], since_hours=168, names=None
            )
        except Exception:  # noqa: BLE001 - data-source failures stay within the tool result
            return ToolResult.failure(
                summary="新闻数据暂时不可用。", error_code="news_unavailable"
            )
        items = [
            {
                "title": str(getattr(article, "title", "") or ""),
                "source": str(getattr(article, "source", "") or ""),
                "published_at": _published_at(getattr(article, "publish_time", None)),
                "url": str(getattr(article, "url", "") or ""),
                "importance": int(getattr(article, "importance", 0) or 0),
            }
            for article in articles[:limit]
        ]
        return ToolResult.success(
            summary=f"{market.value}:{symbol} 近 7 天相关新闻 {len(items)} 条。",
            data={"symbol": symbol, "market": market.value, "items": items},
            sources=(
                [
                    {
                        "name": " · ".join(
                            value
                            for value in (
                                str(item.get("source") or "").strip(),
                                str(item.get("title") or "").strip(),
                            )
                            if value
                        )[:200] or "新闻来源",
                        "url": item.get("url") or None,
                        "published_at": str(item.get("published_at") or "")[:200] or None,
                    }
                    for item in items
                ][:5]
                or [{"name": "PanWatch 新闻数据"}]
            ),
            observed_at=datetime.now(UTC),
        )

    async def search_stocks_tool(_request: RunRequest, arguments: dict) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ToolResult.failure(
                summary="请提供股票代码或名称。", error_code="search_query_required"
            )
        raw_market = str(arguments.get("market") or "").strip().upper()
        if raw_market:
            try:
                market = MarketCode(raw_market)
            except ValueError:
                return ToolResult.failure(
                    summary="不支持的市场代码。", error_code="market_invalid"
                )
            market_value = market.value
        else:
            market_value = ""
        try:
            limit = max(1, min(int(arguments.get("limit") or 10), 20))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="搜索条数必须是数字。", error_code="limit_invalid"
            )
        scope = current_scope()
        if market_value and not scope.contains(market_value):
            return market_closed()
        try:
            if scope.disabled_ids:
                items = await asyncio.to_thread(search_stocks, query, market_value, limit, enabled_ids=scope.enabled_ids)
            else:
                items = await asyncio.to_thread(search_stocks, query, market_value, limit)
        except Exception:  # noqa: BLE001 - search providers become controlled results
            return ToolResult.failure(
                summary="股票搜索暂时不可用。", error_code="stock_search_unavailable"
            )
        data = [
            {
                "symbol": str(item.get("symbol") or ""),
                "name": str(item.get("name") or ""),
                "market": str(item.get("market") or ""),
            }
            for item in items
        ]
        return ToolResult.success(
            summary=(f"找到 {len(data)} 个股票标的。" if data else "没有找到匹配的股票标的。"),
            data={"query": query, "count": len(data), "items": data},
            sources=[{"name": "PanWatch 股票清单"}],
            observed_at=datetime.now(UTC),
        )

    async def get_market_status(_request: RunRequest, _arguments: dict) -> ToolResult:
        from src.platform.scheduling import trading_calendar
        markets = []
        scope = current_scope()
        for code, definition in MARKETS.items():
            if not scope.contains(code):
                continue
            try:
                status = trading_calendar.market_status(code)
                is_trading = status == "trading"
            except Exception:  # noqa: BLE001 - calendar failures stay in the result
                status = "unknown"
                is_trading = None
            sessions = [
                f"{item.start.strftime('%H:%M')}-{item.end.strftime('%H:%M')}"
                for item in trading_calendar.trading_sessions(code)
            ]
            markets.append(
                {
                    "market": code.value,
                    "name": definition.name,
                    "timezone": definition.timezone,
                    "status": status,
                    "is_trading": is_trading,
                    "sessions": sessions,
                }
            )
        return ToolResult.success(
            summary="；".join(
                f"{item['name']}"
                f"{'交易中' if item['is_trading'] is True else '已休市' if item['is_trading'] is False else '状态未知'}"
                for item in markets
            ),
            data={"markets": markets},
            sources=[{"name": "PanWatch 市场日历"}],
            observed_at=datetime.now(UTC),
        )

    async def get_hot_stocks(_request: RunRequest, arguments: dict) -> ToolResult:
        scope = current_scope()
        default = next((code for code in scope.enabled_ids if code in {"CN", "HK", "US"}), "")
        if not default and not arguments.get("market"):
            return market_closed()
        market = _market_argument(arguments, default)
        if market is None:
            return ToolResult.failure(
                summary="不支持的市场代码。", error_code="market_invalid"
            )
        if not scope.contains(market):
            return market_closed()
        if market not in {MarketCode.CN, MarketCode.HK, MarketCode.US}:
            return ToolResult.failure(summary="该市场暂不支持热门股票。", error_code="market_unsupported")
        mode = str(arguments.get("mode") or "turnover").strip().lower()
        if mode not in {"turnover", "gainers"}:
            return ToolResult.failure(
                summary="热门股票排序只能是 turnover 或 gainers。",
                error_code="discovery_mode_invalid",
            )
        try:
            limit = max(1, min(int(arguments.get("limit") or 10), 30))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="热门股票条数必须是数字。", error_code="limit_invalid"
            )
        try:
            items = await _discovery_collector().fetch_hot_stocks(
                market=market.value, mode=mode, limit=limit
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="热门股票数据暂时不可用。", error_code="hot_stocks_unavailable"
            )
        data = [_hot_stock_payload(item) for item in items]
        return ToolResult.success(
            summary=f"找到 {len(data)} 个热门股票。",
            data={"market": market.value, "mode": mode, "count": len(data), "items": data},
            sources=[{"name": "PanWatch 热门股票"}],
            observed_at=datetime.now(UTC),
        )

    async def get_hot_boards(_request: RunRequest, arguments: dict) -> ToolResult:
        market = _market_argument(arguments)
        if market is None:
            return ToolResult.failure(
                summary="不支持的市场代码。", error_code="market_invalid"
            )
        if market_is_closed(market):
            return market_closed()
        if market != MarketCode.CN:
            return ToolResult.failure(summary="热门板块暂只支持 A 股。", error_code="market_unsupported")
        mode = str(arguments.get("mode") or "gainers").strip().lower()
        if mode not in {"gainers", "turnover", "hot"}:
            return ToolResult.failure(
                summary="热门板块排序只能是 gainers、turnover 或 hot。",
                error_code="discovery_mode_invalid",
            )
        try:
            limit = max(1, min(int(arguments.get("limit") or 10), 20))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="热门板块条数必须是数字。", error_code="limit_invalid"
            )
        try:
            items = await _discovery_collector().fetch_hot_boards(
                market=market.value, mode=mode, limit=limit
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="热门板块数据暂时不可用。", error_code="hot_boards_unavailable"
            )
        data = [_hot_board_payload(item) for item in items]
        return ToolResult.success(
            summary=f"找到 {len(data)} 个热门板块。",
            data={"market": market.value, "mode": mode, "count": len(data), "items": data},
            sources=[{"name": "PanWatch 热门板块"}],
            observed_at=datetime.now(UTC),
        )

    async def get_board_stocks(_request: RunRequest, arguments: dict) -> ToolResult:
        if market_is_closed(MarketCode.CN):
            return market_closed()
        board_code = str(arguments.get("board_code") or "").strip()
        if not board_code:
            return ToolResult.failure(
                summary="请提供板块代码。", error_code="board_code_required"
            )
        mode = str(arguments.get("mode") or "gainers").strip().lower()
        if mode not in {"gainers", "turnover", "hot"}:
            return ToolResult.failure(
                summary="板块股票排序只能是 gainers、turnover 或 hot。",
                error_code="discovery_mode_invalid",
            )
        try:
            limit = max(1, min(int(arguments.get("limit") or 10), 50))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="板块股票条数必须是数字。", error_code="limit_invalid"
            )
        try:
            items = await _discovery_collector().fetch_board_stocks(
                board_code=board_code, mode=mode, limit=limit
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="板块成分股数据暂时不可用。", error_code="board_stocks_unavailable"
            )
        data = [_hot_stock_payload(item) for item in items]
        return ToolResult.success(
            summary=f"找到 {len(data)} 个板块成分股。",
            data={"board_code": board_code, "mode": mode, "count": len(data), "items": data},
            sources=[{"name": "PanWatch 板块成分股"}],
            observed_at=datetime.now(UTC),
        )

    async def get_stock_fundamentals(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        if market_is_closed(market):
            return market_closed()
        try:
            items = await asyncio.to_thread(
                lambda: get_market_data().fundamentals([symbol], market=market.value)
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="基本面数据暂时不可用。", error_code="fundamentals_unavailable"
            )
        if not items:
            return ToolResult.failure(
                summary=f"未找到 {market.value}:{symbol} 的基本面数据。",
                error_code="fundamentals_unavailable",
            )
        data = _json_safe(items[0])
        return ToolResult.success(
            summary=f"已获取 {market.value}:{symbol} 的基本面摘要。",
            data=data,
            sources=[{
                "name": "PanWatch 基本面数据",
                "as_of": _data_as_of(
                    data,
                    "report_date",
                    "report_period",
                    "reporting_period",
                    "date",
                ),
            }],
            observed_at=datetime.now(UTC),
        )

    async def get_capital_flow(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        if market_is_closed(market):
            return market_closed()
        try:
            item = await asyncio.to_thread(
                lambda: get_market_data().capital_flow(symbol, market=market.value)
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="资金流向数据暂时不可用。", error_code="capital_flow_unavailable"
            )
        if item is None:
            return ToolResult.failure(
                summary=f"未找到 {market.value}:{symbol} 的资金流向数据。",
                error_code="capital_flow_unavailable",
            )
        data = _json_safe(item)
        return ToolResult.success(
            summary=f"已获取 {market.value}:{symbol} 的资金流向摘要。",
            data=data,
            sources=[{
                "name": "PanWatch 资金流向",
                "as_of": _data_as_of(data, "date", "trade_date", "updated_at"),
            }],
            observed_at=datetime.now(UTC),
        )

    async def get_dragon_tiger(_request: RunRequest, arguments: dict) -> ToolResult:
        trade_date = str(arguments.get("date") or "").strip()
        if not trade_date:
            return ToolResult.failure(
                summary="请提供龙虎榜日期，格式为 YYYY-MM-DD。",
                error_code="trade_date_required",
            )
        try:
            datetime.strptime(trade_date, "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError:
            return ToolResult.failure(
                summary="龙虎榜日期格式必须是 YYYY-MM-DD。",
                error_code="trade_date_invalid",
            )
        market = _market_argument(arguments)
        if market is None:
            return ToolResult.failure(
                summary="不支持的市场代码。", error_code="market_invalid"
            )
        if market_is_closed(market):
            return market_closed()
        if market != MarketCode.CN:
            return ToolResult.failure(summary="龙虎榜暂只支持 A 股。", error_code="market_unsupported")
        try:
            items = await asyncio.to_thread(
                lambda: get_market_data().dragon_tiger(
                    date=trade_date, market=market.value
                )
            )
        except Exception:  # noqa: BLE001 - provider failures become controlled results
            return ToolResult.failure(
                summary="龙虎榜数据暂时不可用。", error_code="dragon_tiger_unavailable"
            )
        data = [_json_safe(item) for item in items]
        return ToolResult.success(
            summary=f"{trade_date} 找到 {len(data)} 条龙虎榜记录。",
            data={"market": market.value, "date": trade_date, "count": len(data), "items": data},
            sources=[{"name": "PanWatch 龙虎榜", "as_of": trade_date}],
            observed_at=datetime.now(UTC),
        )

    def _verified_stock_quote(symbol: str, market: MarketCode) -> dict | None:
        # Resolve metadata in a worker before the write transaction. Slow
        # quote providers must not hold a SQLite write lock.
        with Session(bind=db_bind) as db:
            stock = db.query(Stock).filter(
                Stock.symbol == symbol, Stock.market == market.value
            ).first()
            if stock is not None:
                return {"name": stock.name}
        try:
            rows = md_quote_rows([symbol], market.value)
        except Exception:  # noqa: BLE001 - return a controlled write failure
            return None

        def matches(row):
            row_symbol = str(row.get("symbol") or "").strip().upper()
            if market is MarketCode.HK and row_symbol.isdigit():
                row_symbol = row_symbol.zfill(5)
            return row_symbol == symbol

        return next((row for row in rows if matches(row)), None)

    async def create_price_alert(_request: RunRequest, arguments: dict) -> ToolResult:
        parsed = _symbol_and_market(arguments)
        if parsed is None:
            return _failure_for_symbol(arguments)
        symbol, market = parsed
        if market_is_closed(market):
            return market_closed()
        capability_error = alert_capability_error(_request, "create_price_alert", arguments)
        if capability_error:
            return ToolResult.failure(summary=capability_error, error_code="unsupported_watch_request")
        try:
            if arguments.get("condition_group") is not None:
                if "direction" in arguments or "target_price" in arguments:
                    raise ValueError("组合条件与旧式价格参数不能同时提供")
                group = validate_condition_group(arguments["condition_group"])
            else:
                direction = str(arguments.get("direction") or "").strip().lower()
                if direction not in {"above", "below"}:
                    raise ValueError("提醒方向只能是 above 或 below")
                group = validate_condition_group({"op": "and", "items": [{"type": "price", "op": ">=" if direction == "above" else "<=", "value": arguments.get("target_price")}]})
                if group["items"][0]["value"] <= 0:
                    raise ValueError("提醒价格必须大于零")
            cooldown_minutes = nonnegative_integer(arguments.get("cooldown_minutes", 30))
            max_triggers = nonnegative_integer(arguments.get("max_triggers_per_day", 3))
            expiry = parse_expire_at(arguments.get("expire_at"))
            if expiry and expiry <= datetime.now(UTC).replace(tzinfo=None):
                raise ValueError("到期时间必须在未来")
            channels = await run_db_operation(db_bind, lambda db: validate_channel_ids(db, arguments.get("notify_channel_ids")))
            hours = arguments.get("market_hours_mode", "trading_only")
            repeat = arguments.get("repeat_mode", "repeat")
            if hours not in {"always", "trading_only"} or repeat not in {"once", "repeat"}:
                raise ValueError("交易时段或重复模式不受支持")
        except (ValueError, TypeError) as exc:
            return ToolResult.failure(summary=str(exc), error_code="price_alert_invalid")

        quote = await asyncio.to_thread(_verified_stock_quote, symbol, market)
        if quote is None:
            return ToolResult.failure(
                summary=f"PanWatch 股票库中未找到 {market.value}:{symbol}，未创建提醒。",
                error_code="stock_not_found",
            )
        def persist(db):
            stock = db.query(Stock).filter(
                Stock.symbol == symbol, Stock.market == market.value
            ).first()
            stock_registered = stock is None
            if stock is None:
                stock = Stock(
                    symbol=symbol,
                    name=str(quote.get("name") or symbol).strip() or symbol,
                    market=market.value,
                )
                db.add(stock)
                # Registration and the rule share a single commit.
                db.flush()
            label = condition_summary(group)
            rule = create_alert_rule(
                db, stock_id=stock.id,
                name=str(arguments.get("name") or "").strip() or f"{stock.name} {label}",
                enabled=True, condition_group=group, market_hours_mode=hours,
                cooldown_minutes=cooldown_minutes, max_triggers_per_day=max_triggers,
                repeat_mode=repeat, expire_at=expiry, notify_channel_ids=channels,
            )
            item = compact_alert_rule(rule)
            item["stock_registered"] = stock_registered
            return ToolResult.success(
                summary=f"已创建提醒 #{rule.id}：{market.value}:{symbol}，{label}；完整规则已回读确认。",
                data=item, sources=[{"name": "PanWatch 价格提醒", "as_of": datetime.now(UTC).isoformat()}],
                observed_at=datetime.now(UTC),
            )

        return await run_db_operation(db_bind, persist)

    async def get_price_alerts(_request: RunRequest, arguments: dict) -> ToolResult:
        """Return compact alert facts so the model can reference a rule ID."""
        symbol = str(arguments.get("symbol") or "").strip().upper() or None
        market = _optional_market(arguments)
        if arguments.get("market") and market is None:
            return ToolResult.failure(
                summary="不支持的市场代码。", error_code="market_invalid"
            )
        if symbol and market is MarketCode.HK and symbol.isdigit():
            symbol = symbol.zfill(5)
        try:
            limit = max(1, min(int(arguments.get("limit") or 20), 50))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="查询条数必须是数字。", error_code="limit_invalid"
            )
        enabled = arguments.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            return ToolResult.failure(
                summary="enabled 必须是布尔值。", error_code="enabled_invalid"
            )

        def load(db):
            return [compact_alert_rule(row) for row in list_alert_rules(
                db, symbol=symbol, market=market.value if market else None,
                enabled=enabled, limit=limit,
            )]

        items = await run_db_operation(db_bind, load)
        snapshot_at = datetime.now(UTC)
        if not items:
            return ToolResult.success(
                summary="没有找到符合条件的价格提醒。",
                data={"count": 0, "items": []},
                sources=[{"name": "PanWatch 价格提醒", "as_of": snapshot_at.isoformat()}],
                observed_at=snapshot_at,
            )
        summary = "；".join(
            f"#{item['rule_id']} {item['stock_name'] or item['symbol']}（{item['market']}:{item['symbol']}，"
            f"{_alert_condition_summary(item)}，{'启用' if item['enabled'] else '停用'}）"
            for item in items[:5]
        )
        if len(items) > 5:
            summary += f"；另有 {len(items) - 5} 条"
        return ToolResult.success(
            summary=f"找到 {len(items)} 条价格提醒：{summary}",
            data={"count": len(items), "items": items},
            sources=[{"name": "PanWatch 价格提醒", "as_of": snapshot_at.isoformat()}],
            observed_at=snapshot_at,
        )

    async def update_price_alert(_request: RunRequest, arguments: dict) -> ToolResult:
        capability_error = alert_capability_error(_request, "update_price_alert", arguments)
        if capability_error:
            return ToolResult.failure(summary=capability_error, error_code="unsupported_watch_request")
        """Update one rule after the runtime's human approval gate."""
        try:
            rule_id = int(arguments.get("rule_id"))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="请提供有效的提醒 ID。", error_code="rule_id_invalid"
            )
        updates = {
            key: arguments[key]
            for key in (
                "name",
                "enabled",
                "direction",
                "target_price",
                "cooldown_minutes",
                "max_triggers_per_day",
                "repeat_mode",
                "market_hours_mode",
                "expire_at",
                "condition_group",
                "notify_channel_ids",
            )
            if key in arguments
        }
        try:
            item = await run_db_operation(
                db_bind, lambda db: compact_alert_rule(update_alert_rule(db, rule_id, updates))
            )
        except LookupError:
            return ToolResult.failure(
                summary=f"未找到价格提醒 #{rule_id}。",
                error_code="price_alert_not_found",
            )
        except ValueError as exc:
            return ToolResult.failure(
                summary=str(exc), error_code="price_alert_invalid"
            )
        return ToolResult.success(
            summary=(
                f"已更新价格提醒 #{rule_id}：{item['stock_name'] or item['symbol']}，"
                f"{_alert_condition_summary(item)}，{'启用' if item['enabled'] else '停用'}。"
            ),
            data=item,
            sources=[{"name": "PanWatch 价格提醒"}],
            observed_at=datetime.now(UTC),
        )

    async def delete_price_alert(_request: RunRequest, arguments: dict) -> ToolResult:
        """Delete one rule and its hit history after human approval."""
        try:
            rule_id = int(arguments.get("rule_id"))
        except (TypeError, ValueError):
            return ToolResult.failure(
                summary="请提供有效的提醒 ID。", error_code="rule_id_invalid"
            )
        def remove(db):
            rule = get_alert_rule(db, rule_id)
            if rule is None:
                raise LookupError(rule_id)
            item = compact_alert_rule(rule)
            delete_alert_rule(db, rule_id)
            return item

        try:
            item = await run_db_operation(db_bind, remove)
        except LookupError:
            return ToolResult.failure(
                summary=f"未找到价格提醒 #{rule_id}。",
                error_code="price_alert_not_found",
            )
        return ToolResult.success(
            summary=f"已删除价格提醒 #{rule_id}：{item['stock_name'] or item['symbol']}。",
            data={"rule_id": rule_id, "deleted": True},
            sources=[{"name": "PanWatch 价格提醒"}],
            observed_at=datetime.now(UTC),
        )

    registry.register(
        tool_spec(
            name="get_portfolio",
            title="查询持仓",
            description="查询用户的实盘和模拟盘持仓摘要。",
            risk=ToolRisk.READ,
            input_schema={"type": "object", "properties": {}},
        ),
        get_portfolio,
    )
    registry.register(
        tool_spec(
            name="get_stock_quote",
            title="查询实时行情",
            description="查询一只股票的最新价、涨跌幅和日内交易数据。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "股票代码，例如 600519",
                    },
                    "market": {
                        "type": "string",
                        "default": "CN",
                        "description": "市场代码",
                    },
                },
            },
        ),
        get_stock_quote,
    )
    registry.register(
        tool_spec(
            name="find_research_candidates",
            title="发现研究候选",
            description="查询 PanWatch 最新机会信号，返回适合进一步研究的候选标的及其评分、风险和入场计划。只读，不会刷新策略或执行交易。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "properties": {
                    "market": {
                        "type": "string",
                        "enum": list(current_scope().enabled_ids),
                        "description": "可选市场代码；不填表示全部市场",
                    },
                    "holding": {
                        "type": "string",
                        "enum": ["all", "held", "unheld"],
                        "default": "unheld",
                        "description": "持仓过滤；默认只看未持仓标的",
                    },
                    "risk_level": {
                        "type": "string",
                        "enum": ["all", "low", "medium", "high"],
                        "default": "all",
                        "description": "可选风险等级过滤",
                    },
                    "min_score": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 100,
                        "default": 70,
                        "description": "最低机会分数",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 5,
                        "description": "最多返回候选数量",
                    },
                },
            },
        ),
        find_research_candidates,
    )
    registry.register(
        tool_spec(
            name="get_kline_summary",
            title="分析 K 线走势",
            description="获取一只股票的均线、动量和近期 K 线指标摘要。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "股票代码，例如 600519",
                    },
                    "market": {
                        "type": "string",
                        "default": "CN",
                        "description": "市场代码",
                    },
                },
            },
        ),
        get_kline_summary,
    )
    registry.register(
        tool_spec(
            name="get_stock_news",
            title="检索股票新闻",
            description="检索一只股票最近七天的相关新闻并返回精简摘要。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "股票代码，例如 600519",
                    },
                    "market": {
                        "type": "string",
                        "default": "CN",
                        "description": "市场代码",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 5,
                    },
                },
            },
        ),
        get_stock_news,
    )
    registry.register(
        tool_spec(
            name="search_stocks",
            title="搜索股票标的",
            description="按股票代码或名称搜索 PanWatch 股票清单，用于确认标的代码和市场。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": {"type": "string", "description": "股票代码或名称"},
                    "market": {
                        "type": "string",
                        "enum": list(current_scope().enabled_ids),
                        "description": "可选市场代码；不填表示全部市场",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "default": 10,
                    },
                },
            },
        ),
        search_stocks_tool,
    )
    registry.register(
        tool_spec(
            name="get_market_status",
            title="查询市场状态",
            description="查询 A 股、港股和美股当前是否处于交易时段及交易时间安排。",
            risk=ToolRisk.READ,
            input_schema={"type": "object", "properties": {}},
        ),
        get_market_status,
    )
    registry.register(
        tool_spec(
            name="get_hot_stocks",
            title="查询热门股票",
            description="按成交额或涨幅查询指定市场的热门股票榜单。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "properties": {
                    "market": {
                        "type": "string",
                        "description": "省略时查询已启用且支持榜单的第一个市场。",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["turnover", "gainers"],
                        "default": "turnover",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 30,
                        "default": 10,
                    },
                },
            },
        ),
        get_hot_stocks,
    )
    registry.register(
        tool_spec(
            name="get_hot_boards",
            title="查询热门板块",
            description="按涨幅、成交额或热度查询指定市场的热门板块和主题。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "properties": {
                    "market": {
                        "type": "string",
                        "enum": ["CN"],
                        "default": "CN",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["gainers", "turnover", "hot"],
                        "default": "gainers",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "default": 10,
                    },
                },
            },
        ),
        get_hot_boards,
    )
    registry.register(
        tool_spec(
            name="get_board_stocks",
            title="查询板块成分股",
            description="查询指定板块中按涨幅、成交额或热度排序的成分股。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["board_code"],
                "properties": {
                    "board_code": {"type": "string", "description": "板块代码"},
                    "mode": {
                        "type": "string",
                        "enum": ["gainers", "turnover", "hot"],
                        "default": "gainers",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "default": 10,
                    },
                },
            },
        ),
        get_board_stocks,
    )
    registry.register(
        tool_spec(
            name="get_stock_fundamentals",
            title="查询股票基本面",
            description="查询一只股票的估值、盈利、成长和财报期等基本面摘要。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码，例如 600519"},
                    "market": {"type": "string", "default": "CN"},
                },
            },
        ),
        get_stock_fundamentals,
    )
    registry.register(
        tool_spec(
            name="get_capital_flow",
            title="查询资金流向",
            description="查询一只股票的主力、超大单和大单等资金流向摘要。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "properties": {
                    "symbol": {"type": "string", "description": "股票代码，例如 600519"},
                    "market": {"type": "string", "default": "CN"},
                },
            },
        ),
        get_capital_flow,
    )
    registry.register(
        tool_spec(
            name="get_dragon_tiger",
            title="查询龙虎榜",
            description="查询指定交易日的龙虎榜上榜股票、上榜原因和买卖金额。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "required": ["date"],
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "交易日期，格式 YYYY-MM-DD",
                    },
                    "market": {"type": "string", "default": "CN"},
                },
            },
        ),
        get_dragon_tiger,
    )
    registry.register(
        tool_spec(
            name="get_price_alerts",
            title="查询价格提醒",
            description="查询用户已创建的价格提醒，返回提醒 ID、标的、条件和启用状态。",
            risk=ToolRisk.READ,
            input_schema={
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": "可选股票代码；不填则查询所有标的",
                    },
                    "market": {
                        "type": "string",
                        "enum": list(current_scope().enabled_ids),
                        "description": "可选市场代码",
                    },
                    "enabled": {
                        "type": "boolean",
                        "description": "可选，仅返回启用或停用的提醒",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "default": 20,
                    },
                },
            },
        ),
        get_price_alerts,
    )
    condition_schema = {
        "type": "object", "required": ["op", "items"], "additionalProperties": False,
        "properties": {
            "op": {"type": "string", "enum": ["and", "or"]},
            "items": {"type": "array", "minItems": 1, "maxItems": 20, "items": {
                "type": "object", "required": ["type", "op", "value"], "additionalProperties": False,
                "properties": {
                    "type": {"type": "string", "enum": ["price", "change_pct", "turnover", "volume", "volume_ratio"]},
                    "op": {"type": "string", "enum": [">=", "<=", ">", "<", "==", "=", "!=", "<>", "between", "in"]},
                    "value": {"oneOf": [{"type": "number"}, {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}]},
                },
            }},
        },
    }
    scheduling_properties = {
        "condition_group": condition_schema,
        "cooldown_minutes": {"type": "integer", "minimum": 0, "default": 30},
        "max_triggers_per_day": {"type": "integer", "minimum": 0, "default": 3},
        "repeat_mode": {"type": "string", "enum": ["once", "repeat"], "default": "repeat"},
        "market_hours_mode": {"type": "string", "enum": ["trading_only", "always"], "default": "trading_only"},
        "expire_at": {"type": ["string", "null"], "description": "ISO-8601 instant with timezone; use the checked request horizon."},
        "notify_channel_ids": {"type": "array", "uniqueItems": True, "items": {"type": "integer", "minimum": 1}, "description": "Enabled channel IDs from get_notification_channels; empty uses enabled default channels."},
    }
    registry.register(
        tool_spec(
            name="update_price_alert",
            title="修改价格提醒",
            description="修改提醒完整组合条件、到期、渠道、时段、频率或启用状态，需批准。组合条件不能与旧式 direction/target_price 同时传入。",
            risk=ToolRisk.WRITE,
            confirmation_required=True,
            input_schema={
                "type": "object",
                "required": ["rule_id"],
                "properties": {
                    **scheduling_properties,
                    "rule_id": {
                        "type": "integer",
                        "description": "查询价格提醒得到的提醒 ID",
                    },
                    "name": {"type": "string", "description": "新的提醒名称"},
                    "enabled": {"type": "boolean", "description": "是否启用"},
                    "direction": {
                        "type": "string",
                        "enum": ["above", "below"],
                        "description": "价格触发方向",
                    },
                    "target_price": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": "新的目标价格",
                    },
                    "cooldown_minutes": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "触发后的冷却分钟数",
                    },
                    "max_triggers_per_day": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "每日最大触发次数，0 表示不限制",
                    },
                    "repeat_mode": {
                        "type": "string",
                        "enum": ["once", "repeat"],
                    },
                    "market_hours_mode": {
                        "type": "string",
                        "enum": ["trading_only", "always"],
                    },
                    "expire_at": {
                        "type": ["string", "null"],
                        "description": "ISO-8601 到期时间，必须带 Z 或明确时区偏移；传 null 清除到期时间",
                    },
                },
            },
        ),
        update_price_alert,
    )
    registry.register(
        tool_spec(
            name="delete_price_alert",
            title="删除价格提醒",
            description="删除一条价格提醒及其历史命中记录，需要用户批准。",
            risk=ToolRisk.WRITE,
            confirmation_required=True,
            input_schema={
                "type": "object",
                "required": ["rule_id"],
                "properties": {
                    "rule_id": {
                        "type": "integer",
                        "description": "查询价格提醒得到的提醒 ID",
                    }
                },
            },
        ),
        delete_price_alert,
    )
    registry.register(
        tool_spec(
            name="create_price_alert",
            title="创建价格提醒",
            description="创建完整组合提醒，需要批准。先 check_watch_request 和查询渠道；支持组合条件或旧式 direction/target_price 二选一；不支持收盘/均线/连续确认。",
            risk=ToolRisk.WRITE,
            confirmation_required=True,
            input_schema={
                "type": "object",
                "required": ["symbol"],
                "anyOf": [{"required": ["condition_group"]}, {"required": ["direction", "target_price"]}],
                "properties": {
                    **scheduling_properties,
                    "symbol": {
                        "type": "string",
                        "description": "股票代码，例如 600519",
                    },
                    "market": {
                        "type": "string",
                        "default": "CN",
                        "description": "市场代码",
                    },
                    "direction": {
                        "type": "string",
                        "enum": ["above", "below"],
                        "description": "价格向上或向下触及目标价",
                    },
                    "target_price": {"type": "number", "exclusiveMinimum": 0},
                    "cooldown_minutes": {
                        "type": "integer",
                        "minimum": 0,
                        "default": 30,
                    },
                    "name": {"type": "string", "description": "可选的提醒名称"},
                },
            },
        ),
        create_price_alert,
    )
    for name in (
        "find_research_candidates",
        "get_kline_summary",
        "get_hot_stocks",
        "get_hot_boards",
        "get_board_stocks",
        "get_stock_fundamentals",
        "get_capital_flow",
        "get_dragon_tiger",
        "update_price_alert",
        "delete_price_alert",
        "create_price_alert",
    ):
        registry.set_exposure(name, ToolExposure.DEFERRED)
    register_context_tools(registry, db_bind, tool_spec)
    return registry
