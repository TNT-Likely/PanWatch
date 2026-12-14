"""MCP Server —— 把 PanWatch 个人投资数据、投研报告与受控写能力暴露为 Model Context Protocol 端点。

设计选择:
- **手写轻量 JSON-RPC**(Streamable HTTP 的 JSON 响应模式),不引入重型 mcp SDK ——
  依赖最小、测试自包含、覆盖 initialize / ping / tools/* / prompts/* 及标准 GET(405)/DELETE(204);
- 挂在**顶层 `/mcp`**(不在 `/api/` 下),绕开 ResponseWrapperMiddleware 的
  `{code,data,message}` 包装,保证 JSON-RPC 报文原样返回;
- 鉴权用**独立 PAT 体系**(pwmcp_ 前缀 + sha256 存库 + 常数时间比较 + mcp:read / mcp:write
  scope 分层),与登录 JWT 分流;默认只读,写工具须显式勾选 mcp:write;每次调用落脱敏审计日志;
- 系统设置、AI 服务密钥与通知渠道凭证绝不暴露给 MCP。
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from src.modules.administration.api.settings import get_app_version
from src.modules.administration.mcp_domain_tools import DOMAIN_READ_TOOLS, DOMAIN_WRITE_TOOLS
from src.modules.administration.mcp_market_tools import MARKET_READ_TOOLS, McpToolError
from src.modules.administration.mcp_prompts import get_mcp_prompt, list_mcp_prompts
from src.modules.administration.pat import (
    PAT_PREFIX,
    SCOPE_MCP_READ,
    SCOPE_MCP_WRITE,
    hash_token,
    looks_like_pat,
    verify_pat_hash,
)
from src.modules.assistant.tool_adapters import ASSISTANT_TOOLS, execute_tool
from src.platform.persistence.database import SessionLocal, get_db
from src.platform.persistence.models import MCPCallLog, PersonalAccessToken
from src.web.errors import api_error

logger = logging.getLogger(__name__)
router = APIRouter()

# 协议版本(客户端未协商时的默认值)
DEFAULT_PROTOCOL_VERSION = "2025-03-26"


def _server_info() -> dict:
    return {"name": "PanWatch", "version": get_app_version() or "0.1.0"}


SERVER_INFO = _server_info()


@dataclass(frozen=True)
class McpTool:
    schema: dict
    handler: Callable[[Session, dict], Awaitable[str]]
    required_scope: str = SCOPE_MCP_READ


_MCP_TOOLS: dict[str, McpTool] = {}


def _register_tool(
    name: str,
    description: str,
    input_schema: dict,
    handler: Callable[[Session, dict], Awaitable[str]],
    *,
    required_scope: str = SCOPE_MCP_READ,
    annotations: dict | None = None,
) -> None:
    if name in _MCP_TOOLS:
        raise ValueError(f"Duplicate MCP tool: {name}")
    schema: dict = {
        "name": name,
        "description": description,
        "inputSchema": input_schema,
    }
    if annotations:
        schema["annotations"] = dict(annotations)
    _MCP_TOOLS[name] = McpTool(schema, handler, required_scope=required_scope)


async def _execute_assistant_tool(db: Session, args: dict, *, name: str) -> str:
    return await execute_tool(db, name, args)


def _json_default(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"无法序列化 {type(value).__name__}")


async def _execute_structured_tool(
    db: Session, args: dict, *, handler: Callable[[Session, dict], Awaitable[dict]]
) -> str:
    result = await handler(db, args)
    summary = result.pop("_summary")
    return summary + "\n" + json.dumps(result, ensure_ascii=False, default=_json_default)


_ASSISTANT_OPEN_WORLD = {"get_stock_quote", "get_technical_analysis"}
for tool in ASSISTANT_TOOLS:
    function = tool["function"]
    name = function["name"]
    _register_tool(
        name,
        function.get("description", ""),
        function.get("parameters", {"type": "object", "properties": {}}),
        partial(_execute_assistant_tool, name=name),
        required_scope=SCOPE_MCP_READ,
        annotations={
            "title": name.replace("_", " ").title(),
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": name in _ASSISTANT_OPEN_WORLD,
        },
    )

for handler, description, properties, required in MARKET_READ_TOOLS:
    _register_tool(
        handler.__name__,
        description,
        {"type": "object", "properties": properties, "required": required},
        partial(_execute_structured_tool, handler=handler),
        required_scope=SCOPE_MCP_READ,
        annotations={
            "title": handler.__name__.replace("_", " ").title(),
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )

for handler, description, properties, required, annotations in DOMAIN_READ_TOOLS:
    _register_tool(
        handler.__name__,
        description,
        {"type": "object", "properties": properties, "required": required},
        partial(_execute_structured_tool, handler=handler),
        required_scope=SCOPE_MCP_READ,
        annotations=annotations,
    )

for handler, description, properties, required, annotations in DOMAIN_WRITE_TOOLS:
    _register_tool(
        handler.__name__,
        description,
        {"type": "object", "properties": properties, "required": required},
        partial(_execute_structured_tool, handler=handler),
        required_scope=SCOPE_MCP_WRITE,
        annotations=annotations,
    )


# last_used 写入节流窗口(秒),避免每次 tool call 都写库
_LAST_USED_THROTTLE_S = 60
# 审计摘要长度上限
_ARG_SUMMARY_MAX = 200
_ARG_VALUE_MAX = 40


# ──────────────── PAT 鉴权 ────────────────


def _to_utc(dt: datetime | None) -> datetime | None:
    """SQLite 存的 DateTime 是 naive,统一按 UTC 处理,避免 aware/naive 比较报错。"""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _bump_last_used(db: Session, row: PersonalAccessToken, request: Request) -> None:
    now = datetime.now(timezone.utc)
    last = _to_utc(row.last_used_at)
    if last is None or (now - last).total_seconds() > _LAST_USED_THROTTLE_S:
        row.last_used_at = now.replace(tzinfo=None)
        row.last_used_ip = request.client.host if request.client else None
        db.commit()


def authenticate_pat(request: Request, db: Session) -> dict:
    """校验 Authorization: Bearer pwmcp_...，返回 PAT 元数据；失败抛 HTTPException。"""
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        raise api_error(401, "mcp_bearer_required", "缺少 Bearer PAT")
    token = header[7:].strip()
    if not looks_like_pat(token):
        raise api_error(403, "mcp_pat_required", "MCP 端点需要 PAT(pwmcp_ 前缀)")

    row = (
        db.query(PersonalAccessToken)
        .filter(PersonalAccessToken.token_hash == hash_token(token))
        .first()
    )
    if row is None or not verify_pat_hash(token, row.token_hash):
        raise api_error(401, "mcp_token_invalid", "无效的 token")
    if row.revoked_at is not None:
        raise api_error(401, "mcp_token_revoked", "token 已吊销")
    exp = _to_utc(row.expires_at)
    if exp is not None and exp < datetime.now(timezone.utc):
        raise api_error(401, "mcp_token_expired", "token 已过期")

    try:
        scopes = set(json.loads(row.scopes_json or "[]"))
    except Exception:
        scopes = set()
    if SCOPE_MCP_READ not in scopes:
        raise api_error(403, "mcp_scope_required", f"PAT 缺少所需 scope: {SCOPE_MCP_READ}")

    _bump_last_used(db, row, request)
    return {
        "id": row.id,
        "prefix": row.prefix,
        "name": row.name,
        "scopes": scopes,
        "client_ip": request.client.host if request.client else None,
    }


# ──────────────── 审计日志 ────────────────


_SECRET_FIELD = r"(?:api[-_ ]?key|authorization|(?:access[-_ ]?)?token|password|secret|cookie|webhook)"
_SECRET_DETAIL = re.compile(
    rf"""(?i)\b{_SECRET_FIELD}["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|(?:bearer\s+)?[^\s,;&]+)"""
)
_SECRET_VALUE = re.compile(rf"(?i)\bbearer\s+[^\s,;]+|\b(?:{PAT_PREFIX}|sk-)[\w-]+")


