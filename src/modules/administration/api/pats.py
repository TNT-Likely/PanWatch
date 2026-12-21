"""个人访问令牌(PAT)管理 API —— 供作者创建/查看/吊销 MCP 端点用的 PAT。

挂在需登录(JWT)的保护路由下:PAT 本身不能用来管理 PAT(防泄露后自我续期/升权),
只有登录用户可操作。明文令牌仅在创建时返回一次。
"""

import json
import logging
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.modules.administration.api.mcp import DEFAULT_PROTOCOL_VERSION, _MCP_TOOLS, _server_info
from src.modules.administration.mcp_prompts import list_mcp_prompts
from src.modules.administration.mcp_read_tools import get_market_status
from src.modules.administration.pat import SCOPE_MCP_READ, SCOPE_MCP_WRITE, generate_pat, normalize_pat_scopes
from src.platform.persistence.database import get_db
from src.platform.persistence.models import MCPCallLog, PersonalAccessToken
from src.web.errors import api_error

logger = logging.getLogger(__name__)
router = APIRouter()


class CreatePatBody(BaseModel):
    name: str = Field("", max_length=100)
    scopes: list[str] | None = None  # 默认 ["mcp:read"]，可选 ["mcp:read", "mcp:write"]
    expires_in_days: int | None = Field(90, ge=1, le=3650)  # None = 永不过期


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return aware.isoformat()


def _serialize(row: PersonalAccessToken) -> dict:
    try:
        scopes = json.loads(row.scopes_json or "[]")
    except Exception:
        scopes = []
    return {
        "id": row.id,
        "name": row.name,
        "prefix": row.prefix,
        "scopes": scopes,
        "expires_at": _iso(row.expires_at),
        "last_used_at": _iso(row.last_used_at),
        "revoked_at": _iso(row.revoked_at),
        "created_at": _iso(row.created_at),
        "revoked": row.revoked_at is not None,
    }


@router.post("")
def create_pat(body: CreatePatBody, db: Session = Depends(get_db)):
    """创建 PAT，返回明文令牌(仅此一次)。"""
    try:
        scopes = normalize_pat_scopes(body.scopes)
    except ValueError as exc:
        raise api_error(400, "pat_scope_invalid", str(exc)) from exc

    plaintext, token_hash, prefix = generate_pat()
    expires_at = None
    if body.expires_in_days is not None:
        expires_at = (
            datetime.now(timezone.utc) + timedelta(days=body.expires_in_days)
        ).replace(tzinfo=None)

    row = PersonalAccessToken(
        name=(body.name or "").strip(),
        token_hash=token_hash,
        prefix=prefix,
        scopes_json=json.dumps(scopes),
        expires_at=expires_at,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    result = _serialize(row)
    result["token"] = plaintext  # 明文仅创建时返回一次
    return result


@router.get("")
def list_pats(db: Session = Depends(get_db)):
    """列出所有 PAT(不含明文)。"""
    rows = (
        db.query(PersonalAccessToken)
        .order_by(PersonalAccessToken.created_at.desc())
        .all()
    )
    return {"items": [_serialize(r) for r in rows]}


@router.get("/mcp-capabilities")
def get_mcp_capabilities():
    """返回当前 MCP 端点已注册的工具与 Prompt 能力清单（供独立 MCP 页面动态展示）。"""
    read_tools = [name for name, spec in _MCP_TOOLS.items() if spec.required_scope == SCOPE_MCP_READ]
    write_tools = [name for name, spec in _MCP_TOOLS.items() if spec.required_scope == SCOPE_MCP_WRITE]
    prompts = [p["name"] for p in list_mcp_prompts()]
    return {
        "protocol_version": DEFAULT_PROTOCOL_VERSION,
        "server_info": _server_info(),
        "read_tool_count": len(read_tools),
        "write_tool_count": len(write_tools),
        "prompt_count": len(prompts),
        "read_tools": read_tools,
        "write_tools": write_tools,
        "prompts": prompts,
    }


@router.post("/mcp-self-test")
async def run_mcp_self_test(db: Session = Depends(get_db)):
    """执行只读 MCP 连通性自检（不写入数据库、不消耗外部模型额度、不暴露任何 PAT）。"""
    started = time.perf_counter()
    caps = get_mcp_capabilities()
    sample = await get_market_status(db, {})
    latency_ms = max(0, int((time.perf_counter() - started) * 1000))
    return {
        "ok": True,
        "latency_ms": latency_ms,
        "protocol_version": caps["protocol_version"],
        "server_version": (caps["server_info"] or {}).get("version") or "0.1.0",
        "read_tool_count": caps["read_tool_count"],
        "write_tool_count": caps["write_tool_count"],
        "prompt_count": caps["prompt_count"],
        "sample_tool": "get_market_status",
        "sample_summary": sample.get("_summary") or "",
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/mcp-logs")
def list_mcp_logs(
    limit: int = Query(30, ge=1, le=200),
    status: str | None = Query(None),
    tool_name: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """列出近期 MCP 调用审计记录（脱敏元数据，不含密钥或明文令牌）。"""
    q = db.query(MCPCallLog)
    if status in {"ok", "error"}:
        q = q.filter(MCPCallLog.status == status)
    if tool_name and tool_name.strip():
        q = q.filter(MCPCallLog.tool_name == tool_name.strip())
    total = q.count()
    rows = q.order_by(MCPCallLog.called_at.desc(), MCPCallLog.id.desc()).limit(limit).all()
    pat_ids = {r.pat_id for r in rows if r.pat_id is not None}
    pat_names = (
        {p.id: p.name for p in db.query(PersonalAccessToken).filter(PersonalAccessToken.id.in_(pat_ids)).all()}
        if pat_ids
        else {}
    )
    return {
        "total": total,
        "items": [
            {
                "id": r.id, "pat_id": r.pat_id, "pat_prefix": r.pat_prefix,
                "pat_name": pat_names.get(r.pat_id) if r.pat_id is not None else None,
                "tool_name": r.tool_name, "status": r.status,
                "error_message": r.error_message, "args_summary": r.args_summary,
                "duration_ms": int(r.duration_ms or 0), "client_ip": r.client_ip,
                "called_at": _iso(r.called_at),
            }
            for r in rows
        ],
    }


@router.delete("/{pat_id}")
def revoke_pat(pat_id: int, db: Session = Depends(get_db)):
    """吊销 PAT(软删除:置 revoked_at，MCP 端点随即拒绝该令牌)。"""
    row = db.query(PersonalAccessToken).filter(PersonalAccessToken.id == pat_id).first()
    if not row:
        raise api_error(404, "pat_not_found", "PAT 不存在")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
    return {"ok": True, "id": pat_id}
