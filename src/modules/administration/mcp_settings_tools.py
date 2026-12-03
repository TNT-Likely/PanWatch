"""PanWatch MCP tools for settings."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from src.modules.administration.mcp_common import (
    McpToolError,
    _ok,
    _opt_str,
    _tz_name,
    bounded_int,
    sanitize_url,
    mask_secret,
    tool,
)
from src.platform.persistence.models import (
    AppSettings,
    PersonalAccessToken,
)


_SECRET_SETTING_KEYS = frozenset({"http_proxy"})


_UI_LANGUAGES = ("zh-CN", "en-US")


_EXTRA_SETTING_DESCRIPTIONS = {"ui_language": "界面语言（zh-CN / en-US）"}


def _setting_specs() -> dict[str, str]:
    from src.modules.administration.api.settings import SETTING_DESCRIPTIONS

    return {**SETTING_DESCRIPTIONS, **_EXTRA_SETTING_DESCRIPTIONS}


def _setting_defaults() -> dict[str, str]:
    from src.modules.administration.api.settings import _get_env_defaults

    defaults = dict(_get_env_defaults())
    defaults.setdefault("ui_language", "zh-CN")
    return defaults


def _display_setting(key: str, value: str) -> str:
    if key == "http_proxy":
        return mask_secret(value) or ""
    if key == "panwatch_base_url":
        return sanitize_url(value)
    return value


def _settings_payload(db: Session, keys: list[str] | None = None) -> list[dict]:
    specs = _setting_specs()
    defaults = _setting_defaults()
    wanted = keys or list(specs)
    rows = {r.key: r for r in db.query(AppSettings).filter(AppSettings.key.in_(wanted)).all()}
    out = []
    for key in wanted:
        row = rows.get(key)
        value = (row.value if row is not None else defaults.get(key, "")) or ""
        out.append(
            {
                "key": key,
                "value": _display_setting(key, value),
                "description": specs.get(key, ""),
                "source": "saved" if row is not None else "default",
                "editable": True,
                "masked": key in _SECRET_SETTING_KEYS and bool(value),
            }
        )
    return out


def get_system_settings(db: Session, args: dict) -> dict:
    from src.modules.administration.api.settings import get_app_version

    tz = _tz_name()
    return _ok(
        f"系统设置 {len(_setting_specs())} 项。执行时区 {tz}（由部署环境 APP_TIMEZONE 决定，网页和 MCP 都不能改）。",
        {
            "execution_timezone": tz,
            "timezone_editable": False,
            "version": get_app_version(),
            "settings": _settings_payload(db),
            "notes": [
                "notify_quiet_hours 按执行时区解释，格式 HH:MM-HH:MM，空为关闭；静默时段内正式推送跳过，渠道测试不受影响。",
                "http_proxy 读取时去掉了用户名密码。",
            ],
        },
    )


def _validate_setting(key: str, value: str) -> str:
    from src.platform.notifications.notify_policy import _QUIET_RE, _parse_hhmm

    text = value.strip()
    if key == "notify_quiet_hours":
        if not text:
            return ""
        match = _QUIET_RE.match(text)
        if not match:
            raise McpToolError("notify_quiet_hours 格式为 HH:MM-HH:MM，例如 23:00-07:00；空字符串表示关闭")
        try:
            _parse_hhmm(match.group("s"))
            _parse_hhmm(match.group("e"))
        except ValueError:
            raise McpToolError("notify_quiet_hours 时间无效，小时 0-23，分钟 0-59") from None
        return text
    if key == "notify_retry_attempts":
        return str(bounded_int(text, key, 0, 0, 10))
    if key == "notify_retry_backoff_seconds":
        try:
            number = float(text)
        except ValueError:
            raise McpToolError("notify_retry_backoff_seconds 必须是数字") from None
        if not (0 <= number <= 600):
            raise McpToolError("notify_retry_backoff_seconds 必须在 0 到 600 之间")
        return text
    if key == "notify_dedupe_ttl_overrides":
        if not text:
            return ""
        try:
            parsed = json.loads(text)
        except ValueError:
            raise McpToolError("notify_dedupe_ttl_overrides 必须是 JSON 对象，例如 {\"daily_report\": 720}") from None
        if not isinstance(parsed, dict) or any(
            not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in parsed.values()
        ):
            raise McpToolError("notify_dedupe_ttl_overrides 必须是 {agent 名: 非负整数分钟}")
        return json.dumps(parsed, ensure_ascii=False)
    if key == "stock_link_platform":
        from src.modules.administration.stock_link import PLATFORMS

        if text not in PLATFORMS:
            raise McpToolError(f"stock_link_platform 只能是 {', '.join(PLATFORMS)}")
        return text
    if key in {"panwatch_base_url", "http_proxy"}:
        if not text:
            return ""
        allowed = {"http", "https"} if key == "panwatch_base_url" else {"http", "https", "socks5", "socks5h"}
        try:
            parts = urlsplit(text)
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in allowed or not parts.netloc:
            raise McpToolError(f"{key} 必须是 {'/'.join(sorted(allowed))} 地址")
        if key == "panwatch_base_url" and (parts.username or parts.password or parts.query):
            raise McpToolError("panwatch_base_url 不能带用户名、密码或查询参数")
        return text
    if key == "ui_language":
        if text not in _UI_LANGUAGES:
            raise McpToolError("ui_language 只能是 zh-CN 或 en-US")
        return text
    raise McpToolError(f"不支持的设置项: {key}")


def update_system_setting(db: Session, args: dict) -> dict:
    key = _opt_str(args, "setting", max_len=64)
    if not key:
        raise McpToolError("请提供 setting")
    if key not in _setting_specs():
        raise McpToolError(f"不支持的设置项: {key}。可用: {', '.join(_setting_specs())}")
    if "value" not in args or args["value"] is None:
        raise McpToolError("请提供 value；清空请传空字符串")
    raw = args["value"]
    if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
        raise McpToolError("value 必须是字符串或数字")
    value = _validate_setting(key, str(raw))

    row = db.query(AppSettings).filter(AppSettings.key == key).first()
    if row is None:
        row = AppSettings(key=key, value=value, description=_setting_specs().get(key, ""))
        db.add(row)
    else:
        row.value = value
    db.commit()

    if key == "http_proxy":
        # Same as PUT /api/settings/http_proxy: apply to the process at once.
        try:
            from server import apply_proxy_env

            apply_proxy_env(value)
        except Exception:  # noqa: BLE001
            raise McpToolError("设置已保存，但无法更新当前进程的代理") from None

    current = _settings_payload(db, [key])[0]
    return _ok(f"已保存 {key}。", {"setting": current})


def list_access_tokens(db: Session, args: dict) -> dict:
    from src.modules.administration.api.pats import _serialize

    rows = db.query(PersonalAccessToken).order_by(PersonalAccessToken.created_at.desc()).all()
    items = [{k: v for k, v in _serialize(row).items() if k != "last_used_ip"} for row in rows]
    return _ok(
        f"MCP 令牌 {len(items)} 个。只显示前缀，不含明文；新建和吊销只能在网页设置页操作。",
        {"tokens": items},
    )


TOOLS = [
    tool(
        "get_system_settings",
        "读取网页「设置-系统」里的通用设置（通知静默时段、重试、代理、股票链接平台、公开地址、界面语言）以及执行时区和版本。代理地址去掉了用户名密码。",
        {},
    ),
    tool(
        "list_access_tokens",
        "列出 MCP 访问令牌（名称、前缀、scope、最近使用、是否吊销）。不含明文，也不能通过 MCP 新建或吊销。",
        {},
    ),
    tool(
        "update_system_setting",
        "修改一项系统设置（需 mcp:write）。只接受 get_system_settings 列出的项；时区不可改。返回保存后的值。",
        {
            "setting": {
                "type": "string",
                "enum": [
                    "notify_quiet_hours",
                    "notify_retry_attempts",
                    "notify_retry_backoff_seconds",
                    "notify_dedupe_ttl_overrides",
                    "http_proxy",
                    "stock_link_platform",
                    "panwatch_base_url",
                    "ui_language",
                ],
            },
            "value": {"type": "string", "description": "新值；清空传空字符串。静默时段格式 HH:MM-HH:MM"},
        },
        ["setting", "value"],
    ),
]

HANDLERS = {
    "get_system_settings": get_system_settings,
    "list_access_tokens": list_access_tokens,
    "update_system_setting": update_system_setting,
}
WRITE_TOOL_NAMES = HANDLERS.keys() - {'get_system_settings', 'list_access_tokens'}
