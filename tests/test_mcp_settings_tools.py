import asyncio
import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.modules.administration import mcp_settings_tools as cfg
from src.modules.administration.api import mcp as mcp_api
from src.modules.administration.api import pats as pats_api
from src.platform.persistence.database import Base, get_db
from src.platform.persistence.models import (
    AgentConfig,
    AgentRun,
    AIModel,
    AIService,
    AnalysisHistory,
    AppSettings,
    MCPCallLog,
    NotifyChannel,
    Stock,
    StockAgent,
    StockSuggestion,
)

# Fake values only. They look like real secrets so the leak checks mean something.
AI_KEY = "sk-test-0123456789abcdefFAKEKEY"
LARK_TOKEN = "0a1b2c3d-4e5f-6789-abcd-ef0123456789"
WECOM_KEY = "fake-wecom-key-00000000-1111"
PROXY_PASSWORD = "proxyPassw0rd"


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine)

    def _db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(mcp_api, "SessionLocal", TestSession)
    from src.modules.automation import agent_runs

    monkeypatch.setattr(agent_runs, "SessionLocal", TestSession)

    app = FastAPI()
    app.include_router(pats_api.router, prefix="/api/pats")
    app.include_router(mcp_api.router, prefix="/mcp")
    app.dependency_overrides[get_db] = _db
    client = TestClient(app)

    db = TestSession()
    service = AIService(name="DeepSeek", base_url="https://api.deepseek.com/v1", api_key=AI_KEY)
    db.add(service)
    db.flush()
    db.add(AIModel(name="DeepSeek Chat", service_id=service.id, model="deepseek-chat", is_default=True))
    db.add(AIModel(name="Reasoner", service_id=service.id, model="deepseek-reasoner", is_default=False))
    db.add(NotifyChannel(name="飞书测试群", type="lark", config={"webhook_token": LARK_TOKEN}, enabled=True, is_default=True))
    db.add(NotifyChannel(name="企微", type="wecom", config={"webhook_key": WECOM_KEY}, enabled=False, is_default=False))
    db.add(AppSettings(key="http_proxy", value=f"http://user:{PROXY_PASSWORD}@proxy.example.test:7890", description=""))
    for order, (name, label, enabled, schedule) in enumerate(
        [
            ("premarket_outlook", "盘前分析", True, "0 9 * * 1-5"),
            ("intraday_monitor", "盘中监测", False, "*/5 9-15 * * 1-5"),
            ("daily_report", "收盘复盘", True, "30 15 * * 1-5"),
            ("tradingagents", "TradingAgents 深度分析", False, ""),
        ]
    ):
        db.add(
            AgentConfig(
                name=name,
                display_name=label,
                kind="workflow",
                visible=True,
                enabled=enabled,
                schedule=schedule,
                display_order=order * 10,
                notify_channel_ids=[],
            )
        )
    stock = Stock(symbol="600519", name="贵州茅台", market="CN")
    db.add(stock)
    db.flush()
    db.add(StockAgent(stock_id=stock.id, agent_name="daily_report"))
    db.add(StockAgent(stock_id=stock.id, agent_name="premarket_outlook"))
    db.commit()
    db.close()
    return client, TestSession


def _token(client, scopes) -> str:
    response = client.post("/api/pats", json={"name": "cfg", "scopes": list(scopes)})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _rpc(client, token, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    response = client.post("/mcp", json=body, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    return response


def _call_raw(client, token, name, arguments=None):
    return _rpc(client, token, "tools/call", {"name": name, "arguments": arguments or {}})


def _assert_no_secrets(text: str):
    for secret in (AI_KEY, LARK_TOKEN, WECOM_KEY, PROXY_PASSWORD):
        assert secret not in text, f"secret leaked: {secret[:6]}…"


def _call(client, token, name, arguments=None) -> dict:
    response = _call_raw(client, token, name, arguments)
    _assert_no_secrets(response.text)
    result = response.json()["result"]
    text = result["content"][0]["text"]
    assert result["isError"] is False, text
    return json.loads(text.split("\n", 1)[1])


def _call_error(client, token, name, arguments=None) -> str:
    response = _call_raw(client, token, name, arguments)
    _assert_no_secrets(response.text)
    result = response.json()["result"]
    assert result["isError"] is True, result
    return result["content"][0]["text"]


@pytest.fixture()
def tokens(env):
    client, _ = env
    return _token(client, ["mcp:read"]), _token(client, ["mcp:read", "mcp:write"])


def test_system_settings_read_masks_proxy_and_round_trips(env, tokens):
    client, _ = env
    _, write = tokens
    data = _call(client, write, "get_system_settings")
    assert data["timezone_editable"] is False and data["execution_timezone"]
    by_key = {s["key"]: s for s in data["settings"]}
    assert {"notify_quiet_hours", "notify_retry_attempts", "http_proxy", "panwatch_base_url", "ui_language"} <= set(by_key)
    assert by_key["http_proxy"]["value"] == "****"

    saved = _call(client, write, "update_system_setting", {"setting": "notify_quiet_hours", "value": "23:00-07:00"})
    assert saved["setting"]["value"] == "23:00-07:00"
    again = {s["key"]: s for s in _call(client, write, "get_system_settings")["settings"]}
    assert again["notify_quiet_hours"]["value"] == "23:00-07:00"
    assert again["notify_quiet_hours"]["source"] == "saved"

    assert "时间无效" in _call_error(client, write, "update_system_setting", {"setting": "notify_quiet_hours", "value": "25:00-07:00"})
    assert "HH:MM" in _call_error(client, write, "update_system_setting", {"setting": "notify_quiet_hours", "value": "night"})
    assert "不支持" in _call_error(client, write, "update_system_setting", {"setting": "app_timezone", "value": "UTC"})
    assert "ui_language" in _call_error(client, write, "update_system_setting", {"setting": "ui_language", "value": "fr"})
    cleared = _call(client, write, "update_system_setting", {"setting": "notify_quiet_hours", "value": ""})
    assert cleared["setting"]["value"] == ""


def test_access_tokens_list_has_no_plaintext(env, tokens):
    client, _ = env
    read, write = tokens
    response = _call_raw(client, read, "list_access_tokens")
    assert read not in response.text and write not in response.text
    items = _call(client, read, "list_access_tokens")["tokens"]
    assert {tuple(i["scopes"]) for i in items} == {("mcp:read",), ("mcp:read", "mcp:write")}
    assert all(i["prefix"].startswith("pwmcp_") and "***" not in i["prefix"] for i in items)


def test_scope_and_audit(env, tokens):
    client, session = env
    read, writer = tokens
    read_names = {tool["name"] for tool in _rpc(client, read, "tools/list").json()["result"]["tools"]}
    write_names = {tool["name"] for tool in _rpc(client, writer, "tools/list").json()["result"]["tools"]}
    assert 'get_system_settings' in read_names
    assert not (cfg.WRITE_TOOL_NAMES & read_names)
    assert cfg.WRITE_TOOL_NAMES <= write_names
    assert _call_raw(client, read, 'update_system_setting', {"api_key": AI_KEY}).json()["error"]["code"] == -32001
    with session() as db:
        row = db.query(MCPCallLog).one()
        assert row.args_summary is None
        assert row.error_message == "mcp:write required"
