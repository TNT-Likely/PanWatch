"""Helpers for MCP configuration tools and credential-safe results."""

import inspect
import json
import re
from datetime import timezone
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from src.platform.runtime.config import Settings

class McpToolError(Exception):
    """A caller-facing tool failure. The MCP layer marks these as tool errors."""


def tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


def parse_bool(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise McpToolError("布尔参数必须是 true 或 false")


def positive_int(value, field: str) -> int:
    if isinstance(value, bool):
        raise McpToolError(f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise McpToolError(f"{field} 必须是整数") from None
    if number <= 0:
        raise McpToolError(f"{field} 必须是正整数")
    return number


def bounded_int(value, field: str, default: int, low: int, high: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise McpToolError(f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise McpToolError(f"{field} 必须是整数") from None
    if number < low or number > high:
        raise McpToolError(f"{field} 必须在 {low} 到 {high} 之间")
    return number


_URL_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"(?i)\b(tgram|lark|dingtalk|discord|pover|bark|barks|wecombot|serverchan)://[^\s\"'<>]+"), r"\1://***"),
    (re.compile(r"(?i)(/hook/)[A-Za-z0-9\-_]+"), r"\1***"),
    (re.compile(r"(?i)([?&](?:key|access_token|token|sendkey|secret|sign|apikey|api_key)=)[^&\s\"'<>]+"), r"\1***"),
    (re.compile(r"(?i)(api\.telegram\.org/bot)[^/\s\"'<>]+"), r"\1***"),
    (re.compile(r"(?i)(sctapi\.ftqq\.com/)[^/\s\"'<>]+?(\.send)"), r"\1***\2"),
    (re.compile(r"(?i)(discord(?:app)?\.com/api/webhooks/\d+/)[^/\s\"'<>]+"), r"\1***"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s:@\"'<>]+:[^/\s@\"'<>]+@"), r"\1***:***@"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]+"), "Bearer ***"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}"), "sk-***"),
    # Full PATs only (43 random chars); the 8-char display prefix stays visible.
    (re.compile(r"\bpwmcp_[A-Za-z0-9_\-]{16,}"), "pwmcp_***"),
)


def _tz_name() -> str:
    return Settings().app_timezone or "UTC"


def _fmt(dt) -> str | None:
    """Naive DB datetimes are UTC; show them in the execution timezone."""
    if not dt:
        return None
    try:
        tzinfo = ZoneInfo(_tz_name())
    except Exception:  # noqa: BLE001
        tzinfo = timezone.utc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tzinfo).isoformat(timespec="seconds")


def _clip(text, limit: int) -> str:
    value = redact_secrets(str(text or ""))
    return value if len(value) <= limit else value[: max(0, limit - 1)] + "…"


def _opt_str(args: dict, key: str, *, max_len: int = 200, allow_empty: bool = False) -> str | None:
    if key not in args or args[key] is None:
        return None
    value = args[key]
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise McpToolError(f"{key} 必须是字符串")
    text = str(value).strip()
    if not text and not allow_empty:
        raise McpToolError(f"{key} 不能为空")
    if len(text) > max_len:
        raise McpToolError(f"{key} 不超过 {max_len} 字")
    return text


def _id_list(value, field: str) -> list[int]:
    if not isinstance(value, list):
        raise McpToolError(f"{field} 必须是整数数组")
    out: list[int] = []
    for item in value:
        number = positive_int(item, field)
        if number not in out:
            out.append(number)
    return out


def _check_record(db: Session, kind: str, item_id: int, identity: str) -> dict:
    """Last connectivity test recorded by the web UI or MCP (onboarding store)."""
    from src.modules.administration.onboarding import PREFIX, read_value

    check = read_value(db, f"{PREFIX}{kind}.{item_id}")
    if not check:
        return {"status": "untested", "tested_at": None}
    if check.get("fingerprint") != identity:
        status = "stale"  # 配置在测试后被修改，需要重测
    else:
        status = "passed" if check.get("ok") is True else "failed"
    return {"status": status, "tested_at": check.get("tested_at")}


def _default_market(symbol: str) -> str | None:
    """Like get_stock_suggestions: a bare code defaults to CN; suffixed codes infer their market."""
    return None if "." in symbol else "CN"


def _ok(summary: str, payload: dict) -> dict:
    return {"_summary": summary, **payload}


def mask_secret(value) -> str | None:
    return "****" if value else None


def sanitize_url(value) -> str:
    """Expose only the URL origin; paths and credentials are write-only."""
    if not value:
        return ""
    try:
        parts = urlsplit(str(value))
        host = parts.hostname
        port = parts.port
    except ValueError:
        return "****"
    if not parts.scheme or not host:
        return "****"
    if ":" in host:
        host = f"[{host}]"
    if port:
        host = f"{host}:{port}"
    return urlunsplit((parts.scheme, host, "", "", ""))


def redact_secrets(text: str) -> str:
    for pattern, replacement in _URL_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


async def execute_config_tool(db: Session, handler, args: dict) -> str:
    try:
        payload = handler(db, args)
        if inspect.isawaitable(payload):
            payload = await payload
        summary = redact_secrets(payload.pop("_summary"))
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        return summary + "\n" + redact_secrets(body)
    except McpToolError as exc:
        db.rollback()
        return "工具执行出错: " + redact_secrets(str(exc))
    except Exception:
        db.rollback()
        return "工具执行出错: 配置操作失败"
