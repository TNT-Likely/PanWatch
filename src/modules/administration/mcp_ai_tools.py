"""PanWatch MCP tools for ai."""

from __future__ import annotations

import asyncio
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
    AIModel,
    AIService,
    AgentConfig,
)


def _model_payload(db: Session, model: AIModel, service: AIService | None) -> dict:
    from src.modules.administration.onboarding import model_fingerprint

    check = _check_record(db, "model", model.id, model_fingerprint(model, service)) if service else {
        "status": "untested",
        "tested_at": None,
    }
    return {
        "id": model.id,
        "name": model.name,
        "model": model.model,
        "service_id": model.service_id,
        "is_default": bool(model.is_default),
        "test_status": check["status"],
        "tested_at": check["tested_at"],
    }


def _service_payload(db: Session, service: AIService) -> dict:
    return {
        "id": service.id,
        "name": service.name,
        "base_url": sanitize_url(service.base_url),
        "api_key_configured": bool(service.api_key),
        "api_key_masked": mask_secret(service.api_key),
        "models": [_model_payload(db, m, service) for m in sorted(service.models, key=lambda m: m.id)],
    }


def list_ai_providers(db: Session, args: dict) -> dict:
    services = db.query(AIService).order_by(AIService.id).all()
    payload = [_service_payload(db, s) for s in services]
    default = next((m for s in payload for m in s["models"] if m["is_default"]), None)
    summary = f"AI 服务商 {len(payload)} 个，模型 {sum(len(s['models']) for s in payload)} 个。"
    summary += f" 默认模型: {default['name']}（id={default['id']}）。" if default else " 未设置默认模型，Agent 会回退到第一个模型。"
    return _ok(
        summary,
        {
            "services": payload,
            "default_model_id": default["id"] if default else None,
            "notes": [
                "api_key 只返回掩码；base_url 去掉了用户名、查询参数和疑似密钥的路径段。",
                "test_status: passed/failed=最近一次测试结果，stale=测试后配置已改需重测，untested=从未测试。",
            ],
        },
    )


def _get_model(db: Session, args: dict) -> AIModel:
    model_id = positive_int(args.get("model_id"), "model_id")
    model = db.query(AIModel).filter(AIModel.id == model_id).first()
    if model is None:
        raise McpToolError(f"AI 模型不存在: id={model_id}")
    return model


def _get_service(db: Session, args: dict) -> AIService:
    service_id = positive_int(args.get("service_id"), "service_id")
    service = db.query(AIService).filter(AIService.id == service_id).first()
    if service is None:
        raise McpToolError(f"AI 服务商不存在: id={service_id}")
    return service


def set_default_ai_model(db: Session, args: dict) -> dict:
    model = _get_model(db, args)
    db.query(AIModel).update({"is_default": False})
    model.is_default = True
    db.commit()
    return _ok(f"默认模型已设为 {model.name}（id={model.id}）。", {"model": _model_payload(db, model, model.service)})


async def test_ai_model(db: Session, args: dict) -> dict:
    from src.modules.administration.onboarding import model_fingerprint, record_check
    from src.platform.ai.ai_client import AIClient
    from src.platform.ai.errors import classify_ai_service_error

    model = _get_model(db, args)
    service = db.query(AIService).filter(AIService.id == model.service_id).first()
    if service is None:
        raise McpToolError("关联的服务商不存在")
    identity = model_fingerprint(model, service)
    started = time.perf_counter()
    try:
        client = AIClient(base_url=service.base_url, api_key=service.api_key, model=model.model)
        reply = await asyncio.wait_for(
            client.chat(
                system_prompt="You are a helpful assistant.",
                user_content="Say 'OK' in one word.",
                temperature=None,
            ),
            timeout=90,
        )
        if not str(reply or "").strip():
            raise ValueError("Empty model test response")
    except Exception as exc:  # noqa: BLE001 - reported to the caller, redacted
        record_check(db, "model", model.id, identity, False)
        if isinstance(exc, asyncio.TimeoutError):
            code, message = "ai_timeout", "测试超时（90 秒）"
        else:
            descriptor = classify_ai_service_error(exc)
            code, message = descriptor.code, "AI 模型请求失败"
        return _ok(
            f"测试连接失败：{message}",
            {
                "ok": False,
                "model_id": model.id,
                "error_code": code,
                "error": message,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            },
        )
    record_check(db, "model", model.id, identity, True)
    return _ok(
        f"测试连接成功：{model.name}。",
        {
            "ok": True,
            "model_id": model.id,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        },
    )


