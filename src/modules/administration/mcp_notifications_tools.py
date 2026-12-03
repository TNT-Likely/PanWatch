"""PanWatch MCP tools for notifications."""

from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from src.modules.administration.mcp_common import (
    McpToolError,
    _check_record,
    _ok,
    _opt_str,
    mask_secret,
    parse_bool,
    positive_int,
    sanitize_url,
    tool,
)
from src.platform.persistence.models import (
    AgentConfig,
    NotifyChannel,
    PriceAlertRule,
)


SECRET_CHANNEL_FIELDS: dict[str, frozenset[str]] = {
    "telegram": frozenset({"bot_token"}),
    "bark": frozenset({"device_key"}),
    "dingtalk": frozenset({"token", "secret"}),
    "wecom": frozenset({"webhook_key"}),
    "lark": frozenset({"webhook_token"}),
    "serverchan": frozenset({"sendkey"}),
    "pushplus": frozenset({"token"}),
    "discord": frozenset({"webhook_token"}),
    "pushover": frozenset({"user_key", "app_token"}),
}


REQUIRED_CHANNEL_FIELDS: dict[str, tuple[str, ...]] = {
    "telegram": ("bot_token", "chat_id"),
    "bark": ("device_key",),
    "dingtalk": ("token",),
    "wecom": ("webhook_key",),
    "lark": ("webhook_token",),
    "serverchan": ("sendkey",),
    "pushplus": ("token",),
    "discord": ("webhook_id", "webhook_token"),
    "pushover": ("user_key", "app_token"),
}


_URL_CHANNEL_FIELDS = frozenset({"proxy", "server_url"})


_TOKEN_ONLY_HINTS = {
    ("lark", "webhook_token"): "飞书只填 webhook 地址里 hook/ 后面的那一段 token，不要填整段 URL",
    ("wecom", "webhook_key"): "企业微信只填 webhook 地址里 key= 后面的值，不要填整段 URL",
    ("dingtalk", "token"): "钉钉只填 webhook 地址里 access_token= 后面的值，不要填整段 URL",
    ("discord", "webhook_token"): "Discord 只填 webhook 地址最后一段 token，不要填整段 URL",
    ("telegram", "bot_token"): "Telegram 只填 BotFather 给的 bot token，不要填 api.telegram.org 地址",
    ("serverchan", "sendkey"): "Server酱只填 SendKey，不要填整段 URL",
}


_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_\-:.=+/]{4,256}")


def _channel_types() -> dict:
    from src.platform.notifications.notifier import CHANNEL_TYPES

    return CHANNEL_TYPES


def _masked_config(channel_type: str, config: dict) -> dict:
    fields = _channel_types().get(channel_type, {}).get("fields") or list(config)
    # Unknown type: we cannot tell which fields are secret, so mask them all.
    secret = SECRET_CHANNEL_FIELDS.get(channel_type, frozenset(config or {}))
    out = {}
    for field in fields:
        value = (config or {}).get(field)
        if field in secret:
            out[field] = {"configured": bool(value), "masked": mask_secret(value)}
        elif field in _URL_CHANNEL_FIELDS:
            out[field] = sanitize_url(value) if value else ""
        else:
            out[field] = "" if value is None else value
    return out


def _agents_by_channel(db: Session) -> tuple[dict[int, list[str]], list[str]]:
    """Explicit agent bindings per channel id, and agents that fall back to the default."""
    explicit: dict[int, list[str]] = {}
    fallback: list[str] = []
    for agent in db.query(AgentConfig).order_by(AgentConfig.display_order, AgentConfig.name).all():
        ids = agent.notify_channel_ids or []
        if ids:
            for cid in ids:
                explicit.setdefault(int(cid), []).append(agent.name)
        else:
            fallback.append(agent.name)
    return explicit, fallback


def _channel_payload(db: Session, channel: NotifyChannel, explicit=None, fallback=None) -> dict:
    from src.modules.administration.onboarding import channel_fingerprint

    if explicit is None or fallback is None:
        explicit, fallback = _agents_by_channel(db)
    check = _check_record(db, "channel", channel.id, channel_fingerprint(channel))
    types = _channel_types()
    bound = explicit.get(channel.id, [])
    via_default = fallback if (channel.is_default and channel.enabled) else []
    return {
        "id": channel.id,
        "name": channel.name,
        "type": channel.type,
        "type_label": types.get(channel.type, {}).get("label", channel.type),
        "enabled": bool(channel.enabled),
        "is_default": bool(channel.is_default),
        "config": _masked_config(channel.type, channel.config or {}),
        "test_status": check["status"],
        "tested_at": check["tested_at"],
        "agents_bound": bound,
        "agents_via_default": via_default,
    }


