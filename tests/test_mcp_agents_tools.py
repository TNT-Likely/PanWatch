import asyncio
import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.modules.administration import mcp_agents_tools as cfg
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


def test_list_and_update_agents(env, tokens):
    client, _ = env
    read, write = tokens
    data = _call(client, read, "list_agents")
    agents = {a["name"]: a for a in data["agents"]}
    assert {"premarket_outlook", "intraday_monitor", "daily_report", "tradingagents"} <= set(agents)
    daily = agents["daily_report"]
    assert daily["enabled"] is True and daily["schedule"] == "30 15 * * 1-5" and daily["timezone"]
    assert daily["notify_source"] == "default"
    assert daily["effective_notify_channels"][0]["name"] == "飞书测试群"
    assert daily["bound_stock_count"] == 1 and daily["last_run"] is None

    assert "cron" in _call_error(client, write, "update_agent", {"agent_name": "daily_report", "schedule": "every day"})
    updated = _call(client, write, "update_agent", {"agent_name": "daily_report", "schedule": "0 16 * * 1-5", "bind_channel_ids": [2]})
    assert updated["agent"]["schedule"] == "0 16 * * 1-5"
    assert updated["agent"]["notify_channel_ids"] == [2]
    assert updated["agent"]["notify_source"] == "agent"
    assert any("停用" in w for w in updated["agent"]["warnings"])  # channel 2 is disabled
    cleared = _call(client, write, "update_agent", {"agent_name": "daily_report", "unbind_channel_ids": [2]})
    assert cleared["agent"]["notify_channel_ids"] == [] and cleared["agent"]["notify_source"] == "default"
    assert "不存在" in _call_error(client, write, "update_agent", {"agent_name": "daily_report", "bind_channel_ids": [99]})
    off = _call(client, write, "update_agent", {"agent_name": "intraday_monitor", "enabled": True})
    assert off["agent"]["enabled"] is True


def test_trigger_agent_then_read_run(env, tokens, monkeypatch):
    client, TestSession = env
    _, write = tokens
    calls = []

    async def fake_trigger(agent_name, trace_id=None):
        from src.modules.automation.agent_runs import record_agent_run

        calls.append((agent_name, trace_id))
        db = TestSession()
        try:
            db.commit()
        finally:
            db.close()
        record_agent_run(agent_name=agent_name, status="success", result="# 复盘\n茅台持有", trace_id=trace_id, trigger_source="manual", notify_attempted=True, notify_sent=True)
        return "# 复盘\n茅台持有"

    def run_now(factory, name):
        thread = threading.Thread(target=lambda: asyncio.run(factory()))
        thread.start()
        thread.join()

    monkeypatch.setattr(cfg, "_resolve_trigger", lambda: fake_trigger)
    monkeypatch.setattr(cfg, "_spawn", run_now)

    assert "未启用" in _call_error(client, write, "trigger_agent", {"agent_name": "intraday_monitor"})
    _call(client, write, "update_agent", {"agent_name": "intraday_monitor", "enabled": True})
    assert "没有绑定自选股" in _call_error(client, write, "trigger_agent", {"agent_name": "intraday_monitor"})

    accepted = _call(client, write, "trigger_agent", {"agent_name": "daily_report"})
    assert accepted["accepted"] is True
    trace = accepted["trace_id"]
    assert trace.startswith("mcp-daily_report-") and calls == [("daily_report", trace)]

    run = _call(client, write, "get_agent_run", {"trace_id": trace})["run"]
    assert run["status"] == "success" and run["notify_sent"] is True and "茅台持有" in run["result"]
    agents = {a["name"]: a for a in _call(client, write, "list_agents")["agents"]}
    assert agents["daily_report"]["last_run"]["trace_id"] == trace



def test_trigger_does_not_double_run(env, tokens, monkeypatch):
    client, TestSession = env
    _, write = tokens
    spawned = []
    monkeypatch.setattr(cfg, "_spawn", lambda factory, name: spawned.append(name))
    first = _call(client, write, "trigger_agent", {"agent_name": "premarket_outlook"})
    assert first["accepted"] is True and len(spawned) == 1
    run = _call(client, write, "get_agent_run", {"trace_id": first["trace_id"]})["run"]
    assert run["status"] == "running"
    second = _call(client, write, "trigger_agent", {"agent_name": "premarket_outlook"})
    assert second["accepted"] is False and len(spawned) == 1
    third = _call(client, write, "trigger_agent", {"agent_name": "premarket_outlook", "force": True})
    assert third["accepted"] is True and len(spawned) == 2


def test_trigger_failure_is_recorded_without_secrets(env, tokens, monkeypatch):
    client, _ = env
    _, write = tokens

    async def broken(agent_name, trace_id=None):
        raise RuntimeError(f"boom calling https://x.example/?key={AI_KEY}")

    def run_now(factory, name):
        thread = threading.Thread(target=lambda: asyncio.run(factory()))
        thread.start()
        thread.join()

    monkeypatch.setattr(cfg, "_resolve_trigger", lambda: broken)
    monkeypatch.setattr(cfg, "_spawn", run_now)
    trace = _call(client, write, "trigger_agent", {"agent_name": "daily_report"})["trace_id"]
    run = _call(client, write, "get_agent_run", {"trace_id": trace})["run"]
    assert run["status"] == "failed" and run["error"]


def test_scope_and_audit(env, tokens):
    client, session = env
    read, writer = tokens
    read_names = {tool["name"] for tool in _rpc(client, read, "tools/list").json()["result"]["tools"]}
    write_names = {tool["name"] for tool in _rpc(client, writer, "tools/list").json()["result"]["tools"]}
    assert 'list_agents' in read_names
    assert not (cfg.WRITE_TOOL_NAMES & read_names)
    assert cfg.WRITE_TOOL_NAMES <= write_names
    assert _call_raw(client, read, 'update_agent', {"api_key": AI_KEY}).json()["error"]["code"] == -32001
    with session() as db:
        row = db.query(MCPCallLog).one()
        assert row.args_summary is None
        assert row.error_message == "mcp:write required"
