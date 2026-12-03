"""PanWatch MCP tools for agents."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from src.modules.administration.mcp_common import (
    McpToolError,
    _clip,
    _fmt,
    _id_list,
    _ok,
    _opt_str,
    _tz_name,
    bounded_int,
    parse_bool,
    positive_int,
    tool,
)
from src.platform.persistence.models import (
    AIModel,
    AgentConfig,
    AgentRun,
    NotifyChannel,
    StockAgent,
)


def _scheduler_agent_names() -> set[str] | None:
    runtime = sys.modules.get("server")
    agents = getattr(getattr(runtime, "scheduler", None), "agents", None)
    return set(agents) if isinstance(agents, dict) else None


def _run_payload(run: AgentRun, *, result_chars: int = 0) -> dict:
    payload = {
        "id": run.id,
        "agent_name": run.agent_name,
        "trace_id": run.trace_id or "",
        "trigger_source": run.trigger_source or "",
        "status": run.status or "",
        "created_at": _fmt(run.created_at),
        "duration_ms": run.duration_ms or 0,
        "error": "Agent 运行失败" if run.error else "",
        "notify_attempted": bool(run.notify_attempted),
        "notify_sent": bool(run.notify_sent),
        "model_label": run.model_label or "",
    }
    if result_chars:
        payload["result"] = _clip(run.result, result_chars)
        payload["result_truncated"] = len(run.result or "") > result_chars
    return payload


def _agent_payload(db: Session, agent: AgentConfig, *, registered: set[str] | None, channels: dict[int, NotifyChannel], models: dict[int, AIModel]) -> dict:
    from src.modules.automation.agent_catalog import AGENT_KIND_WORKFLOW, infer_agent_kind
    from src.modules.automation.scheduling_policy import schedule_phase, schedule_plans
    from src.platform.scheduling.schedule_parser import preview_schedule

    tz = _tz_name()
    kind = (agent.kind or "").strip() or infer_agent_kind(agent.name)
    bindings = db.query(StockAgent).filter(StockAgent.agent_name == agent.name).all()
    warnings: list[str] = []

    next_runs: list[str] = []
    if agent.enabled:
        try:
            now = datetime.now(ZoneInfo(tz))
            runs = []
            for plan in schedule_plans(db, agent):
                runs.extend(preview_schedule(plan.schedule, count=3, timezone=tz, start=now, markets=plan.markets, phase=schedule_phase(agent.name)))
            next_runs = [r.isoformat() for r in sorted(set(runs))[:3]]
        except Exception:  # noqa: BLE001
            warnings.append("调度表达式无法预览")

    ids = [int(i) for i in (agent.notify_channel_ids or [])]
    bound = [
        {"id": i, "name": channels[i].name, "type": channels[i].type, "enabled": bool(channels[i].enabled)}
        if i in channels
        else {"id": i, "missing": True}
        for i in ids
    ]
    if ids:
        effective = [c for c in bound if c.get("enabled")]
        source = "agent"
        if not effective:
            warnings.append("绑定的渠道都已停用或已删除，正式推送不会发出（不会回退到默认渠道）。")
    else:
        effective = [
            {"id": c.id, "name": c.name, "type": c.type, "enabled": True}
            for c in channels.values()
            if c.is_default and c.enabled
        ]
        source = "default"
        if not effective:
            warnings.append("没有绑定渠道，也没有启用中的默认渠道，正式推送不会发出。")

    model = models.get(agent.ai_model_id) if agent.ai_model_id else None
    default_model = next((m for m in models.values() if m.is_default), None)
    if agent.ai_model_id and model is None:
        warnings.append("绑定的 AI 模型已不存在。")
    if model is None and default_model is None and not models:
        warnings.append("没有可用的 AI 模型。")

    if agent.enabled and kind == AGENT_KIND_WORKFLOW and not bindings:
        warnings.append("已启用但没有绑定任何自选股，调度和手动触发都不会分析，请在网页 Agent 页绑定股票。")
    scheduled = None
    if registered is not None:
        scheduled = agent.name in registered
        if agent.enabled and kind == AGENT_KIND_WORKFLOW and not scheduled and agent.schedule:
            warnings.append("已启用但未注册到调度器。")

    last = (
        db.query(AgentRun)
        .filter(AgentRun.agent_name == agent.name)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .first()
    )
    return {
        "id": agent.id,
        "name": agent.name,
        "display_name": agent.display_name,
        "description": agent.description or "",
        "kind": kind,
        "enabled": bool(agent.enabled),
        "schedule": agent.schedule or "",
        "timezone": tz,
        "execution_mode": agent.execution_mode or "batch",
        "next_runs": next_runs,
        "scheduler_registered": scheduled,
        "ai_model": (
            {"id": model.id, "name": model.name, "source": "agent"}
            if model
            else ({"id": default_model.id, "name": default_model.name, "source": "default"} if default_model else None)
        ),
        "notify_channel_ids": ids,
        "notify_channels": bound,
        "effective_notify_channels": effective,
        "notify_source": source,
        "bound_stock_count": len(bindings),
        "stock_level_channel_overrides": sum(1 for b in bindings if b.notify_channel_ids),
        "last_run": _run_payload(last) if last else None,
        "warnings": warnings,
    }


def list_agents(db: Session, args: dict) -> dict:
    from src.modules.automation.agent_catalog import AGENT_KIND_WORKFLOW

    include_internal = parse_bool(args.get("include_internal"), False)
    query = db.query(AgentConfig)
    if not include_internal:
        query = query.filter(AgentConfig.kind == AGENT_KIND_WORKFLOW, AgentConfig.visible == True)  # noqa: E712
    agents = query.order_by(AgentConfig.display_order.asc(), AgentConfig.name.asc()).all()
    channels = {c.id: c for c in db.query(NotifyChannel).all()}
    models = {m.id: m for m in db.query(AIModel).all()}
    registered = _scheduler_agent_names()
    payload = [_agent_payload(db, a, registered=registered, channels=channels, models=models) for a in agents]
    enabled = [a["display_name"] for a in payload if a["enabled"]]
    return _ok(
        f"Agent {len(payload)} 个，已启用 {len(enabled)} 个: {', '.join(enabled) or '无'}。时区 {_tz_name()}。",
        {"agents": payload},
    )


def _get_agent(db: Session, args: dict) -> AgentConfig:
    name = _opt_str(args, "agent_name", max_len=64)
    if not name:
        raise McpToolError("请提供 agent_name，例如 premarket_outlook、intraday_monitor、daily_report、tradingagents")
    agent = db.query(AgentConfig).filter(AgentConfig.name == name).first()
    if agent is None:
        names = [a.name for a in db.query(AgentConfig).order_by(AgentConfig.display_order).all()]
        raise McpToolError(f"Agent 不存在: {name}。可用: {', '.join(names)}")
    return agent


def update_agent(db: Session, args: dict) -> dict:
    from src.modules.automation.scheduling_policy import request_scheduler_reload
    from src.modules.automation.agent_catalog import AGENT_KIND_CAPABILITY, infer_agent_kind
    from src.platform.scheduling.schedule_parser import parse_schedule

    agent = _get_agent(db, args)
    changed: list[str] = []

    if args.get("enabled") is not None:
        agent.enabled = parse_bool(args.get("enabled"), bool(agent.enabled))
        changed.append("enabled")
    if "schedule" in args and args["schedule"] is not None:
        schedule = _opt_str(args, "schedule", max_len=200, allow_empty=True) or ""
        if schedule:
            try:
                parse_schedule(schedule)
            except ValueError:
                raise McpToolError("调度表达式无法解析。用 5 段 cron（分 时 日 月 周，例如 0 9 * * 1-5）或 interval:<秒>") from None
        agent.schedule = schedule
        changed.append("schedule")
    if "ai_model_id" in args:
        if args["ai_model_id"] is None:
            agent.ai_model_id = None
        else:
            model_id = positive_int(args["ai_model_id"], "ai_model_id")
            if db.query(AIModel).filter(AIModel.id == model_id).first() is None:
                raise McpToolError(f"AI 模型不存在: id={model_id}")
            agent.ai_model_id = model_id
        changed.append("ai_model_id")

    ids = [int(i) for i in (agent.notify_channel_ids or [])]
    channel_args = [k for k in ("notify_channel_ids", "bind_channel_ids", "unbind_channel_ids") if args.get(k) is not None]
    if "notify_channel_ids" in channel_args and len(channel_args) > 1:
        raise McpToolError("notify_channel_ids（整体替换）不能与 bind_channel_ids/unbind_channel_ids 同时使用")
    if channel_args:
        if "notify_channel_ids" in channel_args:
            ids = _id_list(args["notify_channel_ids"], "notify_channel_ids")
            to_check = ids
        else:
            add = _id_list(args.get("bind_channel_ids") or [], "bind_channel_ids")
            remove = set(_id_list(args.get("unbind_channel_ids") or [], "unbind_channel_ids"))
            ids = [i for i in ids if i not in remove] + [i for i in add if i not in ids and i not in remove]
            to_check = add
        existing = {c.id for c in db.query(NotifyChannel).filter(NotifyChannel.id.in_(to_check)).all()} if to_check else set()
        missing = [i for i in to_check if i not in existing]
        if missing:
            raise McpToolError(f"通知渠道不存在: {missing}")
        agent.notify_channel_ids = ids
        changed.append("notify_channel_ids")

    if not changed:
        raise McpToolError("至少提供 enabled、schedule、ai_model_id、notify_channel_ids、bind_channel_ids 或 unbind_channel_ids 之一")

    kind = (agent.kind or "").strip() or infer_agent_kind(agent.name)
    if kind == AGENT_KIND_CAPABILITY:
        agent.enabled = False
        agent.schedule = ""
    db.commit()
    db.refresh(agent)
    request_scheduler_reload()

    channels = {c.id: c for c in db.query(NotifyChannel).all()}
    models = {m.id: m for m in db.query(AIModel).all()}
    payload = _agent_payload(db, agent, registered=_scheduler_agent_names(), channels=channels, models=models)
    note = " 清空 notify_channel_ids 后改用默认渠道。" if "notify_channel_ids" in changed and not ids else ""
    return _ok(f"已更新 {agent.display_name}（{agent.name}）: {', '.join(changed)}。{note}", {"agent": payload})


def _resolve_trigger():
    from server import trigger_agent

    return trigger_agent


def _spawn(coro_factory, name: str) -> None:
    def _runner():
        try:
            asyncio.run(coro_factory())
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning("MCP 后台触发失败")

    threading.Thread(target=_runner, name=name, daemon=True).start()


async def _run_triggered(agent_name: str, trace_id: str) -> None:
    from src.modules.automation.agent_runs import record_agent_run

    started = time.monotonic()
    try:
        trigger = _resolve_trigger()
        message = await trigger(agent_name, trace_id=trace_id)
    except Exception:
        record_agent_run(
            agent_name=agent_name,
            status="failed",
            error="Agent 运行失败",
            duration_ms=int((time.monotonic() - started) * 1000),
            trace_id=trace_id,
            trigger_source="manual",
        )
        return
    # trigger_agent records its own terminal state for real runs. This only
    # closes runs that ended early (for example no bound stocks).
    record_agent_run(
        agent_name=agent_name,
        status="success",
        result=str(message or ""),
        duration_ms=int((time.monotonic() - started) * 1000),
        trace_id=trace_id,
        trigger_source="manual",
    )


def trigger_agent(db: Session, args: dict) -> dict:
    from src.modules.automation.agent_catalog import AGENT_KIND_WORKFLOW, infer_agent_kind
    from src.modules.automation.agent_runs import ACTIVE_RUN_TTL_SEC, start_agent_run

    agent = _get_agent(db, args)
    kind = (agent.kind or "").strip() or infer_agent_kind(agent.name)
    if kind == AGENT_KIND_WORKFLOW and not agent.enabled:
        raise McpToolError(f"Agent {agent.name} 未启用。先用 update_agent 传 enabled=true（与网页触发规则一致）")
    bound = db.query(StockAgent).filter(StockAgent.agent_name == agent.name).count()
    if bound == 0:
        raise McpToolError(f"Agent {agent.name} 没有绑定自选股，触发也不会分析。请先在网页 Agent 页绑定股票")

    force = parse_bool(args.get("force"), False)
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=ACTIVE_RUN_TTL_SEC)).replace(tzinfo=None)
    running = (
        db.query(AgentRun)
        .filter(AgentRun.agent_name == agent.name, AgentRun.status == "running", AgentRun.created_at >= cutoff)
        .order_by(AgentRun.id.desc())
        .first()
    )
    if running is not None and not force:
        return _ok(
            f"{agent.display_name} 已有一次运行在进行中（trace_id={running.trace_id}），没有重复触发。确认要再跑一次可传 force=true。",
            {"accepted": False, "already_running": _run_payload(running)},
        )

    trace_id = f"mcp-{agent.name[:23]}-{uuid4().hex}"
    start_agent_run(agent_name=agent.name, trace_id=trace_id, trigger_source="manual")
    agent_name = agent.name  # plain str: the ORM row is not usable from the worker thread
    _spawn(lambda: _run_triggered(agent_name, trace_id), name=f"mcp_trigger:{agent_name}")
    return _ok(
        f"已受理：{agent.display_name} 正在后台运行。用 get_agent_run 传 trace_id={trace_id} 查看结果。",
        {
            "accepted": True,
            "agent_name": agent.name,
            "trace_id": trace_id,
            "bound_stock_count": bound,
            "triggered_at": _fmt(datetime.now(timezone.utc)),
            "next_steps": [
                f"get_agent_run trace_id={trace_id}：status 从 running 变为 success/failed",
            ],
        },
    )


def list_agent_runs(db: Session, args: dict) -> dict:
    limit = bounded_int(args.get("limit"), "limit", 5, 1, 50)
    query = db.query(AgentRun)
    name = _opt_str(args, "agent_name", max_len=64)
    if name:
        query = query.filter(AgentRun.agent_name == name)
    status = _opt_str(args, "status", max_len=16)
    if status:
        if status not in {"running", "success", "failed"}:
            raise McpToolError("status 只能是 running、success 或 failed")
        query = query.filter(AgentRun.status == status)
    include_result = parse_bool(args.get("include_result"), False)
    runs = query.order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).limit(limit).all()
    return _ok(
        f"运行记录 {len(runs)} 条。",
        {"runs": [_run_payload(r, result_chars=300 if include_result else 0) for r in runs]},
    )


def get_agent_run(db: Session, args: dict) -> dict:
    max_chars = bounded_int(args.get("max_chars"), "max_chars", 8000, 200, 50000)
    run = None
    if args.get("run_id") is not None:
        run_id = positive_int(args.get("run_id"), "run_id")
        run = db.query(AgentRun).filter(AgentRun.id == run_id).first()
    else:
        trace_id = _opt_str(args, "trace_id", max_len=64)
        if not trace_id:
            raise McpToolError("请提供 run_id 或 trace_id")
        run = db.query(AgentRun).filter(AgentRun.trace_id == trace_id).order_by(AgentRun.id.desc()).first()
    if run is None:
        raise McpToolError("运行记录不存在")
    payload = _run_payload(run, result_chars=max_chars)
    summary = f"{run.agent_name} 运行 {run.status}"
    if run.status == "running":
        summary += "，还没结束，稍后再查。"
    elif run.status == "failed":
        summary += "：Agent 运行失败"
    else:
        summary += "。"
    return _ok(summary, {"run": payload})



_AGENT_NAME = {"type": "string", "description": "Agent name from list_agents"}
_CHANNEL_IDS = {"type": "array", "items": {"type": "integer", "minimum": 1}}
_ID = {"type": "integer", "minimum": 1}

TOOLS = [
    tool(
        "list_agents",
        "列出 Agent（盘前分析、盘中监测、收盘复盘、TradingAgents 等）：是否启用、调度表达式、时区、下次运行、绑定渠道与实际生效渠道、绑定股票数、最近一次运行状态和错误摘要、配置隐患。",
        {"include_internal": {"type": "boolean", "default": False, "description": "true 时也列出内部能力型 Agent"}},
    ),
    tool(
        "list_agent_runs",
        "查询最近的 Agent 运行记录（新到旧）。",
        {
            "agent_name": _AGENT_NAME,
            "status": {"type": "string", "enum": ["running", "success", "failed"]},
            "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 50},
            "include_result": {"type": "boolean", "default": False, "description": "附带结果摘录（300 字）"},
        },
    ),
    tool(
        "get_agent_run",
        "按 run_id 或 trace_id 读取一次运行的详情和结果全文。trigger_agent 返回的 trace_id 可直接用。",
        {
            "run_id": _ID,
            "trace_id": {"type": "string"},
            "max_chars": {"type": "integer", "default": 8000, "minimum": 200, "maximum": 50000},
        },
    ),
    tool(
        "update_agent",
        "修改 Agent（需 mcp:write）：启用/停用、调度表达式（网页同款 cron，按执行时区）、AI 模型、通知渠道。"
        "notify_channel_ids 整体替换（空数组=改用默认渠道）；bind_channel_ids/unbind_channel_ids 增删单个渠道。",
        {
            "agent_name": _AGENT_NAME,
            "enabled": {"type": "boolean"},
            "schedule": {"type": "string", "description": "5 段 cron，如 0 9 * * 1-5；或 interval:<秒>"},
            "ai_model_id": {"type": ["integer", "null"], "description": "null 表示改用默认模型"},
            "notify_channel_ids": _CHANNEL_IDS,
            "bind_channel_ids": _CHANNEL_IDS,
            "unbind_channel_ids": _CHANNEL_IDS,
        },
        ["agent_name"],
    ),
    tool(
        "trigger_agent",
        "手动触发一次 Agent（需 mcp:write），用于补跑错过的盘前分析或收盘复盘。与网页「立即运行」相同，后台执行并按 Agent 的渠道推送。"
        "立即返回是否受理和 trace_id，之后用 get_agent_run 查结果。同一 Agent 已在运行时不会重复触发，除非 force=true。",
        {"agent_name": _AGENT_NAME, "force": {"type": "boolean", "default": False}},
        ["agent_name"],
    ),
]

HANDLERS = {
    "list_agents": list_agents,
    "list_agent_runs": list_agent_runs,
    "get_agent_run": get_agent_run,
    "update_agent": update_agent,
    "trigger_agent": trigger_agent,
}
WRITE_TOOL_NAMES = HANDLERS.keys() - {'list_agents', 'list_agent_runs', 'get_agent_run'}
