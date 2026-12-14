"""Read saved analyses through MCP."""

import re
from datetime import date, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from src.modules.administration.mcp_market_tools import McpToolError
from src.platform.persistence.models import AnalysisHistory
from src.platform.runtime.config import Settings


def positive_int(value, field: str) -> int:
    if isinstance(value, bool):
        raise McpToolError(f"{field} 必须是整数")
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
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
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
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
    except ZoneInfoNotFoundError:
        tzinfo = timezone.utc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tzinfo).isoformat(timespec="seconds")


def _clip(text, limit: int) -> str:
    value = str(text or "")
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


def redact_secrets(text: str) -> str:
    for pattern, replacement in _URL_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _analysis_date(args: dict) -> str | None:
    value = _opt_str(args, "analysis_date", max_len=10)
    if value:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError
            date.fromisoformat(value)
        except ValueError:
            raise McpToolError("analysis_date 格式为 YYYY-MM-DD") from None
    return value


def _report_content(record: AnalysisHistory) -> str:
    raw = record.raw_data or {}
    report = raw.get("research_report")
    if isinstance(report, dict) and report.get("version") == 3 and report.get("content"):
        return redact_secrets(str(report["content"]))
    return redact_secrets(record.content or "")


def list_analysis_reports(db: Session, args: dict) -> dict:
    limit = bounded_int(args.get("limit"), "limit", 10, 1, 50)
    query = db.query(AnalysisHistory)
    name = _opt_str(args, "agent_name", max_len=64)
    if name:
        query = query.filter(AnalysisHistory.agent_name == name)
    symbol = _opt_str(args, "symbol", max_len=32)
    if symbol:
        query = query.filter(AnalysisHistory.stock_symbol == symbol.upper() if symbol != "*" else AnalysisHistory.stock_symbol.like("*%"))
    date = _analysis_date(args)
    if date:
        query = query.filter(AnalysisHistory.analysis_date == date)
    rows = (
        query.order_by(AnalysisHistory.analysis_date.desc(), AnalysisHistory.updated_at.desc(), AnalysisHistory.id.desc())
        .limit(limit)
        .all()
    )
    items = []
    for r in rows:
        suggestions = (r.raw_data or {}).get("suggestions")
        items.append(
            {
                "id": r.id,
                "agent_name": r.agent_name,
                "stock_symbol": r.stock_symbol,
                "scope": "market" if str(r.stock_symbol).startswith("*") else "stock",
                "degraded": str(r.stock_symbol) == "*:degraded",
                "analysis_date": r.analysis_date,
                "title": redact_secrets(r.title or ""),
                "excerpt": _clip(_report_content(r), 300),
                "suggestion_count": len(suggestions) if isinstance(suggestions, (dict, list)) else 0,
                "created_at": _fmt(r.created_at),
                "updated_at": _fmt(r.updated_at),
            }
        )
    return _ok(
        f"分析报告 {len(items)} 份。盘前分析、收盘复盘的整份报告 stock_symbol 为 *，用 get_analysis_report 读全文。",
        {"reports": items},
    )


def get_analysis_report(db: Session, args: dict) -> dict:
    max_chars = bounded_int(args.get("max_chars"), "max_chars", 20000, 500, 100000)
    if args.get("report_id") is not None:
        rid = positive_int(args.get("report_id"), "report_id")
        record = db.query(AnalysisHistory).filter(AnalysisHistory.id == rid).first()
    else:
        name = _opt_str(args, "agent_name", max_len=64)
        if not name:
            raise McpToolError("请提供 report_id，或 agent_name（可加 analysis_date、symbol）")
        query = db.query(AnalysisHistory).filter(AnalysisHistory.agent_name == name)
        symbol = _opt_str(args, "symbol", max_len=32) or "*"
        query = query.filter(AnalysisHistory.stock_symbol.like("*%") if symbol == "*" else AnalysisHistory.stock_symbol == symbol.upper())
        date = _analysis_date(args)
        if date:
            query = query.filter(AnalysisHistory.analysis_date == date)
        record = query.order_by(AnalysisHistory.analysis_date.desc(), AnalysisHistory.updated_at.desc()).first()
    if record is None:
        raise McpToolError("没有找到对应的分析报告")
    content = _report_content(record)
    return _ok(
        f"{record.agent_name} {record.analysis_date} 报告《{redact_secrets(record.title or '无标题')}》。",
        {
            "report": {
                "id": record.id,
                "agent_name": record.agent_name,
                "stock_symbol": record.stock_symbol,
                "analysis_date": record.analysis_date,
                "title": redact_secrets(record.title or ""),
                "content": _clip(content, max_chars),
                "content_truncated": len(content) > max_chars,
                "created_at": _fmt(record.created_at),
                "updated_at": _fmt(record.updated_at),
            }
        },
    )


def _ok(summary: str, payload: dict) -> dict:
    return {"_summary": summary, **payload}


_AGENT_NAME = {"type": "string"}
REPORT_READ_TOOLS = [
    (
        list_analysis_reports,
        "列出已生成的分析报告。",
        {
            "agent_name": _AGENT_NAME,
            "symbol": {"type": "string", "description": "个股代码；传 * 只看整份市场报告"},
            "analysis_date": {"type": "string", "description": "YYYY-MM-DD"},
            "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
        },
    ),
    (
        get_analysis_report,
        "读取一份分析报告。传 report_id 或按 agent_name、analysis_date 和 symbol 查询最新一份。",
        {
            "report_id": {"type": "integer", "minimum": 1},
            "agent_name": _AGENT_NAME,
            "analysis_date": {"type": "string", "description": "YYYY-MM-DD"},
            "symbol": {"type": "string", "default": "*"},
            "max_chars": {"type": "integer", "default": 20000, "minimum": 500, "maximum": 100000},
        },
    ),
]