def _redact_secrets(text: str) -> str:
    return _SECRET_VALUE.sub("[redacted]", _SECRET_DETAIL.sub("[redacted]", text))


def _summarize_args(args: dict) -> str | None:
    """脱敏摘要:结构化字段 k=v，截断，供审计调试。"""
    if not args:
        return None
    parts: list[str] = []
    for k, v in args.items():
        if v is None:
            continue
        if re.search(_SECRET_FIELD, k, re.IGNORECASE):
            shown = "[redacted]"
        elif isinstance(v, str):
            v = _redact_secrets(v)
            shown = v if len(v) <= _ARG_VALUE_MAX else v[: _ARG_VALUE_MAX - 1] + "…"
        elif isinstance(v, (list, tuple)):
            shown = f"[{len(v)}]"
        elif isinstance(v, dict):
            shown = f"{{{len(v)}}}"
        else:
            shown = repr(v)
        parts.append(f"{_redact_secrets(k)}={shown}")
    summary = ", ".join(parts)
    return summary[:_ARG_SUMMARY_MAX] if summary else None


def _write_call_log(
    pat: dict,
    tool_name: str,
    status: str,
    error: str | None,
    args_summary: str | None,
    duration_ms: int,
    client_ip: str | None,
) -> None:
    """落审计日志(独立 session，失败静默不影响主流程)。"""
    db = SessionLocal()
    try:
        db.add(
            MCPCallLog(
                pat_id=pat.get("id"),
                pat_prefix=pat.get("prefix"),
                tool_name=_redact_secrets(tool_name or "")[:200],
                status=status,
                error_message=(_redact_secrets(error)[:500] if error else None),
                args_summary=args_summary,
                duration_ms=duration_ms,
                client_ip=client_ip,
            )
        )
        db.commit()
    except Exception:
        logger.warning("写入 MCPCallLog 失败", exc_info=True)
        db.rollback()
    finally:
        db.close()