def list_notify_channels(db: Session, args: dict) -> dict:
    explicit, fallback = _agents_by_channel(db)
    channels = db.query(NotifyChannel).order_by(NotifyChannel.id).all()
    payload = [_channel_payload(db, c, explicit, fallback) for c in channels]
    default = next((c for c in payload if c["is_default"]), None)
    summary = f"通知渠道 {len(payload)} 个，启用 {sum(1 for c in payload if c['enabled'])} 个。"
    if default:
        summary += f" 默认渠道: {default['name']}（id={default['id']}{'' if default['enabled'] else '，已停用'}）。"
    else:
        summary += " 没有默认渠道：未单独绑定渠道的 Agent 不会推送。"
    return _ok(
        summary,
        {
            "channels": payload,
            "types": {k: {"label": v.get("label"), "fields": v.get("fields"), "required": list(REQUIRED_CHANNEL_FIELDS.get(k, ()))} for k, v in _channel_types().items()},
            "notes": [
                "token/key 等密钥字段只返回 configured 与掩码，不返回明文。",
                "Agent 推送顺序：个股绑定的渠道 > Agent 绑定的渠道 > 已启用的默认渠道。agents_bound 是 Agent 级显式绑定，agents_via_default 是未绑定、回退到默认渠道的 Agent。",
            ],
        },
    )


def _clean_channel_config(channel_type: str, config: dict, *, existing: dict | None = None) -> dict:
    types = _channel_types()
    if channel_type not in types:
        raise McpToolError(f"不支持的渠道类型: {channel_type}。可用: {', '.join(types)}")
    if not isinstance(config, dict):
        raise McpToolError("config 必须是对象")
    allowed = set(types[channel_type].get("fields") or [])
    unknown = set(config) - allowed
    if unknown:
        raise McpToolError(f"{channel_type} 不支持字段 {sorted(unknown)}，可用字段: {sorted(allowed)}")
    merged = dict(existing or {})
    secret = SECRET_CHANNEL_FIELDS.get(channel_type, frozenset())
    for field, raw in config.items():
        if raw is None:
            continue
        if isinstance(raw, bool) or not isinstance(raw, (str, int)):
            raise McpToolError(f"{field} 必须是字符串")
        value = str(raw).strip()
        if field in secret and value:
            hint = _TOKEN_ONLY_HINTS.get((channel_type, field), f"{field} 只填密钥本身，不要填整段 URL")
            if "://" in value or "hook/" in value or "key=" in value or "access_token=" in value or "?" in value:
                raise McpToolError(hint)
            if not _TOKEN_SHAPE.fullmatch(value):
                raise McpToolError(f"{field} 格式不对：{hint}")
        if field in _URL_CHANNEL_FIELDS and value:
            try:
                parts = urlsplit(value)
            except ValueError:
                parts = None
            if parts is None or not parts.scheme or not parts.netloc:
                raise McpToolError(f"{field} 必须是完整地址，例如 http://127.0.0.1:7890")
        merged[field] = value
    missing = [f for f in REQUIRED_CHANNEL_FIELDS.get(channel_type, ()) if not str(merged.get(f) or "").strip()]
    if missing:
        raise McpToolError(f"{channel_type} 缺少必填字段: {', '.join(missing)}")
    return {k: v for k, v in merged.items() if k in allowed}


def _get_channel(db: Session, args: dict) -> NotifyChannel:
    channel_id = positive_int(args.get("channel_id"), "channel_id")
    channel = db.query(NotifyChannel).filter(NotifyChannel.id == channel_id).first()
    if channel is None:
        raise McpToolError(f"通知渠道不存在: id={channel_id}")
    return channel


def create_notify_channel(db: Session, args: dict) -> dict:
    name = _opt_str(args, "name", max_len=100)
    channel_type = _opt_str(args, "type", max_len=32)
    if not name or not channel_type:
        raise McpToolError("请提供 name 和 type")
    config = _clean_channel_config(channel_type, args.get("config") or {})
    enabled = parse_bool(args.get("enabled"), True)
    is_default = parse_bool(args.get("is_default"), False)
    if is_default:
        db.query(NotifyChannel).update({"is_default": False})
    channel = NotifyChannel(name=name, type=channel_type, config=config, enabled=enabled, is_default=is_default)
    db.add(channel)
    db.commit()
    db.refresh(channel)
    return _ok(
        f"已添加渠道 {channel.name}（id={channel.id}）。可用 test_notify_channel 发一条测试。",
        {"channel": _channel_payload(db, channel)},
    )