def _validate_base_url(value: str) -> str:
    text = value.strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        parts = None
    if parts is None or parts.scheme not in {"http", "https"} or not parts.netloc:
        raise McpToolError("base_url 必须是 http(s) 地址，例如 https://api.openai.com/v1")
    if parts.username or parts.password:
        raise McpToolError("base_url 不能带用户名密码，请把密钥填在 api_key")
    return text


def _api_key_arg(args: dict) -> str | None:
    if "api_key" not in args or args["api_key"] is None:
        return None
    value = args["api_key"]
    if not isinstance(value, str):
        raise McpToolError("api_key 必须是字符串")
    value = value.strip()
    if any(ch.isspace() for ch in value) or len(value) > 1024:
        raise McpToolError("api_key 不能包含空白且不超过 1024 字符")
    return value


def create_ai_provider(db: Session, args: dict) -> dict:
    name = _opt_str(args, "name", max_len=100)
    base_url = _opt_str(args, "base_url", max_len=500)
    if not name or not base_url:
        raise McpToolError("请提供 name 和 base_url")
    service = AIService(name=name, base_url=_validate_base_url(base_url), api_key=_api_key_arg(args) or "")
    db.add(service)
    db.commit()
    db.refresh(service)
    return _ok(f"已添加服务商 {service.name}（id={service.id}）。接着用 create_ai_model 添加模型。", {"service": _service_payload(db, service)})


def update_ai_provider(db: Session, args: dict) -> dict:
    service = _get_service(db, args)
    name = _opt_str(args, "name", max_len=100)
    base_url = _opt_str(args, "base_url", max_len=500)
    api_key = _api_key_arg(args)
    clear = parse_bool(args.get("clear_api_key"), False)
    if api_key and clear:
        raise McpToolError("api_key 与 clear_api_key 不能同时提供")
    if base_url is not None:
        base_url = _validate_base_url(base_url)
        old_origin = sanitize_url(service.base_url)
        new_origin = sanitize_url(base_url)
        if (
            old_origin != new_origin
            and service.api_key
            and api_key is None
            and not clear
            and not parse_bool(args.get("confirm_keep_api_key"), False)
        ):
            raise McpToolError(
                "base_url 的源地址已变更，原 API Key 会被发往新地址。请同时传新的 api_key，"
                "或确认无误后传 confirm_keep_api_key=true"
            )
    if name is None and base_url is None and api_key is None and not clear:
        raise McpToolError("至少提供 name、base_url、api_key 或 clear_api_key 之一")
    if name is not None:
        service.name = name
    if base_url is not None:
        service.base_url = base_url
    if api_key is not None:
        service.api_key = api_key
    if clear:
        service.api_key = ""
    db.commit()
    db.refresh(service)
    return _ok(f"已更新服务商 {service.name}（id={service.id}）。", {"service": _service_payload(db, service)})


def delete_ai_provider(db: Session, args: dict) -> dict:
    service = _get_service(db, args)
    model_ids = [m.id for m in service.models]
    affected = [
        a.name for a in db.query(AgentConfig).filter(AgentConfig.ai_model_id.in_(model_ids)).all()
    ] if model_ids else []
    name, sid = service.name, service.id
    db.delete(service)
    db.commit()
    return _ok(
        f"已删除服务商 {name}（id={sid}）及其 {len(model_ids)} 个模型。",
        {
            "deleted_service_id": sid,
            "deleted_model_ids": model_ids,
            "agents_using_deleted_models": affected,
            "note": "这些 Agent 之后会改用默认模型。" if affected else "",
        },
    )


def create_ai_model(db: Session, args: dict) -> dict:
    service = _get_service(db, args)
    model_name = _opt_str(args, "model", max_len=200)
    if not model_name:
        raise McpToolError("请提供 model（实际模型标识，如 gpt-4o-mini）")
    display = _opt_str(args, "name", max_len=100) or model_name
    is_default = parse_bool(args.get("is_default"), False)
    if is_default:
        db.query(AIModel).update({"is_default": False})
    model = AIModel(name=display, service_id=service.id, model=model_name, is_default=is_default)
    db.add(model)
    db.commit()
    db.refresh(model)
    return _ok(f"已添加模型 {model.name}（id={model.id}）。可用 test_ai_model 测试连接。", {"model": _model_payload(db, model, service)})