MCP_LOG_RETENTION_DAYS = 30


def prune_mcp_logs(retention_days: int = MCP_LOG_RETENTION_DAYS) -> int:
    """清理超过保留期的 MCP 调用日志,返回删除条数(供每日调度调用)。"""
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    db = SessionLocal()
    try:
        deleted = (
            db.query(MCPCallLog).filter(MCPCallLog.called_at < cutoff).delete()
        )
        db.commit()
        if deleted:
            logger.info("MCP 调用日志保留期清理: 删除 %d 条", deleted)
        return deleted
    except Exception:
        logger.warning("MCP 调用日志清理失败", exc_info=True)
        db.rollback()
        return 0
    finally:
        db.close()


# ──────────────── JSON-RPC 处理 ────────────────


def _rpc_result(req_id, result) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})


def _rpc_error(req_id, code: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
    )


def _visible_tools(pat: dict) -> list[dict]:
    scopes = pat.get("scopes") or {SCOPE_MCP_READ}
    return [tool.schema for tool in _MCP_TOOLS.values() if tool.required_scope in scopes]


async def _handle_tools_call(params: dict, db: Session, pat: dict, req_id) -> JSONResponse:
    import time

    name = params.get("name")
    args = params.get("arguments") or {}
    if not name:
        return _rpc_error(req_id, -32602, "缺少工具名 name")
    tool = _MCP_TOOLS.get(name) if isinstance(name, str) else None
    if tool is None:
        _write_call_log(pat, str(name), "error", "unknown tool", None, 0, pat.get("client_ip"))
        return _rpc_error(req_id, -32602, f"未知或不允许的工具: {_redact_secrets(str(name))}")

    scopes = pat.get("scopes") or {SCOPE_MCP_READ}
    if tool.required_scope not in scopes:
        reason = f"PAT 缺少所需权限 {tool.required_scope}"
        _write_call_log(
            pat,
            str(name),
            "error",
            reason,
            _summarize_args(args if isinstance(args, dict) else {}),
            0,
            pat.get("client_ip"),
        )
        return _rpc_error(req_id, -32001, f"{reason}，请在设置中创建开启写入权限的令牌")

    start = time.perf_counter()
    err: str | None = None
    try:
        text = await tool.handler(db, args if isinstance(args, dict) else {})
        text = _redact_secrets(text)
        is_error = text.startswith("工具执行出错")
        if is_error:
            err = text
        return _rpc_result(
            req_id,
            {"content": [{"type": "text", "text": text}], "isError": is_error},
        )
    except McpToolError as exc:
        message = f"工具执行出错: {_redact_secrets(str(exc))}"
        err = message
        if exc.__cause__ is not None:
            cause = exc.__cause__
            err = f"{message} ({type(cause).__name__}: {cause})"
        return _rpc_result(
            req_id,
            {"content": [{"type": "text", "text": message}], "isError": True},
        )
    except Exception as e:  # noqa: BLE001 — 兜底,不让异常穿透协议层
        err = f"{type(e).__name__}: {e}"
        return _rpc_error(req_id, -32603, f"工具执行异常: {_redact_secrets(err)}")
    finally:
        duration_ms = int((time.perf_counter() - start) * 1000)
        _write_call_log(
            pat,
            str(name),
            "error" if err else "ok",
            err,
            _summarize_args(args if isinstance(args, dict) else {}),
            duration_ms,
            pat.get("client_ip"),
        )