def update_notify_channel(db: Session, args: dict) -> dict:
    channel = _get_channel(db, args)
    name = _opt_str(args, "name", max_len=100)
    new_type = _opt_str(args, "type", max_len=32)
    config_arg = args.get("config")
    changed = False
    if new_type is not None and new_type != channel.type:
        # A different type has different fields; do not carry old secrets over.
        channel.config = _clean_channel_config(new_type, config_arg or {})
        channel.type = new_type
        changed = True
    elif config_arg is not None:
        channel.config = _clean_channel_config(channel.type, config_arg, existing=channel.config or {})
        changed = True
    if name is not None:
        channel.name = name
        changed = True
    if args.get("enabled") is not None:
        channel.enabled = parse_bool(args.get("enabled"), True)
        changed = True
    if args.get("is_default") is not None:
        if parse_bool(args.get("is_default"), False):
            db.query(NotifyChannel).update({"is_default": False})
            channel.is_default = True
        else:
            channel.is_default = False
        changed = True
    if not changed:
        raise McpToolError("至少提供 name、type、config、enabled 或 is_default 之一")
    db.commit()
    db.refresh(channel)
    return _ok(f"已更新渠道 {channel.name}（id={channel.id}）。", {"channel": _channel_payload(db, channel)})


def set_notify_channel_enabled(db: Session, args: dict) -> dict:
    channel = _get_channel(db, args)
    if not isinstance(args.get("enabled"), bool):
        raise McpToolError("请提供 enabled=true 或 false")
    channel.enabled = args["enabled"]
    db.commit()
    db.refresh(channel)
    state = "启用" if channel.enabled else "停用"
    return _ok(f"已{state}渠道 {channel.name}（id={channel.id}）。", {"channel": _channel_payload(db, channel)})


def set_default_notify_channel(db: Session, args: dict) -> dict:
    channel = _get_channel(db, args)
    db.query(NotifyChannel).update({"is_default": False})
    channel.is_default = True
    db.commit()
    db.refresh(channel)
    warn = "" if channel.enabled else " 注意：该渠道已停用，默认推送不会使用它，请先启用。"
    return _ok(f"默认渠道已设为 {channel.name}（id={channel.id}）。{warn}", {"channel": _channel_payload(db, channel)})


def delete_notify_channel(db: Session, args: dict) -> dict:
    channel = _get_channel(db, args)
    explicit, _ = _agents_by_channel(db)
    bound = explicit.get(channel.id, [])
    alerts = [
        r.id for r in db.query(PriceAlertRule).all() if channel.id in (r.notify_channel_ids or [])
    ]
    cid, name, was_default = channel.id, channel.name, bool(channel.is_default)
    db.delete(channel)
    db.commit()
    notes = []
    if bound:
        notes.append("这些 Agent 仍绑定这个已删除的渠道 id；若没有其他启用的绑定渠道，它们的正式推送不会发出，请用 update_agent 改绑。")
    if was_default:
        notes.append("删除的是默认渠道，请用 set_default_notify_channel 重新指定。")
    return _ok(
        f"已删除渠道 {name}（id={cid}）。",
        {"deleted_channel_id": cid, "was_default": was_default, "agents_still_bound": bound, "price_alerts_still_bound": alerts, "notes": notes},
    )


_CHANNEL_TEST_NOTICE = (
    "测试会真实发出一条通知，并且绕过静默时段。测试成功只说明渠道本身能发出消息，"
    "不代表 Agent 正式推送已经绑好：正式推送看 Agent（或个股）绑定的渠道，没绑定时才用已启用的默认渠道，"
    "并且会遵守静默时段。"
)


