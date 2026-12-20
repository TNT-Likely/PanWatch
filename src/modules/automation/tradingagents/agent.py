"""TradingAgentsAgent — PanWatch 的 BaseAgent 子类,集成 TauricResearch/TradingAgents。

设计要点(详见 .docs/tradingagents/02-technical-design.md):
1. collect() 走 PanWatch Provider Orchestrator,4 类数据并发拉
2. analyze() 重写,不走单次 ai_client.chat,而是调 TradingAgentsGraph
3. monkeypatch route_to_vendor 让 TradingAgents 拿到 PanWatch 数据(A 股专用)
4. progress callbacks + provider Token usage + 同日缓存
"""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text

from src.modules.automation.agent_runs import new_tradingagents_trace
from src.modules.automation.base import AgentContext, AnalysisResult, BaseAgent, market_scope_skipped
from src.modules.automation.scheduling_policy import scoped_context
from src.modules.automation.tradingagents.observability import (
    get_today_cache_key,
)
from src.modules.automation.tradingagents.runtime_support import (
    VALID_ANALYSTS,
    apply_compat_patches,
    bounded_tier_clients,
    build_ta_llm_config,
)
from src.modules.automation.tradingagents.data_context import (
    build_stock_metadata_context,
    patch_instrument_context,
    to_tradingagents_portfolio,
)
from src.modules.automation.tradingagents.observability import PanWatchProgressHandler
from src.modules.automation.tradingagents.decision import map_state_to_result, maybe_emit_paper_trading_signal
from src.modules.automation.suggestion_pool import save_suggestion
from src.modules.automation.tradingagents.toolkit_adapter import (
    panwatch_data_context,
    patch_route_to_vendor,
)
from src.modules.research.analysis_history import get_analysis, save_analysis
from src.platform.markets.scope import active_scope, read_scope
from src.platform.persistence.database import SessionLocal

logger = logging.getLogger(__name__)

__all__ = ["TradingAgentsAgent", "TradingAgentsUnavailable"]


def get_market_data():
    """lazy import,便于测试 monkeypatch(module 级)。"""
    from src.platform.marketdata.marketdata_client import get_market_data as _g

    return _g()


class TradingAgentsUnavailable(RuntimeError):
    """tradingagents 库未安装或上游 API 变更导致不可用。"""


def _bounded_graph_class(graph_cls, *, api_key: str | None = None):
    """让 TradingAgentsGraph 把请求边界传给 LangChain LLM 客户端。

    TradingAgents 0.7 通过 create_tier_client 构造两个模型。
    仅在构造期间适配 timeout，保持上游工厂和并行图执行行为。
    """

    class BoundedTradingAgentsGraph(graph_cls):
        def __init__(self, *args, **kwargs):
            with bounded_tier_clients(api_key):
                super().__init__(*args, **kwargs)

    BoundedTradingAgentsGraph.__name__ = (
        f"Bounded{getattr(graph_cls, '__name__', 'TradingAgentsGraph')}"
    )
    return BoundedTradingAgentsGraph


