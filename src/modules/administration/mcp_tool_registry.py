"""Dispatch MCP-specific holdings tools without adding them to the assistant."""

import json
import logging

from sqlalchemy.orm import Session

from src.modules.administration.mcp_holdings import McpToolError

logger = logging.getLogger(__name__)


async def execute_mcp_tool(db: Session, handler, arguments: dict) -> str:
    """Run one MCP extension tool and format the JSON-RPC text result."""
    try:
        if not isinstance(arguments, dict):
            raise McpToolError("arguments 必须是对象")
        result = handler(db, arguments)
        summary = result.pop("_summary", None) or "完成。"
        return summary + "\n" + json.dumps(result, ensure_ascii=False)
    except McpToolError as exc:
        db.rollback()
        return f"工具执行出错: {exc}"
    except Exception:  # noqa: BLE001
        logger.warning("MCP 工具执行失败 %s", handler.__name__)
        db.rollback()
        return "工具执行出错: 持仓操作失败"
