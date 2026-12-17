"""Tests for UI-driven AI thinking controls, proxy modes, capability failover, and migration v152."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openai import BadRequestError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.modules.administration.api import providers
from src.modules.automation.api import templates
from src.platform.ai.ai_client import AIClient
from src.platform.ai.ai_failover import build_failover_client, clear_ai_failover_state, preview_failover_chain
from src.platform.ai.reasoning import (
    apply_thinking_kwargs,
    candidate_protocols,
    clear_thinking_cache,
    extract_reasoning_info,
    is_thinking_param_error,
    remember_protocol,
    resolve_thinking_mode,
)
from src.platform.persistence.database import Base, get_db
from src.platform.persistence.migrations import _m152_ai_model_runtime_options
from src.platform.persistence.models import AIModel, AIService


def _session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _bad_request(msg: str) -> BadRequestError:
    return BadRequestError(msg, response=httpx.Response(400, request=httpx.Request("POST", "https://fixture.test")), body=None)


def test_migration_v152_upgrades_legacy_tables_idempotently():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE ai_services (id INTEGER PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL, api_key TEXT)"))
        conn.execute(text("CREATE TABLE ai_models (id INTEGER PRIMARY KEY, name TEXT NOT NULL, service_id INTEGER NOT NULL, model TEXT NOT NULL, is_default INTEGER)"))
        conn.execute(text("INSERT INTO ai_services (id, name, base_url, api_key) VALUES (1, 'Legacy', 'https://example.test/v1', 'k')"))
        conn.execute(text("INSERT INTO ai_models (id, name, service_id, model, is_default) VALUES (1, 'M', 1, 'glm-5.3-flash', 1)"))
        _m152_ai_model_runtime_options(conn)
        _m152_ai_model_runtime_options(conn)
        svc = conn.execute(text("SELECT proxy_mode FROM ai_services WHERE id=1")).fetchone()
        mdl = conn.execute(text("SELECT model_type, thinking_mode, thinking_protocol, allow_failover, failover_priority, request_timeout_seconds FROM ai_models WHERE id=1")).fetchone()
    assert svc == ("inherit",)
    assert mdl == ("chat", "default", "auto", 1, 100, None)


def test_reasoning_protocol_negotiation_and_silent_ignore_detection():
    clear_thinking_cache()
    # Model name never triggers implicit thinking params when thinking_mode == 'default'
    assert resolve_thinking_mode("default") == "default"
    assert candidate_protocols("https://api.example.test/v1", "glm-5.3-flash", "default") == [None]
    assert apply_thinking_kwargs({"model": "glm-5.3-flash"}, None, "default") == {"model": "glm-5.3-flash"}

    # Explicit 'off' tries enable_thinking -> openai_reasoning -> zhipu_thinking -> bare
    order = candidate_protocols("https://api.example.test/v1", "DeepSeek-V4-Flash", "off", "auto")
    assert order == ["enable_thinking", "openai_reasoning", "zhipu_thinking", None]
    assert apply_thinking_kwargs({"model": "m"}, "enable_thinking", "off")["extra_body"] == {"enable_thinking": False}
    assert apply_thinking_kwargs({"model": "m"}, "zhipu_thinking", "off")["extra_body"] == {"thinking": {"type": "disabled"}}
    assert apply_thinking_kwargs({"model": "m"}, "openai_reasoning", "low")["reasoning_effort"] == "low"

    # Rejecting enable_thinking caches rejection and advances to openai_reasoning
    remember_protocol("https://api.example.test/v1", "DeepSeek-V4-Flash", "off", "enable_thinking", rejected=True)
    assert candidate_protocols("https://api.example.test/v1", "DeepSeek-V4-Flash", "off", "auto")[0] == "openai_reasoning"

    # Extract reasoning_content and completion_tokens_details.reasoning_tokens
    msg = SimpleNamespace(content="ok", reasoning_content="long chain of thought")
    usage = SimpleNamespace(completion_tokens_details=SimpleNamespace(reasoning_tokens=420))
    info = extract_reasoning_info(msg, usage)
    assert info["reasoning_tokens"] == 420 and info["has_reasoning_content"] is True


def test_known_endpoints_try_documented_thinking_controls():
    assert candidate_protocols("https://api.deepseek.com/v1", "model", "off")[0] == "openai_reasoning"
    assert candidate_protocols("https://open.bigmodel.cn/api/paas/v4", "model", "low")[0] == "openai_reasoning"
    assert candidate_protocols("https://open.bigmodel.cn/api/paas/v4", "model", "on")[0] == "zhipu_thinking"
    assert candidate_protocols("https://api.siliconflow.cn/v1", "model", "off")[0] == "enable_thinking"
    assert candidate_protocols("https://api.deepseek.com/v1", "model", "off", "enable_thinking") == ["enable_thinking", None]


def test_localized_thinking_negotiation_requires_a_thinking_parameter_error():
    assert is_thinking_param_error(_bad_request("该模型始终思考，不支持关闭思考"))
    assert is_thinking_param_error(_bad_request("reasoning_effort 参数非法"))
    assert not is_thinking_param_error(_bad_request("最大输出参数有误"))
    assert not is_thinking_param_error(_bad_request("Invalid value for max_tokens"))
    assert not is_thinking_param_error(_bad_request("reasoning_content is required with tool_calls"))


def test_ai_client_proxy_mode_direct_bypasses_env_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://192.168.3.202:7890")
    monkeypatch.setenv("HTTPS_PROXY", "http://192.168.3.202:7890")
    direct = AIClient("https://api.siliconflow.cn/v1", "k", "m", proxy="http://192.168.3.202:7890", proxy_mode="direct")
    assert direct.proxy_mode == "direct"
    assert direct.client._client._trust_env is False
    asyncio.run(direct.client.close())

    forced = AIClient("https://api.openai.com/v1", "k", "m", proxy="http://192.168.3.202:7890", proxy_mode="proxy")
    assert forced.proxy_mode == "proxy"
    assert forced.client._client._trust_env is False
    asyncio.run(forced.client.close())


def test_ai_client_chat_negotiates_thinking_on_400_and_silent_reasoning():
    clear_thinking_cache()
    client = AIClient("https://provider.test/v1", "k", "DeepSeek-V4-Flash", thinking_mode="off", thinking_protocol="auto")
    sent = []

    async def fake_create(**kwargs):
        sent.append(kwargs)
        if kwargs.get("extra_body", {}).get("enable_thinking") is False:
            raise _bad_request("unknown parameter: enable_thinking")
        if kwargs.get("reasoning_effort") == "none":
            raise _bad_request("invalid value 'none' for reasoning_effort")
        return SimpleNamespace(
            model="DeepSeek-V4-Flash",
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            choices=[SimpleNamespace(message=SimpleNamespace(content="OK"))],
        )

    client.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(side_effect=fake_create))))
    reply = asyncio.run(client.chat("sys", "hi", temperature=None))
    assert reply == "OK"
    assert sent[0]["extra_body"] == {"enable_thinking": False}
    assert sent[1]["reasoning_effort"] == "none"
    assert sent[2]["reasoning_effort"] == "low"
    assert client.last_thinking_protocol == "openai_reasoning"
    assert client.last_requested_thinking_mode == "low"
    assert "openai_reasoning" not in candidate_protocols(client.base_url, client.model, "off")


def test_failover_filters_vision_specialized_disabled_and_respects_priority():
    clear_ai_failover_state()
    db = _session()
    s1 = AIService(name="SiliconFlow", base_url="https://api.siliconflow.cn/v1", api_key="k1", proxy_mode="direct")
    s2 = AIService(name="Zhipu", base_url="https://open.bigmodel.cn/api/paas/v4", api_key="k2", proxy_mode="direct")
    s3 = AIService(name="DeepSeek", base_url="https://api.deepseek.com/v1", api_key="k3", proxy_mode="inherit")
    db.add_all([s1, s2, s3])
    db.commit()

    # Intentionally give vision model the smallest id (simulating real glm-4v-flash id=6)
    vision = AIModel(name="glm-4v-flash", service_id=s2.id, model="glm-4v-flash", model_type="vision", allow_failover=True, failover_priority=1)
    image = AIModel(name="gpt-image-2", service_id=s1.id, model="gpt-image-2", model_type="specialized", allow_failover=True, failover_priority=2)
    excluded = AIModel(name="no-failover", service_id=s1.id, model="slow-chat", model_type="chat", allow_failover=False, failover_priority=3)
    primary = AIModel(name="V4-Flash", service_id=s1.id, model="DeepSeek-V4-Flash", is_default=True, model_type="chat", thinking_mode="off", failover_priority=100, request_timeout_seconds=150)
    backup_low = AIModel(name="BackupLow", service_id=s3.id, model="deepseek-v4-pro", model_type="chat", allow_failover=True, failover_priority=50)
    backup_high = AIModel(name="BackupHigh", service_id=s3.id, model="deepseek-v4-flash", model_type="chat", allow_failover=True, failover_priority=10)
    db.add_all([vision, image, excluded, primary, backup_low, backup_high])
    db.commit()

    fc = build_failover_client(primary, s1, db=db, purpose="research")
    labels = [lbl for _, lbl in fc.candidates]
    assert labels == [
        "SiliconFlow/DeepSeek-V4-Flash",
        "DeepSeek/deepseek-v4-flash",
        "DeepSeek/deepseek-v4-pro",
    ]
    assert fc.candidates[0][0].thinking_mode == "off"
    assert fc.candidates[0][0].proxy_mode == "direct"
    assert fc.candidates[0][0].request_timeout_seconds == 150

    preview = preview_failover_chain(db, purpose="research")
    assert [item["label"] for item in preview] == labels
    assert preview[0]["is_primary"] is True

    # Vision purpose allows vision models
    vision_preview = preview_failover_chain(db, purpose="vision")
    assert any(item["model"] == "glm-4v-flash" for item in vision_preview)
    db.close()


def test_providers_api_and_templates_preserve_new_model_and_service_options(monkeypatch):
    clear_thinking_cache()
    db = _session()
    app = FastAPI()
    app.include_router(providers.router, prefix="/api/providers")
    app.include_router(templates.router, prefix="/api/templates")

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)

    svc = client.post("/api/providers/services", json={
        "name": "SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key": "sk-test",
        "proxy_mode": "direct",
    })
    assert svc.status_code == 200
    assert svc.json()["proxy_mode"] == "direct"
    svc_id = svc.json()["id"]

    m1 = client.post("/api/providers/models", json={
        "name": "DeepSeek-V4-Flash",
        "service_id": svc_id,
        "model": "deepseek-ai/DeepSeek-V4-Flash",
        "is_default": True,
        "model_type": "chat",
        "thinking_mode": "off",
        "thinking_protocol": "enable_thinking",
        "allow_failover": True,
        "failover_priority": 10,
        "request_timeout_seconds": 180,
    })
    assert m1.status_code == 200
    body = m1.json()
    assert body["thinking_mode"] == "off"
    assert body["thinking_protocol"] == "enable_thinking"
    assert body["failover_priority"] == 10
    assert body["request_timeout_seconds"] == 180

    # Test model endpoint distinguishes applying off from low or bare fallbacks.
    wire_modes = iter(["off", "low", "default"])

    async def fake_chat(self, **kwargs):
        self.last_requested_thinking_mode = next(wire_modes)
        self.last_thinking_protocol = "enable_thinking" if self.last_requested_thinking_mode != "default" else None
        self.last_reasoning_info = {"reasoning_tokens": 0, "reasoning_chars": 0, "has_reasoning_content": False}
        return "OK"

    monkeypatch.setattr(AIClient, "chat", fake_chat)
    tested = client.post(f"/api/providers/models/{body['id']}/test")
    assert tested.status_code == 200
    tjson = tested.json()
    assert tjson["ok"] is True and tjson["thinking_effective"] is True and tjson["effective_protocol"] == "enable_thinking"
    for _fallback in range(2):
        tjson = client.post(f"/api/providers/models/{body['id']}/test").json()
        assert tjson["ok"] is True and tjson["thinking_effective"] is False

    # Failover preview endpoint
    preview = client.get("/api/providers/failover-preview?purpose=research")
    assert preview.status_code == 200
    assert preview.json()["chain"][0]["label"] == "SiliconFlow/deepseek-ai/DeepSeek-V4-Flash"

    # Export/import preserves all new fields
    exported = client.get("/api/templates/export?modules=ai").json()
    assert exported["ai_services"][0]["proxy_mode"] == "direct"
    assert exported["ai_services"][0]["models"][0]["thinking_mode"] == "off"
    assert exported["ai_services"][0]["models"][0]["request_timeout_seconds"] == 180
    db.close()
