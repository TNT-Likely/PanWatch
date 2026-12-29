from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func, text

from src.platform.persistence.database import Base


class AIService(Base):
    """AI 服务商（base_url + api_key）"""

    __tablename__ = "ai_services"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)  # "OpenAI", "智谱", "DeepSeek"
    base_url = Column(String, nullable=False)
    api_key = Column(String, default="")
    proxy_mode = Column(String, nullable=False, default="inherit", server_default="inherit")
    created_at = Column(DateTime, server_default=func.now())

    models = relationship(
        "AIModel", back_populates="service", cascade="all, delete-orphan"
    )


class AIModel(Base):
    """AI 模型（属于某个服务商）"""

    __tablename__ = "ai_models"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)  # 显示名，如 "GLM-4-Flash"
    service_id = Column(
        Integer, ForeignKey("ai_services.id", ondelete="CASCADE"), nullable=False
    )
    model = Column(String, nullable=False)  # 实际模型标识，如 "glm-4-flash"
    is_default = Column(Boolean, default=False)
    model_type = Column(String, nullable=False, default="chat", server_default="chat")
    thinking_mode = Column(String, nullable=False, default="default", server_default="default")
    thinking_protocol = Column(String, nullable=False, default="auto", server_default="auto")
    allow_failover = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    failover_priority = Column(Integer, nullable=False, default=100, server_default="100")
    request_timeout_seconds = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    service = relationship("AIService", back_populates="models")


class NotifyChannel(Base):
    __tablename__ = "notify_channels"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)
    type = Column(String, nullable=False)  # "telegram"
    config = Column(JSON, default={})  # {"bot_token": "...", "chat_id": "..."}
    enabled = Column(Boolean, default=True)
    is_default = Column(Boolean, default=False)
    created_at = Column(DateTime, server_default=func.now())


class Account(Base):
    """交易账户"""

    __tablename__ = "accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)  # 账户名称，如 "招商证券"、"华泰证券"
    available_funds = Column(Float, default=0)  # 可用资金
    cash_currency = Column(String(3), nullable=False, default="CNY", server_default="CNY")
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    positions = relationship(
        "Position", back_populates="account", cascade="all, delete-orphan"
    )


class Stock(Base):
    __tablename__ = "stocks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, nullable=False)
    name = Column(String, nullable=False)
    market = Column(String, nullable=False)  # CN / HK / US
    asset_type = Column(String, nullable=False, default="stock", server_default="stock")
    # 以下字段已废弃，持仓信息移至 Position 表
    cost_price = Column(Float, nullable=True)
    quantity = Column(Integer, nullable=True)
    invested_amount = Column(Float, nullable=True)
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    agents = relationship(
        "StockAgent", back_populates="stock", cascade="all, delete-orphan"
    )
    positions = relationship(
        "Position", back_populates="stock", cascade="all, delete-orphan"
    )


