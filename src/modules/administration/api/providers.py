import time
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.platform.ai.ai_client import AIClient
from src.platform.ai.ai_failover import preview_failover_chain
from src.platform.persistence.database import get_db
from src.platform.persistence.models import AIModel, AIService, AppSettings
from src.platform.runtime.config import Settings
from src.web.errors import ai_api_error, api_error

router = APIRouter()

ProxyMode = Literal["inherit", "direct", "proxy"]
ModelType = Literal["chat", "vision", "specialized"]
ThinkingMode = Literal["default", "off", "low", "on"]
ThinkingProtocol = Literal["auto", "enable_thinking", "openai_reasoning", "zhipu_thinking"]


# --- Service ---


class ServiceCreate(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    proxy_mode: ProxyMode = "inherit"


class ServiceUpdate(BaseModel):
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    proxy_mode: ProxyMode | None = None


class ModelResponse(BaseModel):
    id: int
    name: str
    service_id: int
    model: str
    is_default: bool
    model_type: ModelType = "chat"
    thinking_mode: ThinkingMode = "default"
    thinking_protocol: ThinkingProtocol = "auto"
    allow_failover: bool = True
    failover_priority: int = 100
    request_timeout_seconds: int | None = None

    class Config:
        from_attributes = True


class ServiceResponse(BaseModel):
    id: int
    name: str
    base_url: str
    api_key: str
    proxy_mode: ProxyMode = "inherit"
    models: list[ModelResponse] = []

    class Config:
        from_attributes = True


@router.get("/services", response_model=list[ServiceResponse])
def list_services(db: Session = Depends(get_db)):
    services = db.query(AIService).order_by(AIService.id).all()
    return [_service_to_response(s) for s in services]


@router.get("/failover-preview")
def get_failover_preview(
    purpose: Literal["chat", "research", "vision"] = Query("research"),
    model_id: int | None = Query(None),
    db: Session = Depends(get_db),
):
    return {"purpose": purpose, "chain": preview_failover_chain(db, purpose=purpose, primary_model_id=model_id)}


def _service_to_response(service: AIService) -> dict:
    return {
        "id": service.id,
        "name": service.name,
        "base_url": service.base_url,
        "api_key": service.api_key or "",
        "proxy_mode": service.proxy_mode or "inherit",
        "models": [
            {
                "id": m.id,
                "name": m.name,
                "service_id": m.service_id,
                "model": m.model,
                "is_default": m.is_default,
                "model_type": m.model_type or "chat",
                "thinking_mode": m.thinking_mode or "default",
                "thinking_protocol": m.thinking_protocol or "auto",
                "allow_failover": True if m.allow_failover is None else bool(m.allow_failover),
                "failover_priority": 100 if m.failover_priority is None else int(m.failover_priority),
                "request_timeout_seconds": m.request_timeout_seconds,
            }
            for m in service.models
        ],
    }


@router.post("/services", response_model=ServiceResponse)
def create_service(body: ServiceCreate, db: Session = Depends(get_db)):
    service = AIService(**body.model_dump())
    db.add(service)
    db.commit()
    db.refresh(service)
    return _service_to_response(service)


@router.put("/services/{service_id}", response_model=ServiceResponse)
def update_service(service_id: int, body: ServiceUpdate, db: Session = Depends(get_db)):
    service = db.query(AIService).filter(AIService.id == service_id).first()
    if not service:
        raise api_error(404, "ai_service_not_found", "AI 服务商不存在")

    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(service, key, value)

    db.commit()
    db.refresh(service)
    return _service_to_response(service)


@router.delete("/services/{service_id}")
def delete_service(service_id: int, db: Session = Depends(get_db)):
    service = db.query(AIService).filter(AIService.id == service_id).first()
    if not service:
        raise api_error(404, "ai_service_not_found", "AI 服务商不存在")
    db.delete(service)
    db.commit()
    return {"ok": True}


# --- Model ---


class ModelCreate(BaseModel):
    name: str = ""
    service_id: int
    model: str
    is_default: bool = False
    model_type: ModelType = "chat"
    thinking_mode: ThinkingMode = "default"
    thinking_protocol: ThinkingProtocol = "auto"
    allow_failover: bool = True
    failover_priority: int = Field(default=100, ge=1, le=9999)
    request_timeout_seconds: int | None = Field(default=None, ge=15, le=300)


class ModelUpdate(BaseModel):
    name: str | None = None
    service_id: int | None = None
    model: str | None = None
    is_default: bool | None = None
    model_type: ModelType | None = None
    thinking_mode: ThinkingMode | None = None
    thinking_protocol: ThinkingProtocol | None = None
    allow_failover: bool | None = None
    failover_priority: int | None = Field(default=None, ge=1, le=9999)
    request_timeout_seconds: int | None = Field(default=None, ge=15, le=300)


class BatchModelItem(BaseModel):
    name: str = ""
    model: str
    is_default: bool = False
    model_type: ModelType = "chat"
    thinking_mode: ThinkingMode = "default"
    allow_failover: bool = True


class BatchModelCreate(BaseModel):
    models: list[BatchModelItem] = []


@router.get("/models", response_model=list[ModelResponse])
def list_models(db: Session = Depends(get_db)):
    return db.query(AIModel).order_by(AIModel.id).all()


@router.post("/models", response_model=ModelResponse)
def create_model(body: ModelCreate, db: Session = Depends(get_db)):
    service = db.query(AIService).filter(AIService.id == body.service_id).first()
    if not service:
        raise api_error(400, "ai_service_not_found", "AI 服务商不存在")

    if body.is_default:
        db.query(AIModel).update({"is_default": False})

    data = body.model_dump()
    if not data["name"]:
        data["name"] = data["model"]
    model = AIModel(**data)
    db.add(model)
    db.commit()
    db.refresh(model)
    return model


@router.put("/models/{model_id}", response_model=ModelResponse)
def update_model(model_id: int, body: ModelUpdate, db: Session = Depends(get_db)):
    model = db.query(AIModel).filter(AIModel.id == model_id).first()
    if not model:
        raise api_error(404, "ai_model_not_found", "AI 模型不存在")

    data = body.model_dump(exclude_unset=True)
    if data.get("is_default"):
        db.query(AIModel).update({"is_default": False})

    for key, value in data.items():
        setattr(model, key, value)

    db.commit()
    db.refresh(model)
    return model


@router.delete("/models/{model_id}")
def delete_model(model_id: int, db: Session = Depends(get_db)):
    model = db.query(AIModel).filter(AIModel.id == model_id).first()
    if not model:
        raise api_error(404, "ai_model_not_found", "AI 模型不存在")
    db.delete(model)
    db.commit()
    return {"ok": True}


@router.post("/models/{model_id}/test")
async def test_model(model_id: int, db: Session = Depends(get_db)):
    from src.modules.administration.onboarding import model_fingerprint, record_check
    model = db.query(AIModel).filter(AIModel.id == model_id).first()
    if not model:
        raise api_error(404, "ai_model_not_found", "AI 模型不存在")

    service = db.query(AIService).filter(AIService.id == model.service_id).first()
    if not service:
        raise api_error(400, "ai_model_service_not_found", "关联的服务商不存在")

    identity = model_fingerprint(model, service)

    try:
        proxy_row = db.query(AppSettings).filter(AppSettings.key == "http_proxy").first()
        proxy = (proxy_row.value if proxy_row and proxy_row.value else "").strip() or (Settings().http_proxy or "")
        client = AIClient(
            base_url=service.base_url,
            api_key=service.api_key,
            model=model.model,
            proxy=proxy,
            proxy_mode=service.proxy_mode or "inherit",
            model_type=model.model_type or "chat",
            thinking_mode=model.thinking_mode or "default",
            thinking_protocol=model.thinking_protocol or "auto",
            request_timeout_seconds=model.request_timeout_seconds,
        )
        t0 = time.monotonic()
        # 测试连通性时不下发 temperature:部分模型不接受该参数,省略更安全。
        reply = await client.chat(
            system_prompt="You are a helpful assistant.",
            user_content="Say 'OK' in one word.",
            temperature=None,
        )
        info = getattr(client, "last_reasoning_info", None) or {}
        eff_thinking_mode = getattr(client, "thinking_mode", model.thinking_mode or "default")
        eff_thinking_protocol = getattr(client, "thinking_protocol", model.thinking_protocol or "auto")
        last_protocol = getattr(client, "last_thinking_protocol", None)
        last_request_mode = getattr(client, "last_requested_thinking_mode", None)
        # 若用户显式要求关闭思考且自动协商的首选协议被服务端 200 静默忽略，顺手探测下一协议
        if (
            eff_thinking_mode == "off"
            and eff_thinking_protocol == "auto"
            and last_request_mode == "off"
            and info.get("has_reasoning_content")
            and last_protocol is not None
        ):
            t0 = time.monotonic()
            reply = await client.chat(
                system_prompt="You are a helpful assistant.",
                user_content="Say 'OK' in one word.",
                temperature=None,
            )
            info = getattr(client, "last_reasoning_info", None) or {}
            last_protocol = getattr(client, "last_thinking_protocol", None)
            last_request_mode = getattr(client, "last_requested_thinking_mode", None)
        latency_ms = int((time.monotonic() - t0) * 1000)
        if not reply.strip():
            raise ValueError("Empty model test response")
        record_check(db, "model", model.id, identity, True)
        return {
            "ok": True,
            "reply": reply.strip(),
            "latency_ms": latency_ms,
            "thinking_mode": eff_thinking_mode,
            "effective_protocol": last_protocol,
            "reasoning_tokens": int(info.get("reasoning_tokens") or 0),
            "has_reasoning_content": bool(info.get("has_reasoning_content")),
            "thinking_effective": (
                last_request_mode == "off" and not info.get("has_reasoning_content")
                if eff_thinking_mode == "off" else True
            ),
        }
    except Exception as exc:
        record_check(db, "model", model.id, identity, False)
        raise ai_api_error(exc, status_code=400) from exc


@router.post("/services/{service_id}/discover-models")
async def discover_models(service_id: int, db: Session = Depends(get_db)):
    service = db.query(AIService).filter(AIService.id == service_id).first()
    if not service:
        raise api_error(404, "ai_service_not_found", "AI 服务商不存在")
    try:
        proxy_row = db.query(AppSettings).filter(AppSettings.key == "http_proxy").first()
        proxy = (proxy_row.value if proxy_row and proxy_row.value else "").strip() or (Settings().http_proxy or "")
        client = AIClient(
            base_url=service.base_url,
            api_key=service.api_key,
            proxy=proxy,
            proxy_mode=service.proxy_mode or "inherit",
        )
        models = await client.list_models()
        return {"models": models}
    except Exception as exc:
        raise ai_api_error(exc, status_code=400) from exc


def _batch_add_models_once(service_id: int, body: BatchModelCreate, db: Session):
    service = db.query(AIService).filter(AIService.id == service_id).first()
    if not service:
        raise api_error(404, "ai_service_not_found", "AI 服务商不存在")

    existing = {m.model for m in service.models}
    added = 0
    for item in body.models:
        if not item.model or item.model in existing:
            continue
        if item.is_default:
            db.query(AIModel).update({"is_default": False})
        db.add(
            AIModel(
                name=item.name or item.model,
                service_id=service_id,
                model=item.model,
                is_default=item.is_default,
                model_type=item.model_type,
                thinking_mode=item.thinking_mode,
                allow_failover=item.allow_failover,
            )
        )
        existing.add(item.model)
        added += 1
    db.commit()
    return {"added": added}


@router.post("/services/{service_id}/models/batch")
def batch_add_models(
    service_id: int, body: BatchModelCreate, db: Session = Depends(get_db)
):
    """批量写入模型；本地 SQLite 短暂争用时重试并快速返回可读错误。"""
    for attempt in range(3):
        try:
            return _batch_add_models_once(service_id, body, db)
        except OperationalError as exc:
            db.rollback()
            message = str(exc).lower()
            locked = (
                "database is locked" in message or "database table is locked" in message
            )
            if not locked or attempt == 2:
                if locked:
                    raise api_error(409, "database_busy", "数据库正忙，请稍后重试。") from exc
                raise
            time.sleep(0.05 * (attempt + 1))