class TradingAgentsAgent(BaseAgent):
    name = "tradingagents"
    display_name = "TradingAgents 深度分析"
    description = "多 Agent 投资决策框架，支持分析师、辩论、风控与 PM 决策"

    def __init__(
        self,
        analyst_types: list[str] | None = None,
        debate_rounds: int = 1,
        monthly_budget_usd: float | None = None,  # ignored legacy configuration
        over_budget_action: str | None = None,   # ignored legacy configuration
        cache_ttl_hours: int = 12,
        output_language: str = "Chinese",
        deep_model: str | None = None,    # 推理/辩论/PM 用的强模型 (留空走默认)
        quick_model: str | None = None,   # 分析师工具调用用的快模型 (留空 = deep_model)
        timeout_minutes: int = 30,        # 整个流程硬超时;0.3.0 工具链更重,默认提到 30 min
        collection_timeout_seconds: int = 45,  # 单个外部数据源采集硬超时
        emit_paper_trading_signal: bool = False,  # 是否把 BUY 决策写入 StrategySignalRun 驱动模拟盘
        enable_sec_edgar: bool = False,   # 美股财报可显式优先使用 SEC EDGAR
        holding_period_days: int = 5,     # 上游决策质量回测/持仓期限语义
        llm_timeout_seconds: int = 300,   # 单次 LLM 请求超时,给慢响应留出时间
        llm_max_retries: int = 0,         # 深度分析不在图内重复重试供应商请求
        # 保留旧配置字段的兼容入口，但不再向模型传递输出上限。
        llm_max_tokens: int | None = None,
        auto_trigger: dict | None = None,  # 联动条件由 operations 读取；不影响本次图执行
    ):
        # 校验分析师配置
        analysts = list(analyst_types or sorted(VALID_ANALYSTS))
        invalid = [a for a in analysts if a not in VALID_ANALYSTS]
        if invalid:
            raise ValueError(
                f"非法 analyst 名: {invalid}; "
                f"合法值: {sorted(VALID_ANALYSTS)}"
            )

        self.analyst_types = analysts
        self.debate_rounds = max(1, int(debate_rounds))
        # Legacy budget options are accepted but ignored so existing settings
        # do not discard model, timeout or debate configuration on upgrade.
        self.cache_ttl_hours = max(0, int(cache_ttl_hours))
        self.output_language = output_language
        self.deep_model = (deep_model or "").strip() or None
        self.quick_model = (quick_model or "").strip() or None
        self.timeout_minutes = max(1, int(timeout_minutes))
        self.collection_timeout_seconds = max(5, int(collection_timeout_seconds))
        self.emit_paper_trading_signal = bool(emit_paper_trading_signal)
        self.enable_sec_edgar = bool(enable_sec_edgar)
        self.holding_period_days = max(1, int(holding_period_days))
        self.llm_timeout_seconds = max(1, int(llm_timeout_seconds))
        self.llm_max_retries = max(0, int(llm_max_retries))

        # 软依赖检测
        self._available, self._import_error = self._check_availability()

    # ---- BaseAgent 抽象方法 ----

    async def collect(self, context: AgentContext) -> dict:
        """从 PanWatch 数据体系收集数据,并发拉 4 类(走 marketdata 包)。"""
        if not context.watchlist:
            raise ValueError("TradingAgents 需要至少 1 只股票")
        # 单只标的为粒度;若 watchlist 多只,取第一只
        stock = context.watchlist[0]
        market_revisions = active_scope().revisions_for({stock.market.value})
        requested = getattr(context, "_requested_market_revisions", None)
        if market_revisions is None or (isinstance(requested, dict) and requested != market_revisions):
            return {"stock": stock, "market_revisions": None}

        from src.platform.marketdata.marketdata_client import _quote_to_row

        trace_id = getattr(context, "_trace_id", "")
        if not isinstance(trace_id, str) or not trace_id:
            trace_id = new_tradingagents_trace(stock.symbol, stock.market.value)
        progress_handler = PanWatchProgressHandler(trace_id, self.name)
        setattr(context, "_progress_handler", progress_handler)
        progress_handler.emit("data_collection", "stage_start", symbol=stock.symbol)

        async def _source(name: str, fn, fallback):
            progress_handler.emit("data_collection", "source_start", source=name)
            try:
                value = await asyncio.wait_for(
                    asyncio.to_thread(fn),
                    timeout=self.collection_timeout_seconds,
                )
                if name in {"quote", "klines"} and not value:
                    progress_handler.emit(
                        "data_collection",
                        "source_error",
                        source=name,
                        error="empty result",
                    )
                else:
                    progress_handler.emit("data_collection", "source_end", source=name)
                return value
            except Exception as e:
                # 429、网络超时和单源解析错误都只影响该源，不阻塞整个分析。
                logger.warning(f"[TA] 数据源 {name} 失败,使用空结果: {e}")
                progress_handler.emit(
                    "data_collection",
                    "source_error",
                    source=name,
                    error=str(e)[:200],
                )
                return fallback

        try:
            md = get_market_data()
            sym, mkt = stock.symbol, stock.market.value
            from src.platform.marketdata.collectors.kline_collector import kline_source

            with kline_source(f"tradingagents:{trace_id}"):
                quotes, klines_list, cf, events_list = await asyncio.gather(
                    _source("quote", lambda: md.quotes([sym], market=mkt), []),
                    # 一次准备足够验证快照和 200 日均线使用的历史，后续 analyst
                    # 直接复用这份缓存，不再重复请求 750 日 K 线。
                    _source("klines", lambda: md.klines(sym, market=mkt, days=750), []),
                    _source("capital_flow", lambda: md.capital_flow(sym, market=mkt), None),
                    _source("events", lambda: md.events([sym], market=mkt, since_days=30), []),
                )
        except Exception as e:
            logger.warning(f"[TA] 初始化数据源失败,使用空结果: {e}")
            quotes, klines_list, cf, events_list = [], [], None, []
        try:
            quote_dict = _quote_to_row(quotes[0]) if quotes else {}
        except Exception as e:
            logger.warning(f"[TA] 行情结果解析失败,使用空结果: {e}")
            quote_dict = {}
        capital_list = [cf] if cf else []

        # A 股 fetch 真实财报(akshare),非 A 股留空
        financial: dict | None = None
        if (
            stock.market.value == "CN"
            and getattr(stock, "asset_type", "stock") != "etf"
            and stock.symbol.isdigit()
            and len(stock.symbol) == 6
        ):
            try:
                from src.modules.automation.tradingagents.data_context import fetch_financial_abstract
                financial = await _source(
                    "financial",
                    lambda: fetch_financial_abstract(stock.symbol),
                    None,
                )
            except Exception as e:
                logger.debug(f"[TA] 财报模块不可用,跳过: {e}")

        # 预算技术指标(MA/MACD/RSI/KDJ/BOLL),给 get_indicators 工具用
        technical = None
        try:
            from src.platform.marketdata.collectors.kline_collector import KlineCollector
            technical = await _source(
                "technical",
                lambda: KlineCollector(stock.market).get_technical_indicators(
                    stock.symbol,
                    klines=klines_list or None,
                ),
                None,
            )
        except Exception as e:
            logger.debug(f"[TA] 技术指标模块不可用,跳过: {e}")
        progress_handler.emit("data_collection", "stage_end", symbol=stock.symbol)

        return {
            "stock": stock,
            "market_revisions": market_revisions,
            "quote": quote_dict,
            "klines": klines_list,
            "capital_flow": capital_list,
            "events": events_list,
            "financial": financial,
            "technical": technical,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }

    def build_prompt(self, data: dict, context: AgentContext) -> tuple[str, str]:
        # BaseAgent 抽象要求,但本 agent 不走单次 prompt
        return "", ""

    async def run_single(self, context: AgentContext, symbol: str, *, market: str) -> AnalysisResult:
        targets = [s for s in context.watchlist if s.symbol == symbol and s.market == market]
        if not targets:
            raise ValueError(f"run_single: {market}:{symbol} 不在 watchlist 中")
        return await self.run(scoped_context(context, targets))

    async def should_notify(self, result: AnalysisResult) -> bool:
        return not result.raw_data.get("skipped")

    def notification_scope_current(self, result: AnalysisResult) -> bool:
        revisions = result.raw_data.get("market_revisions")
        return revisions is not None and active_scope().revisions_for(revisions) == revisions

    def notification_dedupe_scope(self, result: AnalysisResult) -> str:
        return f"{self.name}:{result.raw_data.get('stock_market', '')}"

    # ---- 重写 analyze:走 TradingAgents 多 Agent 流 ----

    async def analyze(self, context: AgentContext, data: dict) -> AnalysisResult:
        if not self._available:
            raise TradingAgentsUnavailable(self._import_error)

        stock = data["stock"]
        trace_id = getattr(context, "_trace_id", "") or new_tradingagents_trace(stock.symbol, stock.market.value)
        force_refresh = bool(getattr(context, "_force_refresh", False))
        current_revisions = active_scope().revisions_for({stock.market.value})
        market_revisions = data.get("market_revisions", current_revisions)
        if market_revisions is None or market_revisions != current_revisions:
            return market_scope_skipped(self, context.report_language, kind="analysis")

        # 0) 同日缓存命中(force_refresh=True 时跳过)
        if not force_refresh:
            cached = self._try_cache_hit(stock, market_revisions, context.report_language)
            if cached is not None:
                logger.info(
                    f"[TA] 命中同日缓存 (agent=tradingagents symbol={stock.symbol})"
                )
                cached.raw_data["from_cache"] = True
                return cached

        # 2) 构造 TradingAgents config (支持 deep / quick 双模型)
        from src.platform.persistence.database import DB_PATH
        output_language = "English" if context.report_language == "en-US" else "Chinese"
        ta_runtime_dir = Path(DB_PATH).resolve().parent / "tradingagents"
        ta_config = build_ta_llm_config(
            context.ai_client,
            debate_rounds=self.debate_rounds,
            selected_analysts=self.analyst_types,
            output_language=output_language,
            deep_model=self.deep_model,
            quick_model=self.quick_model,
            market=stock.market.value,
            enable_sec_edgar=self.enable_sec_edgar,
            runtime_dir=ta_runtime_dir,
            holding_period_days=self.holding_period_days,
            llm_timeout_seconds=self.llm_timeout_seconds,
            llm_max_retries=self.llm_max_retries,
        )
        logger.info(
            "[TA] 执行参数 timeout_minutes=%s llm_timeout_seconds=%s "
            "collection_timeout_seconds=%s llm_max_retries=%s deep_model=%s quick_model=%s",
            self.timeout_minutes, self.llm_timeout_seconds,
            self.collection_timeout_seconds, self.llm_max_retries,
            ta_config["deep_think_llm"], ta_config["quick_think_llm"],
        )

        # 3) 进度回调
        progress_handler = getattr(context, "_progress_handler", None)
        if not isinstance(progress_handler, PanWatchProgressHandler):
            progress_handler = PanWatchProgressHandler(trace_id, self.name)
        cancel_event = threading.Event()
        progress_handler.cancel_event = cancel_event

        # 4) 标的元信息走 instrument_context；用户持仓走 TradingAgents 0.5.0 原生 portfolio。
        current_price = (data.get("quote") or {}).get("current_price")
        cur_price_num = current_price if isinstance(current_price, (int, float)) else None
        quote_data = data.get("quote") or {}

        meta_context = build_stock_metadata_context(
            stock_symbol=stock.symbol,
            stock_name=stock.name or "",
            market=stock.market.value,
            current_price=cur_price_num,
            industry=quote_data.get("industry", "") if isinstance(quote_data, dict) else "",
            asset_type=getattr(stock, "asset_type", None),
        )
        # 5) 同步阻塞,丢到线程池;加硬超时防卡死
        try:
            ta_result = await asyncio.wait_for(
                asyncio.to_thread(
                    self._run_tradingagents_sync,
                    ai_client=context.ai_client,
                    symbol=stock.symbol,
                    market=stock.market.value,
                    ta_config=ta_config,
                    progress_handler=progress_handler,
                    panwatch_data=data,
                    stock_metadata_context=meta_context,
                    portfolio=getattr(context, "portfolio", None),
                    cancel_event=cancel_event,
                ),
                timeout=self.timeout_minutes * 60,
            )
        except asyncio.TimeoutError:
            cancel_event.set()
            # 超时:尝试落库部分进度供后续查看
            partial_usage = progress_handler.token_usage
            partial_stages = list(getattr(progress_handler, "_completed_stages", set()))
            logger.warning(
                f"[TA] 执行超时 (>{self.timeout_minutes} 分钟). "
                f"已完成阶段: {partial_stages}, 已记录 Token {partial_usage['total_tokens']}"
            )
            partial_msg = (
                f"分析超时(>{self.timeout_minutes} 分钟)。"
                f"已完成 {len(partial_stages)} 个阶段。"
                f"建议:① 缩短 debate_rounds;② 换更快的模型(如 deepseek-chat);"
                f"③ 调高 timeout_minutes。"
            )
            raise RuntimeError(partial_msg)
        except asyncio.CancelledError:
            cancel_event.set()
            raise
        except Exception:
            cancel_event.set()
            raise

        # 5) 映射成 AnalysisResult
        result = map_state_to_result(
            stock=stock,
            ta_result=ta_result,
            model_label=context.model_label,
            output_language=output_language,
        )
        result.raw_data["asset_type"] = stock.asset_type

        # 存分析时实时价 → 历史决策表"分析价"立即显示(不必等当日 K线收盘回填)
        _quote = data.get("quote") or {}
        _cp = _quote.get("current_price")
        if isinstance(_cp, (int, float)):
            result.raw_data["price_at_analysis"] = float(_cp)

        # 5b) 把本次 trace_id 的 toolkit 诊断聚合,持久化进 raw_data,
        # 让历史报告 DoneView 也能展示数据注入情况。
        try:
            tid = getattr(progress_handler, "trace_id", "") if progress_handler else ""
            if tid:
                result.raw_data["toolkit_diagnostic"] = self._collect_toolkit_diagnostic(tid)
        except Exception as e:
            logger.warning(f"[TA] 收集 toolkit 诊断失败,忽略: {e}")

        if not await asyncio.to_thread(self._persist_result, stock, result, market_revisions):
            logger.info("[TA] 市场设置在分析期间已变更，丢弃 %s:%s 的结果", stock.market.value, stock.symbol)
            return market_scope_skipped(self, context.report_language, kind="analysis")
        return result

    def _persist_result(self, stock, result: AnalysisResult, market_revisions: dict[str, str]) -> bool:
        with SessionLocal.begin() as db:
            # Market settings use the same SQLite writer lock. Validate and commit as one operation.
            db.execute(text("BEGIN IMMEDIATE"))
            if read_scope(db).revisions_for(market_revisions) != market_revisions:
                return False

            market = stock.market.value
            result.raw_data.update(stock_market=market, market_revisions=market_revisions)
            save_analysis(
                agent_name=self.name,
                stock_symbol=stock.symbol,
                stock_market=market,
                content=result.content,
                title=result.title,
                raw_data=result.raw_data,
                db_session=db,
            )
            sug = result.raw_data.get("suggestion") or {}
            save_suggestion(
                stock_symbol=stock.symbol,
                stock_name=stock.name,
                stock_market=market,
                action=(sug.get("action") or "hold").lower(),
                suggestion_state=sug,
                action_label=sug.get("action_label") or "持有",
                agent_name=self.name,
                agent_label="TradingAgents 深度",
                signal=(sug.get("signal") or "")[:500],
                reason=(sug.get("reason") or "")[:1000],
                expires_hours=24,
                ai_response=result.content[:2000],
                meta={
                    "cost_usd": result.raw_data.get("cost_usd", 0),
                    "decision": result.raw_data.get("decision", "HOLD"),
                    "confidence": sug.get("confidence"),
                },
                db_session=db,
            )
            if self.emit_paper_trading_signal:
                maybe_emit_paper_trading_signal(
                    stock_symbol=stock.symbol,
                    stock_market=market,
                    stock_name=stock.name,
                    decision=str(sug.get("action") or ""),
                    confidence=float(sug.get("confidence") or 5.0),
                    signal_text=str(sug.get("signal") or ""),
                    reason=str(sug.get("reason") or ""),
                    current_price=result.raw_data.get("price_at_analysis"),
                    enabled=True,
                    db_session=db,
                )
        return True

    # ---- 私有方法 ----

    def _check_availability(self) -> tuple[bool, str]:
        """检测 tradingagents 是否可用。"""
        try:
            import tradingagents  # noqa: F401
            from tradingagents.graph.trading_graph import TradingAgentsGraph  # noqa: F401
        except ImportError as e:
            return False, (
                "tradingagents 未安装。运行 `pip install -r requirements.txt` "
                "(或单独 `pip install \"tradingagents @ git+https://github.com/TauricResearch/TradingAgents.git\"`)。"
                "公司代理下若失败,临时 `env -u HTTP_PROXY -u HTTPS_PROXY pip install -r requirements.txt`。"
                f"原始错误: {e}"
            )
        except Exception as e:
            return False, f"tradingagents 加载失败: {e}"
        return True, ""

    def _try_cache_hit(
        self,
        stock,
        market_revisions: dict[str, str] | None = None,
        report_language: str = "zh-CN",
    ) -> AnalysisResult | None:
        """同标的同日是否已分析过 → 返回缓存的 AnalysisResult。"""
        if self.cache_ttl_hours <= 0:
            return None
        market = stock.market.value
        if market_revisions is None:
            market_revisions = active_scope().revisions_for({market})
        if market_revisions is None:
            return None
        try:
            history = get_analysis(
                agent_name=self.name,
                stock_symbol=stock.symbol,
                stock_market=market,
                analysis_date=date.today(),
            )
        except Exception:
            return None
        if not history or not history.raw_data:
            return None
        if history.raw_data.get("asset_type", "stock") != stock.asset_type:
            return None
        # A result saved before the market was switched off and on again predates the current scope.
        if market_revisions != history.raw_data.get("market_revisions", {market: ""}):
            return None
        return AnalysisResult(
            agent_name=self.name,
            title=history.title or (
                f"[Deep analysis · cached] {stock.name} ({stock.symbol})"
                if report_language == "en-US"
                else f"【深度·缓存】{stock.name}({stock.symbol})"
            ),
            content=history.content,
            raw_data={**history.raw_data, "stock_market": market},
        )

    def _run_tradingagents_sync(
        self,
        *,
        ai_client,
        symbol: str,
        market: str,
        ta_config: dict,
        progress_handler,
        panwatch_data: dict,
        stock_metadata_context: str = "",
        portfolio: Any | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """在 worker 线程跑同步 TradingAgents 流程。

        步骤:
        1. 在模型客户端构造时传入本次运行的 API key
        2. patch_route_to_vendor 让 A 股请求路由到 PanWatch 数据
        3. TradingAgentsGraph.propagate 跑 3-5 分钟
        4. 返回 decision + final_state + cost_usd
        """
        # 关键依赖延迟 import,确保 _check_availability 失败时这里不被调用
        from tradingagents.graph.trading_graph import TradingAgentsGraph

        # 应用 LangChain 兼容性补丁:让小模型 (Qwen 7B 等) 返回的
        # tool_calls.args 字符串被自动转 dict。
        apply_compat_patches()

        # patch + 数据上下文,确保 TradingAgents 调 route_to_vendor 时拿到 PanWatch 数据
        trace_id_for_ctx = getattr(progress_handler, "trace_id", "") if progress_handler else ""
        with patch_route_to_vendor(), panwatch_data_context(
            panwatch_data,
            trace_id=trace_id_for_ctx,
            cancel_event=cancel_event,
        ):
            graph = _bounded_graph_class(TradingAgentsGraph, api_key=ai_client.api_key or "panwatch-local")(
                selected_analysts=ta_config["selected_analysts"],
                debug=False,
                config=ta_config,
                # callbacks 接受 langchain BaseCallbackHandler 列表;LLM 级别用
                callbacks=[progress_handler] if progress_handler else None,
            )

            # 注入 LangGraph 节点级 callbacks(propagator.get_graph_args 默认 callbacks=None,
            # 不会触发 on_chain_start/end → 进度条永远卡 pending)
            if progress_handler is not None:
                self._inject_graph_callbacks(graph, progress_handler)

            # 0.5.0 原生提供 instrument_context；标的元数据不应污染 past_context。
            portfolio_context = to_tradingagents_portfolio(portfolio, market=market)
            if portfolio_context is not None and portfolio_context.cash is None:
                stock_metadata_context += (
                    "\n\nPortfolio cash is unverified because one or more balances cannot be valued. "
                    "Do not infer buying power."
                )
            if stock_metadata_context:
                patch_instrument_context(graph, stock_metadata_context)

            date_str = datetime.now().strftime("%Y-%m-%d")
            final_state, decision = graph.propagate(
                symbol,
                date_str,
                portfolio=portfolio_context,
            )
            # Upstream includes settings in its disk log, but not propagate's state.
            final_state = {**dict(final_state or {}), "run_settings": graph.run_settings()}

        # Keep upstream cost metadata for legacy consumers, without fabricating
        # a charge from assumed tokens/model prices. The UI shows provider usage.
        cost_usd = self._extract_cost_from_graph(graph)

        return {
            "decision": str(decision or "REVIEW").upper(),
            "final_state": dict(final_state) if final_state else {},
            "cost_usd": float(cost_usd or 0.0),
            "token_usage": progress_handler.token_usage if progress_handler else None,
        }

    @staticmethod
    def _inject_graph_callbacks(graph, handler):
        """Monkey-patch graph.propagator.get_graph_args 让 LangGraph 节点级 callbacks 也注入。

        否则只有 on_llm_start/end 会触发,on_chain_start/end (节点切换) 不会,进度条卡死。
        """
        try:
            propagator = getattr(graph, "propagator", None)
            if propagator is None or not hasattr(propagator, "get_graph_args"):
                return
            original = propagator.get_graph_args

            def _patched(callbacks=None):
                cbs = list(callbacks or [])
                if handler not in cbs:
                    cbs.append(handler)
                return original(callbacks=cbs)

            propagator.get_graph_args = _patched  # type: ignore[method-assign]
        except Exception as e:
            logger.warning(f"[TA] 注入 LangGraph callbacks 失败: {e}")

    @staticmethod
    def _collect_toolkit_diagnostic(trace_id: str) -> dict:
        """查同 trace_id 的 ta_toolkit 日志,聚合成 {summary, recent}。"""
        from src.platform.persistence.database import SessionLocal
        from src.platform.persistence.models import LogEntry

        db = SessionLocal()
        try:
            rows = (
                db.query(LogEntry)
                .filter(LogEntry.trace_id == trace_id, LogEntry.event == "ta_toolkit")
                .order_by(LogEntry.id.asc())
                .all()
            )
        finally:
            db.close()

        summary = {"hit": 0, "miss": 0, "passthrough": 0, "fallthrough": 0, "error": 0}
        recent = []
        for r in rows:
            tags = r.tags or {}
            action = (tags.get("action") or "").lower()
            if action in summary:
                summary[action] += 1
            recent.append({
                "action": tags.get("action"),
                "method": tags.get("method"),
                "symbol": tags.get("symbol"),
                "chars": tags.get("chars"),
                "snippet": tags.get("snippet"),
                "source": tags.get("source"),
                "reason": tags.get("reason"),
            })
        return {"summary": summary, "recent": recent[-50:]}

    @staticmethod
    def _extract_cost_from_graph(graph) -> float:
        """尝试从 TradingAgentsGraph 实例提取累计成本。上游未必暴露字段,容错。"""
        for attr in ("total_cost", "total_cost_usd", "_total_cost"):
            v = getattr(graph, attr, None)
            if v is not None:
                try:
                    return float(v)
                except (TypeError, ValueError):
                    continue
        return 0.0