async def test_notify_channel(db: Session, args: dict) -> dict:
    from src.modules.administration.onboarding import channel_fingerprint, record_check
    from src.platform.language import resolve_report_language
    from src.platform.notifications.notifier import NotifierManager

    channel = _get_channel(db, args)
    identity = channel_fingerprint(channel)
    config = channel.config or {}
    started = time.perf_counter()

    def _fail(reason: str, stage: str) -> dict:
        record_check(db, "channel", channel.id, identity, False)
        safe = reason
        return _ok(
            f"测试通知发送失败：{safe}",
            {
                "ok": False,
                "channel_id": channel.id,
                "channel_type": channel.type,
                "stage": stage,
                "error": safe,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "notice": _CHANNEL_TEST_NOTICE,
            },
        )

    missing = [f for f in REQUIRED_CHANNEL_FIELDS.get(channel.type, ()) if not str(config.get(f) or "").strip()]
    if channel.type not in _channel_types():
        return _fail(f"不支持的渠道类型 {channel.type}", "config")
    if missing:
        return _fail(f"缺少必填字段 {', '.join(missing)}", "config")

    notifier = NotifierManager()
    try:
        notifier.add_channel(channel.type, config)
    except Exception:
        return _fail("渠道配置无效", "config")
    if not getattr(notifier, "_channel_count", 1):
        return _fail("渠道配置无效，无法生成发送地址（请检查各字段是否只填了密钥本身）", "config")

    english = resolve_report_language(db) == "en-US"
    try:
        result = await notifier.notify_with_result(
            title="Test notification" if english else "测试通知",
            content=(
                "This PanWatch test confirms that the notification channel is configured correctly."
                if english
                else "这是一条来自盯盘侠的测试通知，如果您收到此消息说明通知渠道配置正确。"
            ),
            bypass_quiet_hours=True,
        )
    except Exception:
        return _fail("发送失败", "send")
    if not (result or {}).get("success"):
        return _fail("发送失败", "send")

    record_check(db, "channel", channel.id, identity, True)
    explicit, fallback = _agents_by_channel(db)
    warnings = []
    if not channel.enabled:
        warnings.append("该渠道已停用，正式推送不会使用它。")
    if not explicit.get(channel.id) and not (channel.is_default and channel.enabled):
        warnings.append("没有 Agent 绑定这个渠道，它也不是启用中的默认渠道，所以正式分析不会推到这里。")
    return _ok(
        f"测试通知已发出：{channel.name}（id={channel.id}）。",
        {
            "ok": True,
            "channel_id": channel.id,
            "channel_type": channel.type,
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "agents_bound": explicit.get(channel.id, []),
            "agents_via_default": fallback if (channel.is_default and channel.enabled) else [],
            "warnings": warnings,
            "notice": _CHANNEL_TEST_NOTICE,
        },
    )


_ID = {"type": "integer", "minimum": 1}


_SECRET_NOTE = "密钥只写不回读，返回只含掩码。"


TOOLS = [
    tool(
        "list_notify_channels",
        "列出通知渠道：id、名称、类型、是否启用、是否默认、最近测试状态、哪些 Agent 会推到这里。token/key 只返回掩码。",
        {},
    ),
    tool(
        "create_notify_channel",
        "新增通知渠道（需 mcp:write）。config 字段与网页表单一致。飞书 lark 的 webhook_token 只填 hook/ 后面那段；企业微信 wecom 的 webhook_key 只填 key= 后面的值；钉钉 dingtalk 的 token 只填 access_token= 后面的值。填整段 URL 会被拒绝。"
        + _SECRET_NOTE,
        {
            "name": {"type": "string"},
            "type": {"type": "string", "enum": list(SECRET_CHANNEL_FIELDS)},
            "config": {"type": "object", "description": "如 {\"webhook_token\": \"…\"}；字段见 list_notify_channels 的 types"},
            "enabled": {"type": "boolean", "default": True},
            "is_default": {"type": "boolean", "default": False},
        },
        ["name", "type", "config"],
    ),
    tool(
        "update_notify_channel",
        "更新通知渠道（需 mcp:write）。config 只需传要改的字段，没传的密钥保持不变；改 type 时要传新类型的全部必填字段。"
        + _SECRET_NOTE,
        {
            "channel_id": _ID,
            "name": {"type": "string"},
            "type": {"type": "string", "enum": list(SECRET_CHANNEL_FIELDS)},
            "config": {"type": "object"},
            "enabled": {"type": "boolean"},
            "is_default": {"type": "boolean"},
        },
        ["channel_id"],
    ),
    tool(
        "set_notify_channel_enabled",
        "启用或停用通知渠道（需 mcp:write）。",
        {"channel_id": _ID, "enabled": {"type": "boolean"}},
        ["channel_id", "enabled"],
    ),
    tool(
        "set_default_notify_channel",
        "把渠道设为默认（需 mcp:write）。没有单独绑定渠道的 Agent 会推到默认渠道。",
        {"channel_id": _ID},
        ["channel_id"],
    ),
    tool("delete_notify_channel", "删除通知渠道（需 mcp:write）。返回仍绑定它的 Agent 和价格提醒。", {"channel_id": _ID}, ["channel_id"]),
    tool(
        "test_notify_channel",
        "给渠道真实发送一条测试通知（需 mcp:write，与网页「测试」相同，绕过静默时段），返回成功或失败原因（不含 webhook 地址）。"
        "测试成功不代表 Agent 正式推送已配好：正式推送取决于 Agent 绑定的渠道或启用中的默认渠道。",
        {"channel_id": _ID},
        ["channel_id"],
    ),
]

HANDLERS = {
    "list_notify_channels": list_notify_channels,
    "create_notify_channel": create_notify_channel,
    "update_notify_channel": update_notify_channel,
    "set_notify_channel_enabled": set_notify_channel_enabled,
    "set_default_notify_channel": set_default_notify_channel,
    "delete_notify_channel": delete_notify_channel,
    "test_notify_channel": test_notify_channel,
}
WRITE_TOOL_NAMES = HANDLERS.keys() - {'list_notify_channels'}