def _handle_prompts_get(params: dict, req_id) -> JSONResponse:
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(name, str) or not name.strip():
        return _rpc_error(req_id, -32602, "缺少 prompt 名称 name")
    if not isinstance(arguments, dict):
        return _rpc_error(req_id, -32602, "prompt arguments 必须是对象")
    try:
        result = get_mcp_prompt(name.strip(), arguments)
    except KeyError:
        return _rpc_error(req_id, -32602, f"未知 prompt: {_redact_secrets(name)}")
    except ValueError as exc:
        return _rpc_error(req_id, -32602, str(exc))
    return _rpc_result(req_id, result)


@router.get("")
@router.get("/")
async def mcp_get_endpoint():
    """Streamable HTTP 无状态模式不提供 GET SSE 推送，返回标准 405。"""
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("")
@router.delete("/")
async def mcp_delete_endpoint(request: Request, db: Session = Depends(get_db)):
    """Streamable HTTP 客户端结束会话时调用，校验 PAT 后返回 204。"""
    authenticate_pat(request, db)
    return Response(status_code=204)


@router.post("")
@router.post("/")
async def mcp_endpoint(request: Request, db: Session = Depends(get_db)):
    """MCP Streamable HTTP 单端点:处理 initialize / ping / tools/* / prompts/* 等。"""
    pat = authenticate_pat(request, db)

    try:
        payload = await request.json()
    except Exception:
        return _rpc_error(None, -32700, "JSON 解析失败")

    if not isinstance(payload, dict):
        return _rpc_error(None, -32600, "仅支持单条 JSON-RPC 请求")

    method = payload.get("method")
    req_id = payload.get("id")
    params = payload.get("params") or {}

    # 通知类消息(无 id)不需要响应,返回 202
    if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
        return Response(status_code=202)

    if method == "initialize":
        proto = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
        return _rpc_result(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": _server_info(),
            },
        )
    if method == "ping":
        return _rpc_result(req_id, {})
    if method == "tools/list":
        return _rpc_result(req_id, {"tools": _visible_tools(pat)})
    if method == "tools/call":
        return await _handle_tools_call(params, db, pat, req_id)
    if method == "prompts/list":
        return _rpc_result(req_id, {"prompts": list_mcp_prompts()})
    if method == "prompts/get":
        return _handle_prompts_get(params, req_id)

    return _rpc_error(req_id, -32601, f"方法不支持: {method}")