class Position(Base):
    """持仓记录（多账户多股票）"""

    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("account_id", "stock_id", name="uq_account_stock"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(
        Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    cost_price = Column(Float, nullable=False)  # 成本价
    quantity = Column(Float, nullable=False)  # 持仓数量（支持小于 1，最多 8 位小数）
    invested_amount = Column(Float, nullable=True)  # 投入资金（用于盘中监控）
    sort_order = Column(Integer, default=0)
    trading_style = Column(
        String, default="swing"
    )  # short: 短线, swing: 波段, long: 长线
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    account = relationship("Account", back_populates="positions")
    stock = relationship("Stock", back_populates="positions")


class SourceImportBinding(Base):
    __tablename__ = "source_import_bindings"

    key = Column(String(64), primary_key=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, unique=True)
    source = Column(String, nullable=False)
    as_of = Column(String, nullable=False)
    active = Column(Boolean, nullable=False, default=True)


class SourceImportPreview(Base):
    __tablename__ = "source_import_previews"

    id = Column(String, primary_key=True)
    owner = Column(String(64), nullable=False)
    expires_at = Column(Integer, nullable=False, index=True)
    plan = Column(JSON, nullable=False)
    result = Column(JSON(none_as_null=True), nullable=True)


class StockAgent(Base):
    """多对多: 每只股票可被多个 Agent 监控"""

    __tablename__ = "stock_agents"
    __table_args__ = (
        UniqueConstraint("stock_id", "agent_name", name="uq_stock_agent"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    agent_name = Column(String, nullable=False)
    schedule = Column(String, default="")
    ai_model_id = Column(
        Integer, ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True
    )
    notify_channel_ids = Column(JSON, default=[])
    created_at = Column(DateTime, server_default=func.now())

    stock = relationship("Stock", back_populates="agents")


class AgentConfig(Base):
    __tablename__ = "agent_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, unique=True, nullable=False)
    display_name = Column(String, nullable=False)
    description = Column(String, default="")
    kind = Column(String, default="workflow")  # workflow / capability
    visible = Column(Boolean, default=True)
    lifecycle_status = Column(String, default="active")  # active / deprecated
    replaced_by = Column(String, default="")
    display_order = Column(Integer, default=0)
    enabled = Column(Boolean, default=True)
    schedule = Column(String, default="")
    # 执行模式: batch=批量(多只股票一起分析发送) / single=单只(逐只分析发送，实时性高)
    execution_mode = Column(String, default="batch")
    ai_model_id = Column(
        Integer, ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True
    )
    notify_channel_ids = Column(JSON, default=[])
    config = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)
    status = Column(String, nullable=False)  # running / success / failed
    trace_id = Column(String, default="")
    trigger_source = Column(String, default="")  # schedule / manual / api
    notify_attempted = Column(Boolean, default=False)
    notify_sent = Column(Boolean, default=False)
    context_chars = Column(Integer, default=0)
    model_label = Column(String, default="")
    result = Column(String, default="")
    error = Column(String, default="")
    duration_ms = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())


class LogEntry(Base):
    __tablename__ = "log_entries"
    __table_args__ = (
        Index("ix_log_entries_time_id", "timestamp", "id"),
        Index("ix_log_entries_trace", "trace_id"),
        Index("ix_log_entries_agent_event", "agent_name", "event"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, nullable=False)
    level = Column(String, nullable=False)
    logger_name = Column(String, default="")
    message = Column(String, default="")
    trace_id = Column(String, default="")
    run_id = Column(String, default="")
    agent_name = Column(String, default="")
    event = Column(String, default="")
    tags = Column(JSON, default={})
    notify_status = Column(String, default="")
    notify_reason = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now())


class AppSettings(Base):
    __tablename__ = "app_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String, unique=True, nullable=False)
    value = Column(String, default="")
    description = Column(String, default="")


class DataSource(Base):
    """数据源配置（新闻、K线图、行情）"""

    __tablename__ = "data_sources"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)  # "雪球资讯"
    type = Column(
        String, nullable=False
    )  # "news" / "chart" / "quote" / "kline" / "capital_flow"
    provider = Column(String, nullable=False)  # "xueqiu" / "eastmoney" / "tencent"
    config = Column(JSON, default={})  # 配置参数
    enabled = Column(Boolean, default=True)
    priority = Column(Integer, default=0)  # 越小优先级越高
    supports_batch = Column(Boolean, default=False)  # 是否支持批量查询
    test_symbols = Column(JSON, default=[])  # 测试用股票代码列表
    created_at = Column(DateTime, server_default=func.now())


class NewsCache(Base):
    """新闻缓存（用于去重）"""

    __tablename__ = "news_cache"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_news_source_external"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    source = Column(String, nullable=False)  # "cls" / "eastmoney"
    external_id = Column(String, nullable=False)  # 来源侧 ID
    title = Column(String, nullable=False)
    content = Column(String, default="")
    publish_time = Column(DateTime, nullable=False)
    symbols = Column(JSON, default=[])  # 关联股票代码列表
    importance = Column(Integer, default=0)  # 0-3 重要性
    created_at = Column(DateTime, server_default=func.now())


class NotifyThrottle(Base):
    """通知节流记录（防止同一股票短时间内重复通知）"""

    __tablename__ = "notify_throttle"
    __table_args__ = (
        UniqueConstraint("agent_name", "stock_symbol", name="uq_agent_stock_throttle"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)
    stock_symbol = Column(String, nullable=False)
    last_notify_at = Column(DateTime, nullable=False)
    notify_count = Column(Integer, default=1)  # 当日通知次数


class AnalysisHistory(Base):
    """分析历史记录（盘后分析、盘前分析等）"""

    __tablename__ = "analysis_history"
    __table_args__ = (
        UniqueConstraint(
            "agent_name", "stock_symbol", "stock_market", "analysis_date", name="uq_agent_stock_market_date"
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)  # "daily_report" / "premarket_outlook"
    stock_symbol = Column(String, nullable=False)  # 股票代码，"*" 表示全部
    stock_market = Column(String, nullable=False, default="", server_default="")
    analysis_date = Column(String, nullable=False)  # 分析日期 "YYYY-MM-DD"
    title = Column(String, default="")  # 分析标题
    content = Column(String, nullable=False)  # AI 分析结果
    raw_data = Column(JSON, default={})  # 原始数据快照
    agent_kind_snapshot = Column(String, default="workflow")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StockContextSnapshot(Base):
    """按股票/日期保存结构化上下文快照（用于跨天记忆）"""

    __tablename__ = "stock_context_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "symbol",
            "market",
            "snapshot_date",
            "context_type",
            name="uq_stock_context_snapshot",
        ),
        Index(
            "ix_stock_context_symbol_date",
            "symbol",
            "market",
            "snapshot_date",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, nullable=False)
    market = Column(String, nullable=False)  # CN/HK/US
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    context_type = Column(String, nullable=False)  # premarket_outlook/daily_report/...
    payload = Column(JSON, default={})
    quality = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class NewsTopicSnapshot(Base):
    """新闻主题快照（按日期和窗口聚合）"""

    __tablename__ = "news_topic_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "window_days",
            name="uq_news_topic_snapshot_date_window",
        ),
        Index("ix_news_topic_snapshot_date", "snapshot_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    window_days = Column(Integer, nullable=False, default=7)
    symbols = Column(JSON, default=[])
    summary = Column(String, default="")
    topics = Column(JSON, default=[])
    sentiment = Column(String, default="neutral")
    coverage = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class AgentContextRun(Base):
    """每次 Agent 执行时使用的上下文摘要"""

    __tablename__ = "agent_context_runs"
    __table_args__ = (
        Index("ix_agent_context_agent_date", "agent_name", "analysis_date"),
        Index("ix_agent_context_stock_date", "stock_symbol", "analysis_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)
    stock_symbol = Column(String, nullable=False, default="*")
    analysis_date = Column(String, nullable=False)  # YYYY-MM-DD
    context_payload = Column(JSON, default={})
    quality = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class AgentPredictionOutcome(Base):
    """建议后验评估记录（用于回放与效果统计）"""

    __tablename__ = "agent_prediction_outcomes"
    __table_args__ = (
        Index(
            "ix_prediction_agent_stock_date",
            "agent_name",
            "stock_symbol",
            "prediction_date",
        ),
        Index("ix_prediction_status_horizon", "outcome_status", "horizon_days"),
        Index("ix_prediction_group_horizon", "prediction_group_id", "horizon_days"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String, nullable=False)
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    prediction_date = Column(String, nullable=False)  # YYYY-MM-DD
    horizon_days = Column(Integer, nullable=False, default=1)  # 1/5/10...
    # 同一次建议的各 horizon 共用 UUID；历史记录为空时由查询侧兼容聚合。
    prediction_group_id = Column(String, nullable=True)
    # 旧数据按自然日评估；新写入统一按实际 K 线交易日评估。
    horizon_unit = Column(String, nullable=False, default="trading_days")
    action = Column(String, nullable=False, default="watch")
    action_label = Column(String, nullable=False, default="观望")
    confidence = Column(Float, nullable=True)
    trigger_price = Column(Float, nullable=True)
    outcome_price = Column(Float, nullable=True)
    outcome_return_pct = Column(Float, nullable=True)
    outcome_status = Column(String, nullable=False, default="pending")
    meta = Column(JSON, default={})
    evaluated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class StockSuggestion(Base):
    """股票建议池 - 汇总各 Agent 建议"""

    __tablename__ = "stock_suggestions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, nullable=False, index=True)
    stock_market = Column(String, nullable=False, default="CN", index=True)
    stock_name = Column(String, default="")

    # 建议内容
    action = Column(
        String, nullable=False
    )  # buy/add/reduce/sell/hold/watch/alert/avoid
    action_label = Column(
        String, nullable=False
    )  # 中文标签：建仓/加仓/减仓/清仓/持有/观望
    signal = Column(String, default="")  # 信号描述
    reason = Column(String, default="")  # 建议理由

    # 来源追踪
    agent_name = Column(
        String, nullable=False
    )  # intraday_monitor/daily_report/premarket_outlook
    agent_label = Column(String, default="")  # 盘中监测/盘后日报/盘前分析

    # 上下文信息
    prompt_context = Column(String, default="")  # Prompt 上下文摘要
    ai_response = Column(String, default="")  # AI 原始响应

    # 元数据（输入快照/触发原因等）
    meta = Column(JSON, default={})

    # 时间信息
    created_at = Column(DateTime, server_default=func.now())
    expires_at = Column(DateTime, nullable=True)  # 建议过期时间

    # 索引：按市场+股票+时间快速查询
    __table_args__ = (
        Index(
            "ix_suggestion_market_symbol_time",
            "stock_market",
            "stock_symbol",
            "created_at",
        ),
        Index("ix_suggestion_market_expires", "stock_market", "expires_at"),
    )


class EntryCandidate(Base):
    """入场候选榜快照（按天去重，可追溯来源建议与证据）。"""

    __tablename__ = "entry_candidates"
    __table_args__ = (
        UniqueConstraint(
            "stock_symbol",
            "stock_market",
            "snapshot_date",
            name="uq_entry_candidate_stock_date",
        ),
        Index("ix_entry_candidate_score_date", "snapshot_date", "score"),
        Index("ix_entry_candidate_status_updated", "status", "updated_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    status = Column(String, default="active")  # active / inactive / invalidated
    score = Column(Float, nullable=False, default=0)
    confidence = Column(Float, nullable=True)
    action = Column(String, nullable=False, default="watch")
    action_label = Column(String, nullable=False, default="观望")
    signal = Column(String, default="")
    reason = Column(String, default="")
    candidate_source = Column(String, nullable=False, default="watchlist")  # watchlist / market_scan
    strategy_tags = Column(JSON, default=[])
    is_holding_snapshot = Column(Boolean, default=False)
    plan_quality = Column(Integer, default=0)  # 0-100
    entry_low = Column(Float, nullable=True)
    entry_high = Column(Float, nullable=True)
    stop_loss = Column(Float, nullable=True)
    target_price = Column(Float, nullable=True)
    invalidation = Column(String, default="")
    source_agent = Column(String, default="")
    source_suggestion_id = Column(Integer, nullable=True)
    source_trace_id = Column(String, default="")
    evidence = Column(JSON, default=[])
    plan = Column(JSON, default={})
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class MarketScanSnapshot(Base):
    """市场池候选快照（用于多源回退与覆盖诊断）。"""

    __tablename__ = "market_scan_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "stock_symbol",
            "stock_market",
            name="uq_market_scan_snapshot_symbol",
        ),
        Index("ix_market_scan_snapshot_day_market", "snapshot_date", "stock_market"),
        Index("ix_market_scan_snapshot_source", "snapshot_date", "source"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")
    source = Column(String, nullable=False, default="market_scan")
    score_seed = Column(Float, nullable=False, default=0.0)
    quote = Column(JSON, default={})
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())




class EntryCandidateOutcome(Base):
    """入场候选后验结果（自动评估）。"""

    __tablename__ = "entry_candidate_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id",
            "horizon_days",
            name="uq_entry_outcome_candidate_horizon",
        ),
        Index("ix_entry_outcome_status_horizon", "outcome_status", "horizon_days"),
        Index("ix_entry_outcome_symbol_day", "stock_market", "stock_symbol", "snapshot_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(Integer, ForeignKey("entry_candidates.id", ondelete="CASCADE"), nullable=False)
    snapshot_date = Column(String, nullable=False, default="")
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    candidate_source = Column(String, nullable=False, default="watchlist")
    strategy_tags = Column(JSON, default=[])
    horizon_days = Column(Integer, nullable=False, default=1)
    target_date = Column(String, nullable=False, default="")  # YYYY-MM-DD
    base_price = Column(Float, nullable=True)
    outcome_price = Column(Float, nullable=True)
    outcome_return_pct = Column(Float, nullable=True)
    hit_target = Column(Boolean, nullable=True)
    hit_stop = Column(Boolean, nullable=True)
    outcome_status = Column(String, nullable=False, default="pending")
    meta = Column(JSON, default={})
    evaluated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class StrategyCatalog(Base):
    """策略目录（可版本化、可启停、可调权重）。"""

    __tablename__ = "strategy_catalog"
    __table_args__ = (
        UniqueConstraint("code", name="uq_strategy_catalog_code"),
        Index("ix_strategy_catalog_enabled", "enabled"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String, nullable=False)
    name = Column(String, nullable=False)
    description = Column(String, default="")
    version = Column(String, nullable=False, default="v1")
    enabled = Column(Boolean, default=True)
    market_scope = Column(String, default="ALL")  # ALL/CN/HK/US
    risk_level = Column(String, default="medium")  # low/medium/high
    params = Column(JSON, default={})
    default_weight = Column(Float, nullable=False, default=1.0)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategySignalRun(Base):
    """策略信号执行快照（按日/股票/策略去重）。"""

    __tablename__ = "strategy_signal_runs"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "stock_symbol",
            "stock_market",
            "strategy_code",
            "source_candidate_id",
            name="uq_strategy_signal_daily_unique",
        ),
        Index("ix_strategy_signal_snapshot_rank", "snapshot_date", "rank_score"),
        Index("ix_strategy_signal_strategy_market", "strategy_code", "stock_market"),
        Index("ix_strategy_signal_status", "status", "updated_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")

    strategy_code = Column(String, nullable=False)
    strategy_name = Column(String, default="")
    strategy_version = Column(String, default="v1")
    risk_level = Column(String, default="medium")
    source_pool = Column(String, default="watchlist")  # watchlist/market_scan

    score = Column(Float, nullable=False, default=0)
    rank_score = Column(Float, nullable=False, default=0)
    confidence = Column(Float, nullable=True)
    status = Column(String, default="active")  # active/inactive/invalidated
    action = Column(String, default="watch")
    action_label = Column(String, default="观望")
    signal = Column(String, default="")
    reason = Column(String, default="")
    evidence = Column(JSON, default=[])
    holding_days = Column(Integer, default=3)

    entry_low = Column(Float, nullable=True)
    entry_high = Column(Float, nullable=True)
    stop_loss = Column(Float, nullable=True)
    target_price = Column(Float, nullable=True)
    invalidation = Column(String, default="")
    plan_quality = Column(Integer, default=0)

    source_agent = Column(String, default="")
    source_suggestion_id = Column(Integer, nullable=True)
    source_candidate_id = Column(Integer, nullable=True)
    trace_id = Column(String, default="")
    is_holding_snapshot = Column(Boolean, default=False)
    context_quality_score = Column(Float, nullable=True)
    payload = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategyOutcome(Base):
    """策略后验结果。"""

    __tablename__ = "strategy_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "signal_run_id",
            "horizon_days",
            name="uq_strategy_outcome_signal_horizon",
        ),
        Index("ix_strategy_outcome_strategy_horizon", "strategy_code", "horizon_days"),
        Index("ix_strategy_outcome_market_date", "stock_market", "target_date"),
        Index("ix_strategy_outcome_status", "outcome_status", "evaluated_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    signal_run_id = Column(
        Integer, ForeignKey("strategy_signal_runs.id", ondelete="CASCADE"), nullable=False
    )
    strategy_code = Column(String, nullable=False)
    snapshot_date = Column(String, nullable=False, default="")
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    source_pool = Column(String, default="watchlist")
    horizon_days = Column(Integer, nullable=False, default=1)
    target_date = Column(String, nullable=False, default="")  # YYYY-MM-DD
    base_price = Column(Float, nullable=True)
    outcome_price = Column(Float, nullable=True)
    outcome_return_pct = Column(Float, nullable=True)
    hit_target = Column(Boolean, nullable=True)
    hit_stop = Column(Boolean, nullable=True)
    outcome_status = Column(String, nullable=False, default="pending")
    meta = Column(JSON, default={})
    evaluated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class BacktestRun(Base):
    """一次可回看的策略历史回测。"""

    __tablename__ = "backtest_runs"
    __table_args__ = (
        Index("ix_backtest_runs_created", "created_at"),
        Index("ix_backtest_runs_status_created", "status", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    status = Column(String, nullable=False, default="queued")  # queued/running/succeeded/failed
    strategy_code = Column(String, nullable=False)
    strategy_version = Column(String, default="")
    market = Column(String, nullable=False, default="CN")
    start_date = Column(String, nullable=False)
    end_date = Column(String, nullable=False)
    config = Column(JSON, default={})
    input_snapshot = Column(JSON, default={})
    result = Column(JSON, default={})
    error_message = Column(Text, default="")
    created_at = Column(DateTime, server_default=func.now())
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class StrategyWeight(Base):
    """策略权重（当前生效值）。"""

    __tablename__ = "strategy_weights"
    __table_args__ = (
        UniqueConstraint(
            "strategy_code",
            "market",
            "regime",
            name="uq_strategy_weight_key",
        ),
        Index("ix_strategy_weight_effective", "effective_from"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    strategy_code = Column(String, nullable=False)
    market = Column(String, nullable=False, default="ALL")
    regime = Column(String, nullable=False, default="default")
    weight = Column(Float, nullable=False, default=1.0)
    reason = Column(String, default="")
    meta = Column(JSON, default={})
    effective_from = Column(DateTime, server_default=func.now())
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategyWeightHistory(Base):
    """策略调权历史。"""

    __tablename__ = "strategy_weight_history"
    __table_args__ = (
        Index("ix_strategy_weight_history_time", "created_at"),
        Index("ix_strategy_weight_history_strategy_market", "strategy_code", "market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    strategy_code = Column(String, nullable=False)
    market = Column(String, nullable=False, default="ALL")
    regime = Column(String, nullable=False, default="default")
    old_weight = Column(Float, nullable=False, default=1.0)
    new_weight = Column(Float, nullable=False, default=1.0)
    reason = Column(String, default="")
    window_days = Column(Integer, default=45)
    sample_size = Column(Integer, default=0)
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class FactorWeight(Base):
    """因子权重（当前生效值）——每因子 × 市场,由 IC/IR 自动标定 + 可手动覆盖。

    镜像 StrategyWeight,但作用于因子级(alpha/catalyst/quality/risk/crowd),
    让信号合成从「隐式权重=1 的黑盒」变成「外置可标定」。
    """

    __tablename__ = "factor_weights"
    __table_args__ = (
        UniqueConstraint("factor_code", "market", name="uq_factor_weight_key"),
        Index("ix_factor_weight_effective", "effective_from"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    factor_code = Column(String, nullable=False)
    market = Column(String, nullable=False, default="CN")  # CN/HK/US
    weight = Column(Float, nullable=False, default=1.0)
    is_pinned = Column(Boolean, nullable=False, default=False)  # 手动锁定,标定跳过
    auto_calibrate = Column(Boolean, nullable=False, default=True)  # 关掉则标定跳过
    reason = Column(String, default="")
    meta = Column(JSON, default={})
    effective_from = Column(DateTime, server_default=func.now())
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class FactorWeightHistory(Base):
    """因子调权历史(审计)。"""

    __tablename__ = "factor_weight_history"
    __table_args__ = (
        Index("ix_factor_weight_history_time", "created_at"),
        Index("ix_factor_weight_history_factor_market", "factor_code", "market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    factor_code = Column(String, nullable=False)
    market = Column(String, nullable=False, default="CN")
    old_weight = Column(Float, nullable=False, default=1.0)
    new_weight = Column(Float, nullable=False, default=1.0)
    ic = Column(Float, nullable=True)
    ir = Column(Float, nullable=True)
    sample_size = Column(Integer, default=0)
    reason = Column(String, default="")  # auto/manual/pinned_skip/auto_off/insufficient_samples
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class MarketRegimeSnapshot(Base):
    """市场状态快照（用于按市场动态调权与解释）。"""

    __tablename__ = "market_regime_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "market",
            name="uq_market_regime_day_market",
        ),
        Index("ix_market_regime_snapshot", "snapshot_date", "market"),
        Index("ix_market_regime_type", "regime"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    market = Column(String, nullable=False, default="CN")  # CN/HK/US
    regime = Column(String, nullable=False, default="neutral")  # bullish/neutral/bearish
    regime_score = Column(Float, nullable=False, default=0.0)  # [-1, 1]
    confidence = Column(Float, nullable=False, default=0.0)  # [0, 1]
    breadth_up_pct = Column(Float, nullable=True)
    avg_change_pct = Column(Float, nullable=True)
    volatility_pct = Column(Float, nullable=True)
    active_ratio = Column(Float, nullable=True)
    sample_size = Column(Integer, default=0)
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class StrategyFactorSnapshot(Base):
    """每条策略信号的因子分解快照。"""

    __tablename__ = "strategy_factor_snapshots"
    __table_args__ = (
        UniqueConstraint("signal_run_id", name="uq_strategy_factor_signal"),
        Index("ix_strategy_factor_snapshot_score", "snapshot_date", "final_score"),
        Index("ix_strategy_factor_strategy_market", "strategy_code", "stock_market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    signal_run_id = Column(
        Integer, ForeignKey("strategy_signal_runs.id", ondelete="CASCADE"), nullable=False
    )
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    strategy_code = Column(String, nullable=False)
    alpha_score = Column(Float, default=0.0)
    catalyst_score = Column(Float, default=0.0)
    quality_score = Column(Float, default=0.0)
    risk_penalty = Column(Float, default=0.0)
    crowd_penalty = Column(Float, default=0.0)
    source_bonus = Column(Float, default=0.0)
    regime_multiplier = Column(Float, default=1.0)
    final_score = Column(Float, nullable=False, default=0.0)
    factor_payload = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class PortfolioRiskSnapshot(Base):
    """按快照/市场聚合的组合风险画像。"""

    __tablename__ = "portfolio_risk_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_date",
            "market",
            name="uq_portfolio_risk_day_market",
        ),
        Index("ix_portfolio_risk_snapshot", "snapshot_date", "market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_date = Column(String, nullable=False)  # YYYY-MM-DD
    market = Column(String, nullable=False, default="CN")
    total_signals = Column(Integer, default=0)
    active_signals = Column(Integer, default=0)
    held_signals = Column(Integer, default=0)
    unheld_signals = Column(Integer, default=0)
    high_risk_ratio = Column(Float, nullable=True)
    concentration_top5 = Column(Float, nullable=True)
    avg_rank_score = Column(Float, nullable=True)
    risk_level = Column(String, default="medium")  # low/medium/high
    meta = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())




class PriceAlertRule(Base):
    """价格提醒规则"""

    __tablename__ = "price_alert_rules"
    __table_args__ = (
        Index("ix_price_alert_enabled", "enabled"),
        Index("ix_price_alert_stock_enabled", "stock_id", "enabled"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    name = Column(String, nullable=False, default="")
    enabled = Column(Boolean, default=True)
    condition_group = Column(JSON, default={})
    market_hours_mode = Column(String, default="trading_only")  # always/trading_only
    cooldown_minutes = Column(Integer, default=30)
    max_triggers_per_day = Column(Integer, default=3)
    repeat_mode = Column(String, default="repeat")  # once/repeat
    expire_at = Column(DateTime, nullable=True)
    notify_channel_ids = Column(JSON, default=[])
    mobile_request_id = Column(String, nullable=True, unique=True, index=True)
    last_trigger_at = Column(DateTime, nullable=True)
    last_trigger_price = Column(Float, nullable=True)
    trigger_count_today = Column(Integer, default=0)
    trigger_date = Column(String, default="")  # YYYY-MM-DD
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    stock = relationship("Stock")


class PriceAlertHit(Base):
    """价格提醒命中记录"""

    __tablename__ = "price_alert_hits"
    __table_args__ = (
        Index("ix_price_alert_hits_rule_time", "rule_id", "trigger_time"),
        UniqueConstraint(
            "rule_id",
            "trigger_bucket",
            name="uq_price_alert_rule_bucket",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_id = Column(
        Integer, ForeignKey("price_alert_rules.id", ondelete="CASCADE"), nullable=False
    )
    stock_id = Column(
        Integer, ForeignKey("stocks.id", ondelete="CASCADE"), nullable=False
    )
    trigger_time = Column(DateTime, server_default=func.now(), nullable=False)
    trigger_bucket = Column(String, nullable=False, default="")  # YYYYMMDDHHMM
    trigger_snapshot = Column(JSON, default={})
    notify_success = Column(Boolean, default=False)
    notify_error = Column(String, default="")
    created_at = Column(DateTime, server_default=func.now())

    rule = relationship("PriceAlertRule")
    stock = relationship("Stock")


class PriceAlertHealth(Base):
    """Latest durable check per rule; gated scans are not successful checks."""
    __tablename__ = "price_alert_health"
    rule_id = Column(Integer, ForeignKey("price_alert_rules.id", ondelete="CASCADE"), primary_key=True)
    last_checked_at = Column(DateTime, nullable=True)
    last_success_at = Column(DateTime, nullable=True)
    next_scan_at = Column(DateTime, nullable=True)
    status = Column(String, nullable=False, default="never_checked")
    consecutive_failures = Column(Integer, nullable=False, default=0)


class PriceAlertScanHealth(Base):
    __tablename__ = "price_alert_scan_health"
    id = Column(Integer, primary_key=True)  # singleton
    last_started_at = Column(DateTime, nullable=True)
    last_completed_at = Column(DateTime, nullable=True)
    next_scan_at = Column(DateTime, nullable=True)
    status = Column(String, nullable=False, default="never_checked")


class PriceAlertDelivery(Base):
    """Transactional outbox, one immutable destination identity per hit."""
    __tablename__ = "price_alert_deliveries"
    __table_args__ = (
        UniqueConstraint("hit_id", "channel_key", name="uq_price_alert_delivery_channel"),
        Index("ix_price_alert_delivery_due", "status", "next_attempt_at", "lease_until"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    hit_id = Column(Integer, ForeignKey("price_alert_hits.id", ondelete="CASCADE"), nullable=False)
    channel_key = Column(String, nullable=False)
    channel_id = Column(Integer, nullable=True)  # logical reference; deleted channels remain visible
    mobile_push_route_id = Column(String, nullable=True, index=True)
    event_id = Column(String, nullable=False, unique=True)
    title = Column(Text, nullable=False)
    content = Column(Text, nullable=False)
    status = Column(String, nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=5)
    next_attempt_at = Column(DateTime, nullable=True)
    lease_until = Column(DateTime, nullable=True)
    lease_token = Column(String, nullable=False, default="")
    error_code = Column(String, nullable=False, default="")
    delivered_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class PaperTradingAccount(Base):
    """模拟盘账户（单例）"""

    __tablename__ = "paper_trading_account"

    id = Column(Integer, primary_key=True, autoincrement=True)
    initial_capital = Column(Float, nullable=False, default=1000000.0)
    current_capital = Column(Float, nullable=False, default=1000000.0)
    total_pnl = Column(Float, nullable=False, default=0.0)
    total_trades = Column(Integer, nullable=False, default=0)
    winning_trades = Column(Integer, nullable=False, default=0)
    max_drawdown_pct = Column(Float, nullable=False, default=0.0)
    peak_capital = Column(Float, nullable=False, default=1000000.0)
    enabled = Column(Boolean, default=True)
    excluded_markets = Column(JSON, default=[])  # 排除的市场，如 ["US"]（兼容旧字段，由 market_allocations 派生）
    # 各市场投资比例 {"CN":0.5,"HK":0.3,"US":0.2}，比例 0~1、合计 ≤ 1；比例 0 表示不投入该市场
    market_allocations = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class PaperTradingPosition(Base):
    """模拟盘持仓"""

    __tablename__ = "paper_trading_positions"
    __table_args__ = (
        Index("ix_paper_pos_status", "status"),
        Index("ix_paper_pos_symbol_market", "stock_symbol", "stock_market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")
    quantity = Column(Integer, nullable=False, default=100)
    entry_price = Column(Float, nullable=False)
    stop_loss = Column(Float, nullable=True)
    target_price = Column(Float, nullable=True)
    current_price = Column(Float, nullable=True)
    highest_price = Column(Float, nullable=True)  # 持仓期最高价(移动止损用)
    unrealized_pnl = Column(Float, nullable=False, default=0.0)
    status = Column(String, nullable=False, default="open")  # open/closed
    signal_run_id = Column(Integer, nullable=True)
    signal_snapshot_date = Column(String, default="")
    signal_action = Column(String, default="")
    strategy_code = Column(String, default="")
    opened_at = Column(DateTime, server_default=func.now())
    settlement_date = Column(Date, nullable=True)
    closed_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class PaperTradingTrade(Base):
    """模拟盘已平仓记录"""

    __tablename__ = "paper_trading_trades"
    __table_args__ = (
        Index("ix_paper_trade_closed", "closed_at"),
        Index("ix_paper_trade_symbol", "stock_symbol", "stock_market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, nullable=False)
    stock_market = Column(String, nullable=False, default="CN")
    stock_name = Column(String, default="")
    quantity = Column(Integer, nullable=False, default=100)
    entry_price = Column(Float, nullable=False)
    exit_price = Column(Float, nullable=False)
    pnl = Column(Float, nullable=False, default=0.0)
    pnl_pct = Column(Float, nullable=False, default=0.0)
    exit_reason = Column(String, nullable=False, default="")  # stop_loss/target_price/signal_reversal/manual
    signal_run_id = Column(Integer, nullable=True)
    signal_snapshot_date = Column(String, default="")
    strategy_code = Column(String, default="")
    holding_days = Column(Integer, default=0)
    opened_at = Column(DateTime, nullable=True)
    closed_at = Column(DateTime, server_default=func.now())
    meta = Column(JSON, default={})


class PaperTradingSettlement(Base):
    """Outstanding net sale proceeds; cash is already recognized at execution."""

    __tablename__ = "paper_trading_settlements"
    __table_args__ = (Index("ix_paper_settlement_status_market", "status", "stock_market"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_id = Column(Integer, ForeignKey("paper_trading_trades.id"), nullable=False, unique=True)
    stock_market = Column(String, nullable=False)
    amount = Column(Float, nullable=False)
    remaining_amount = Column(Float, nullable=False)
    traded_at = Column(DateTime, nullable=False)
    settlement_date = Column(Date, nullable=True)
    status = Column(String, nullable=False, default="pending")
    settled_at = Column(DateTime, nullable=True)


class ChatConversation(Base):
    """AI 对话会话"""

    __tablename__ = "chat_conversations"
    __table_args__ = (
        Index("ix_chat_conv_updated", "updated_at"),
        Index("ix_chat_conv_stock", "stock_symbol", "stock_market"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String, default="")
    title_source = Column(String, nullable=False, default="provisional", server_default="legacy")
    stock_symbol = Column(String, nullable=True)
    stock_market = Column(String, nullable=True)
    ai_model_id = Column(Integer, nullable=True)
    initial_context = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class ChatMessage(Base):
    """AI 对话消息"""

    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("ix_chat_msg_conv", "conversation_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, nullable=False)
    role = Column(String, nullable=False, default="user")  # user/assistant/system
    content = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, server_default=func.now())


class AssistantContextSnapshot(Base):
    """The latest provider-neutral summary used to build assistant context."""

    __tablename__ = "assistant_context_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "version", name="ux_assistant_context_snapshot_version"
        ),
        Index(
            "ix_assistant_context_snapshot_conversation_created",
            "conversation_id",
            "created_at",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, nullable=False)
    version = Column(Integer, nullable=False)
    mode = Column(String, nullable=False, default="balanced")
    summary = Column(JSON, nullable=False, default={})
    covered_until_message_id = Column(Integer, nullable=True)
    source_message_count = Column(Integer, nullable=False, default=0)
    usage_before = Column(JSON, nullable=False, default={})
    usage_after = Column(JSON, nullable=False, default={})
    created_at = Column(DateTime, server_default=func.now())


class AssistantContextExport(Base):
    """Snapshot and resumable progress of a background Markdown export."""

    __tablename__ = 'assistant_context_exports'
    __table_args__ = (
        UniqueConstraint('conversation_id', 'fingerprint', name='uq_assistant_export_source'),
        Index('ix_assistant_export_status', 'status', 'created_at'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, ForeignKey('chat_conversations.id', ondelete='CASCADE'), nullable=False)
    fingerprint = Column(String, nullable=False)
    language = Column(String, nullable=False)
    status = Column(String, nullable=False, default='queued')
    source = Column(Text, nullable=False)
    snapshot = Column(JSON, nullable=False)
    context_budget = Column(Integer, nullable=False)
    processed_chars = Column(Integer, nullable=False, default=0)
    completed_parts = Column(Integer, nullable=False, default=0)
    summary = Column(JSON, nullable=True)
    result = Column(JSON, nullable=True)
    error_code = Column(String, nullable=True)
    lease_token = Column(String, nullable=False, default='')
    attempt = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class AssistantTaskRun(Base):
    """Durable execution snapshot for an interactive assistant request."""

    __tablename__ = "assistant_task_runs"
    __table_args__ = (
        Index("ix_assistant_task_run_conversation_created", "conversation_id", "created_at"),
        Index("ix_assistant_task_run_status_created", "status", "created_at"),
        Index("ix_assistant_task_run_final_message", "final_message_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, nullable=False)
    user_message_id = Column(Integer, nullable=True)
    final_message_id = Column(Integer, nullable=True)
    status = Column(String, nullable=False, default="pending")
    context = Column(JSON, default={})
    checkpoint = Column(JSON, nullable=True)
    state_version = Column(Integer, nullable=False, default=0)
    current_step = Column(Integer, nullable=False, default=0)
    last_event_id = Column(String, nullable=False, default="")
    checkpoint_id = Column(String, nullable=False, default="")
    cancel_requested = Column(Boolean, nullable=False, default=False)
    retry_count = Column(Integer, nullable=False, default=0)
    error_code = Column(String, nullable=True)
    model = Column(String, nullable=True)
    usage_source = Column(String, nullable=False, default="unknown")
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    cached_input_tokens = Column(Integer, nullable=False, default=0)
    reasoning_output_tokens = Column(Integer, nullable=False, default=0)
    result_schema_version = Column(Integer, nullable=False, default=1)
    result_data = Column(JSON, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class AssistantTaskEvent(Base):
    """Append-only facts used to replay a durable assistant task."""

    __tablename__ = "assistant_task_events"
    __table_args__ = (
        UniqueConstraint("task_run_id", "sequence", name="ux_assistant_task_event_sequence"),
        UniqueConstraint("event_id", name="ux_assistant_task_event_id"),
        Index("ix_assistant_task_event_run_sequence", "task_run_id", "sequence"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    sequence = Column(Integer, nullable=False)
    event_id = Column(String, nullable=False)
    run_id = Column(String, nullable=True)
    event_type = Column(String, nullable=False)
    status = Column(String, nullable=True)
    step_index = Column(Integer, nullable=True)
    data = Column(JSON, default={})
    occurred_at = Column(DateTime, server_default=func.now())


class NotificationEvent(Base):
    """Source event identity and minimal presentation data, shared by all inboxes."""

    __tablename__ = "notification_events"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="ux_notification_event_dedupe"),
        Index("ix_notification_event_source", "source", "id"),
        Index("ix_notification_event_subject", "subject_kind", "subject_id"),
        Index("ix_notification_event_group", "group_key", "resolved_at"),
        {"sqlite_autoincrement": True},
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    schema_version = Column(Integer, nullable=False, default=1)
    source = Column(String, nullable=False)
    event_type = Column(String, nullable=False)
    severity = Column(String, nullable=False, default="info")
    attention = Column(String, nullable=False, default="informational")
    dedupe_key = Column(String, nullable=False)
    group_key = Column(String, nullable=False, default="")
    subject_kind = Column(String, nullable=False)
    subject_id = Column(String, nullable=False)
    correlation_id = Column(String, nullable=False, default="")
    template_key = Column(String, nullable=False)
    template_params = Column(JSON, nullable=False, default=dict)
    display_snapshot = Column(JSON, nullable=False, default=dict)
    actions = Column(JSON, nullable=False, default=list)
    toast_eligible = Column(Boolean, nullable=False, default=True)
    occurred_at = Column(DateTime, nullable=False, server_default=func.now())
    resolved_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)


class NotificationReceipt(Base):
    __tablename__ = "notification_receipts"
    __table_args__ = (
        UniqueConstraint("notification_id", "recipient_key", name="ux_notification_receipt_recipient"),
        Index("ix_notification_receipt_inbox", "recipient_key", "archived_at", "read_at", "notification_id"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    notification_id = Column(Integer, ForeignKey("notification_events.id", ondelete="CASCADE"), nullable=False)
    recipient_key = Column(String, nullable=False)
    read_at = Column(DateTime, nullable=True)
    archived_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class AssistantTaskNotification(Base):
    """Transactional in-app attention records for durable assistant tasks."""

    __tablename__ = "assistant_task_notifications"
    __table_args__ = (
        UniqueConstraint("task_run_id", "event_sequence", name="ux_assistant_notification_event"),
        Index("ix_assistant_notification_inbox", "resolved_at", "read_at", "id"),
        Index("ix_assistant_notification_task", "task_run_id"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    event_sequence = Column(Integer, nullable=False)
    kind = Column(String, nullable=False)
    read_at = Column(DateTime, nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class AssistantTaskStep(Base):
    """A planned or executed step in an assistant task."""

    __tablename__ = "assistant_task_steps"
    __table_args__ = (Index("ix_assistant_task_step_run_order", "task_run_id", "step_index"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    step_index = Column(Integer, nullable=False)
    title = Column(String, nullable=False, default="")
    status = Column(String, nullable=False, default="pending")
    detail = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AssistantToolInvocation(Base):
    """One safe tool call, retained after the live event stream expires."""

    __tablename__ = "assistant_tool_invocations"
    __table_args__ = (Index("ix_assistant_tool_invocation_run", "task_run_id", "created_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    call_id = Column(String, nullable=False)
    tool_name = Column(String, nullable=False)
    risk = Column(String, nullable=False, default="read")
    arguments = Column(JSON, default={})
    status = Column(String, nullable=False, default="started")
    summary = Column(Text, nullable=False, default="")
    source_data = Column(JSON, default=[])
    result_data = Column(JSON, default={})
    observed_at = Column(DateTime, nullable=True)
    duration_ms = Column(Integer, nullable=False, default=0)
    attempt_count = Column(Integer, nullable=False, default=1)
    error_code = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    completed_at = Column(DateTime, nullable=True)


class AssistantToolApproval(Base):
    """One human decision required before an agent tool call can execute."""

    __tablename__ = "assistant_tool_approvals"
    __table_args__ = (
        UniqueConstraint("task_run_id", "call_id", name="ux_assistant_approval_run_call"),
        Index("ix_assistant_approval_run_status", "task_run_id", "status"),
        Index("ix_assistant_approval_pending_expiry", "status", "expires_at"),
    )

    id = Column(String, primary_key=True)
    task_run_id = Column(Integer, nullable=False)
    call_id = Column(String, nullable=False)
    tool_name = Column(String, nullable=False)
    risk = Column(String, nullable=False)
    arguments = Column(JSON, default={})
    presentation = Column(JSON, default={})
    status = Column(String, nullable=False, default="pending")
    expires_at = Column(DateTime, nullable=False)
    decided_at = Column(DateTime, nullable=True)
    decided_by = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class AssistantToolPermission(Base):
    """A local principal's durable preference for a tool or risk category."""

    __tablename__ = "assistant_tool_permissions"
    __table_args__ = (
        UniqueConstraint(
            "principal_scope",
            "selector_kind",
            "selector_value",
            name="ux_assistant_permission_selector",
        ),
        Index("ix_assistant_permission_principal", "principal_scope"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    principal_scope = Column(String, nullable=False, default="local")
    selector_kind = Column(String, nullable=False)  # tool | risk
    selector_value = Column(String, nullable=False)
    mode = Column(String, nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AssistantArtifact(Base):
    """A durable user-visible output generated by an assistant task."""

    __tablename__ = "assistant_artifacts"
    __table_args__ = (Index("ix_assistant_artifact_run", "task_run_id", "created_at"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_run_id = Column(Integer, nullable=False)
    kind = Column(String, nullable=False)
    title = Column(String, nullable=False, default="")
    content = Column(Text, nullable=False, default="")
    payload = Column(JSON, default={})
    created_at = Column(DateTime, server_default=func.now())


class MobileInstallation(Base):
    __tablename__ = "mobile_installations"

    id = Column(Integer, primary_key=True)
    instance_id = Column(String, nullable=False)


class MobilePairing(Base):
    __tablename__ = "mobile_pairings"

    id = Column(String, primary_key=True)
    origin = Column(String, nullable=False)
    challenge_hash = Column(String, nullable=False)
    claim_hash = Column(String, nullable=True)
    verification_code = Column(String, nullable=True)
    device_name = Column(String, nullable=True)
    platform = Column(String, nullable=True)
    status = Column(String, nullable=False)
    expires_at = Column(Integer, nullable=False, index=True)
    renewable = Column(Boolean, nullable=False, default=False, server_default="0")
    manage_alerts = Column(Boolean, nullable=False, default=False, server_default="0")
    read_diagnostics = Column(Boolean, nullable=False, default=False, server_default="0")
    manage_watchlist = Column(Boolean, nullable=False, default=False, server_default="0")


class MobileDevice(Base):
    __tablename__ = "mobile_devices"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    platform = Column(String, nullable=False)
    token_hash = Column(String, nullable=False, unique=True)
    scope = Column(String, nullable=False)
    created_at = Column(Integer, nullable=False)
    expires_at = Column(Integer, nullable=False)
    revoked_at = Column(Integer, nullable=True)
    origin = Column(String, nullable=True)
    access_expires_at = Column(Integer, nullable=True)
    refresh_token_hash = Column(String, nullable=True, unique=True, index=True)
    previous_refresh_hash = Column(String, nullable=True, index=True)
    refresh_request_hash = Column(String, nullable=True)
    refresh_replay_until = Column(Integer, nullable=True)


class MobileFactTask(Base):
    __tablename__ = "mobile_fact_tasks"
    __table_args__ = (
        Index("ix_mobile_fact_tasks_device_date", "device_id", "created_on", "created_at"),
    )

    id = Column(String, primary_key=True)
    device_id = Column(String, ForeignKey("mobile_devices.id", ondelete="CASCADE"), nullable=False)
    phase = Column(String, nullable=False)
    market = Column(String, nullable=True)
    symbol = Column(String, nullable=True)
    state = Column(String, nullable=False)
    created_at = Column(Integer, nullable=False)
    created_on = Column(Date, nullable=False)
    finished_at = Column(Integer, nullable=True)
    lease_token = Column(String, nullable=True)
    lease_until = Column(Integer, nullable=True)
    result = Column(JSON, nullable=True)


class MobileAssistantConversation(Base):
    __tablename__ = "mobile_assistant_conversations"
    __table_args__ = (Index("ix_mobile_assistant_device_updated", "device_id", "updated_at"),)

    id = Column(String, primary_key=True)
    device_id = Column(String, ForeignKey("mobile_devices.id", ondelete="CASCADE"), nullable=False)
    title = Column(String, nullable=False)
    context = Column(JSON, nullable=True)
    updated_at = Column(Integer, nullable=False)


class MobileAssistantTurn(Base):
    __tablename__ = "mobile_assistant_turns"
    __table_args__ = (
        UniqueConstraint("conversation_id", "ordinal"),
        Index("uq_mobile_assistant_running", "conversation_id", unique=True, sqlite_where=text("state = 'running'")),
    )

    id = Column(String, primary_key=True)
    conversation_id = Column(String, ForeignKey("mobile_assistant_conversations.id", ondelete="CASCADE"), nullable=False)
    ordinal = Column(Integer, nullable=False)
    text = Column(Text, nullable=False)
    locale = Column(String, nullable=False)
    answer = Column(Text, nullable=False, default="")
    sources = Column(JSON, nullable=False, default=list)
    state = Column(String, nullable=False)
    created_at = Column(Integer, nullable=False)
    attempt = Column(String, nullable=True)
    deadline = Column(Integer, nullable=True)


class MobileAssistantApproval(Base):
    __tablename__ = "mobile_assistant_approvals"

    id = Column(String, primary_key=True)
    turn_id = Column(String, ForeignKey("mobile_assistant_turns.id", ondelete="CASCADE"), nullable=False, unique=True)
    stock_id = Column(Integer, nullable=False)
    market = Column(String, nullable=False)
    symbol = Column(String, nullable=False)
    name = Column(String, nullable=False)
    comparison = Column(String, nullable=False)
    price = Column(Float, nullable=False)
    state = Column(String, nullable=False)
    expires_at = Column(Integer, nullable=False)
    rule_id = Column(Integer, nullable=True)


class MobilePushRoute(Base):
    __tablename__ = "mobile_push_routes"
    __table_args__ = (
        Index("uq_mobile_push_active_device", "device_id", unique=True, sqlite_where=text("retired_at IS NULL")),
    )

    id = Column(String, primary_key=True)
    device_id = Column(String, ForeignKey("mobile_devices.id"), nullable=False)
    instance_id = Column(String, nullable=False)
    gateway_route_id = Column(String, nullable=True)
    submit_token = Column(String, nullable=True)
    retired_at = Column(Integer, nullable=True)
    withdraw_after = Column(Integer, nullable=True, index=True)
    withdraw_attempts = Column(Integer, nullable=False, default=0)
    test_minute = Column(Integer, nullable=True)


class PersonalAccessToken(Base):
    """个人访问令牌(PAT)—— MCP 端点专用的独立长期凭据。

    与登录 JWT 分流:JWT 是单用户会话态(30 天、不可吊销、无 scope),不适合作为
    分发给外部 MCP client 的长期凭据;PAT 可独立吊销/审计、天然只读 scope。
    库里只存 sha256(token_hash),明文仅创建时返回一次。单用户应用,不设 user_id。
    """

    __tablename__ = "personal_access_tokens"
    __table_args__ = (
        Index("ix_pat_revoked", "revoked_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False, default="")  # 用户可读的用途备注
    token_hash = Column(String(128), nullable=False, unique=True, index=True)
    prefix = Column(String(32), nullable=False, default="")  # 明文前缀,列表展示用
    scopes_json = Column(Text, nullable=False, default="[]")  # JSON: ["mcp:read"]
    expires_at = Column(DateTime, nullable=True)  # None = 永不过期
    last_used_at = Column(DateTime, nullable=True)
    last_used_ip = Column(String, nullable=True)
    revoked_at = Column(DateTime, nullable=True)  # 非空即已吊销
    created_at = Column(DateTime, server_default=func.now())


class MCPCallLog(Base):
    """每次 MCP tool 调用的审计记录(只存元数据,不存参数/结果明文)。"""

    __tablename__ = "mcp_call_logs"
    __table_args__ = (
        Index("ix_mcp_log_tool", "tool_name"),
        Index("ix_mcp_log_called", "called_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    pat_id = Column(Integer, nullable=True)  # 软引用,PAT 删除后仍保留历史
    pat_prefix = Column(String, nullable=True)
    tool_name = Column(String, nullable=False, default="")
    status = Column(String, nullable=False, default="ok")  # ok / error
    error_message = Column(Text, nullable=True)
    args_summary = Column(Text, nullable=True)  # 脱敏摘要,截断
    duration_ms = Column(Integer, default=0)
    client_ip = Column(String, nullable=True)
    called_at = Column(DateTime, server_default=func.now())
