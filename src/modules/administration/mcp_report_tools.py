"""Read saved analyses through MCP."""

import re

from sqlalchemy.orm import Session

from src.modules.administration.mcp_common import (
    McpToolError,
    _clip,
    _fmt,
    _ok,
    _opt_str,
    bounded_int,
    positive_int,
    redact_secrets,
    tool,
)
from src.platform.persistence.models import AnalysisHistory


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
    date = _opt_str(args, "analysis_date", max_len=10)
    if date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise McpToolError("analysis_date 格式为 YYYY-MM-DD")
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
                "title": r.title or "",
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
        date = _opt_str(args, "analysis_date", max_len=10)
        if date:
            query = query.filter(AnalysisHistory.analysis_date == date)
        record = query.order_by(AnalysisHistory.analysis_date.desc(), AnalysisHistory.updated_at.desc()).first()
    if record is None:
        raise McpToolError("没有找到对应的分析报告")
    content = _report_content(record)
    return _ok(
        f"{record.agent_name} {record.analysis_date} 报告《{record.title or '无标题'}》。",
        {
            "report": {
                "id": record.id,
                "agent_name": record.agent_name,
                "stock_symbol": record.stock_symbol,
                "analysis_date": record.analysis_date,
                "title": record.title or "",
                "content": _clip(content, max_chars),
                "content_truncated": len(content) > max_chars,
                "created_at": _fmt(record.created_at),
                "updated_at": _fmt(record.updated_at),
            }
        },
    )


_ID = {"type": "integer", "minimum": 1}
_AGENT_NAME = {"type": "string"}
TOOLS = [
    tool(
        "list_analysis_reports",
        "列出已生成的分析报告（盘前分析、收盘复盘的整份报告 stock_symbol 为 *，TradingAgents 按个股）。",
        {
            "agent_name": _AGENT_NAME,
            "symbol": {"type": "string", "description": "个股代码；传 * 只看整份市场报告"},
            "analysis_date": {"type": "string", "description": "YYYY-MM-DD"},
            "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
        },
    ),
    tool(
        "get_analysis_report",
        "读取一份分析报告全文。传 report_id；或传 agent_name（如 daily_report），可加 analysis_date、symbol（默认 * 即整份报告），取最新一份。",
        {
            "report_id": _ID,
            "agent_name": _AGENT_NAME,
            "analysis_date": {"type": "string", "description": "YYYY-MM-DD"},
            "symbol": {"type": "string", "default": "*"},
            "max_chars": {"type": "integer", "default": 20000, "minimum": 500, "maximum": 100000},
        },
    ),
]

HANDLERS = {
    "list_analysis_reports": list_analysis_reports,
    "get_analysis_report": get_analysis_report,
}