def update_ai_model(db: Session, args: dict) -> dict:
    model = _get_model(db, args)
    name = _opt_str(args, "name", max_len=100)
    model_name = _opt_str(args, "model", max_len=200)
    service = None
    if args.get("service_id") is not None:
        service = _get_service(db, args)
    if name is None and model_name is None and service is None:
        raise McpToolError("至少提供 name、model 或 service_id 之一；设默认请用 set_default_ai_model")
    if name is not None:
        model.name = name
    if model_name is not None:
        model.model = model_name
    if service is not None:
        model.service_id = service.id
    db.commit()
    db.refresh(model)
    return _ok(f"已更新模型 {model.name}（id={model.id}）。", {"model": _model_payload(db, model, model.service)})


def delete_ai_model(db: Session, args: dict) -> dict:
    model = _get_model(db, args)
    affected = [a.name for a in db.query(AgentConfig).filter(AgentConfig.ai_model_id == model.id).all()]
    was_default = bool(model.is_default)
    mid, name = model.id, model.name
    db.delete(model)
    db.commit()
    notes = []
    if affected:
        notes.append("这些 Agent 之后会改用默认模型。")
    if was_default:
        notes.append("删除的是默认模型，请用 set_default_ai_model 重新指定。")
    return _ok(
        f"已删除模型 {name}（id={mid}）。",
        {"deleted_model_id": mid, "was_default": was_default, "agents_using_it": affected, "notes": notes},
    )


_ID = {"type": "integer", "minimum": 1}


_SECRET_NOTE = "密钥只写不回读，返回只含掩码。"


TOOLS = [
    tool(
        "list_ai_providers",
        "列出 AI 服务商和模型：名称、是否默认、最近一次测试状态、是否已配置密钥。不返回 API Key 明文，base_url 已脱敏。",
        {},
    ),
    tool("set_default_ai_model", "把某个模型设为默认（需 mcp:write）。", {"model_id": _ID}, ["model_id"]),
    tool(
        "test_ai_model",
        "对某个模型发一次最小请求测试连接（需 mcp:write，会消耗少量额度），返回成功或失败原因。结果同步到网页的测试状态。",
        {"model_id": _ID},
        ["model_id"],
    ),
    tool(
        "create_ai_provider",
        f"添加 AI 服务商（需 mcp:write）。{_SECRET_NOTE}",
        {
            "name": {"type": "string"},
            "base_url": {"type": "string", "description": "OpenAI 兼容地址，如 https://api.deepseek.com/v1"},
            "api_key": {"type": "string", "description": "只写"},
        },
        ["name", "base_url"],
    ),
    tool(
        "update_ai_provider",
        f"修改 AI 服务商（需 mcp:write）。不传 api_key 则保留原密钥；换 base_url 主机且不换密钥时需 confirm_keep_api_key=true。{_SECRET_NOTE}",
        {
            "service_id": _ID,
            "name": {"type": "string"},
            "base_url": {"type": "string"},
            "api_key": {"type": "string", "description": "只写"},
            "clear_api_key": {"type": "boolean", "default": False},
            "confirm_keep_api_key": {"type": "boolean", "default": False},
        },
        ["service_id"],
    ),
    tool("delete_ai_provider", "删除 AI 服务商及其全部模型（需 mcp:write）。", {"service_id": _ID}, ["service_id"]),
    tool(
        "create_ai_model",
        "在服务商下添加模型（需 mcp:write）。",
        {
            "service_id": _ID,
            "model": {"type": "string", "description": "实际模型标识，如 deepseek-chat"},
            "name": {"type": "string", "description": "显示名，默认同 model"},
            "is_default": {"type": "boolean", "default": False},
        },
        ["service_id", "model"],
    ),
    tool(
        "update_ai_model",
        "修改模型显示名、模型标识或所属服务商（需 mcp:write）。设默认请用 set_default_ai_model。",
        {"model_id": _ID, "name": {"type": "string"}, "model": {"type": "string"}, "service_id": _ID},
        ["model_id"],
    ),
    tool("delete_ai_model", "删除模型（需 mcp:write）。", {"model_id": _ID}, ["model_id"]),
]

HANDLERS = {
    "list_ai_providers": list_ai_providers,
    "set_default_ai_model": set_default_ai_model,
    "test_ai_model": test_ai_model,
    "create_ai_provider": create_ai_provider,
    "update_ai_provider": update_ai_provider,
    "delete_ai_provider": delete_ai_provider,
    "create_ai_model": create_ai_model,
    "update_ai_model": update_ai_model,
    "delete_ai_model": delete_ai_model,
}
WRITE_TOOL_NAMES = HANDLERS.keys() - {'list_ai_providers'}
