import asyncio
import json

import pytest

from pan_investment_research import InvestmentResearch, ResearchPolicy
from pan_investment_research.prompts import ROLES, instructions
from test_research import Model, prepared


@pytest.mark.parametrize('profile', ['premarket', 'postmarket', 'intraday'])
@pytest.mark.parametrize('role', list(ROLES))
def test_notes_authoring_guidance_matches_the_role_and_session_schema(role, profile):
    text = instructions(role, profile)
    allowed = role == 'strategy' and profile != 'intraday'
    assert ('In session_notes,' in text) == allowed
    assert ('Do not output session_notes' in text) != allowed
    assert 'correlation from causality' in text if profile == 'postmarket' else True


class Events:
    def __init__(self):
        self.items = []

    async def publish(self, event):
        self.items.append(event)


class ForbiddenNotes(Model):
    def __init__(self, target, persistent):
        super().__init__()
        self.target, self.persistent = target, persistent

    async def complete(self, *, role, **kwargs):
        reply = await super().complete(role=role, **kwargs)
        if role == self.target and (self.persistent or self.calls[role] == 1):
            report = json.loads(reply.content)
            report['session_notes'] = [{'stock_key': 'CN:600519', 'summary': 'Forbidden role note',
                                        'evidence_ids': ['CN:600519/technical']}]
            reply.content = json.dumps(report)
        return reply


@pytest.mark.parametrize('role', [r for r in ROLES if r != 'strategy'])
@pytest.mark.parametrize('persistent', [False, True])
def test_forbidden_notes_repair_is_bounded_and_done_requires_valid_contract(role, persistent):
    model, events = ForbiddenNotes(role, persistent), Events()
    result = asyncio.run(InvestmentResearch().run(prepared(), model=model, events=events))
    assert model.calls[role] == 2
    statuses = [e['status'] for e in events.items if e['role'] == role]
    assert statuses.count('response_received') == 2
    assert 'retrying' in statuses
    if persistent:
        assert result.completion == 'validation_failed'
        assert result.reason == 'only strategy authors session notes'
        assert 'done' not in statuses and statuses[-1] == 'failed'
        assert not any(a.role == role for a in result.artifacts)
        assert all(r.review_required and r.execution_status == 'blocked' for r in result.recommendations)
    else:
        assert result.completion == 'complete', result.reason
        assert statuses[-1] == 'done' and statuses.count('done') == 1
        assert len([a for a in result.artifacts if a.role == role]) == 1


def test_provider_failure_marks_the_role_failed_instead_of_leaving_it_running():
    class FailedRisk(Model):
        async def complete(self, *, role, **kwargs):
            if role == 'risk':
                await kwargs['before_attempt']()
                raise RuntimeError('fixture provider context unavailable')
            return await super().complete(role=role, **kwargs)
    events = Events()
    with pytest.raises(RuntimeError, match='provider context unavailable'):
        asyncio.run(InvestmentResearch().run(prepared(), model=FailedRisk(), events=events))
    assert [e['status'] for e in events.items if e['role'] == 'risk'] == ['running', 'failed']


@pytest.mark.parametrize('profile', ['premarket', 'postmarket', 'intraday'])
def test_actual_role_prompts_and_schema_agree_on_session_note_ownership(profile):
    class Check(Model):
        async def complete(self, *, role, schema, messages, **kwargs):
            allowed = role == 'strategy' and profile != 'intraday'
            assert ('session_notes' in schema['properties']) == allowed
            assert ('In session_notes,' in messages[0]['content']) == allowed
            assert ('SessionNote' in schema['$defs']) == allowed
            return await super().complete(role=role, schema=schema, messages=messages, **kwargs)
    result = asyncio.run(InvestmentResearch().run(prepared(), model=Check(), policy=ResearchPolicy(profile=profile)))
    assert result.completion == 'complete', result.reason


def test_monetary_range_guidance_distinguishes_lower_commitment_and_upper_capacity():
    events, risk = instructions('events', 'postmarket'), instructions('risk', 'postmarket')
    assert 'maximum authorization' in events and 'upper bound, never the lower bound' in events
    assert "range's lower commitment from its upper authorization" in risk


@pytest.mark.parametrize(("verdict", "issues", "completion", "risk_calls"), [
    ("ready", [], "complete", 1),
    (None, [], "degraded", 2),
    ("revise", [], "degraded", 2),
    ("ready", [{"stock_key": "CN:600519", "domain": "technical", "question": "Unverified price level"}], "degraded", 2),
    ("reject", [{"stock_key": "CN:600519", "domain": "technical", "question": "Unsupported plan"}], "risk_rejected", 1),
])
def test_risk_requires_explicit_approval_and_preserves_unapproved_draft(verdict, issues, completion, risk_calls):
    class RiskModel(Model):
        async def complete(self, *, role, schema, **kwargs):
            reply = await super().complete(role=role, schema=schema, **kwargs)
            if role == "risk":
                assert "verdict" in schema["required"]
                assert "default" not in schema["properties"]["verdict"]
                report = json.loads(reply.content)
                report.pop("verdict")
                if verdict is not None:
                    report["verdict"] = verdict
                report["issues"] = issues
                reply.content = json.dumps(report)
            return reply

    model, events = RiskModel(), Events()
    result = asyncio.run(InvestmentResearch().run(prepared(), model=model, events=events, finalize_plan=True))
    assert result.completion == completion, result.reason
    assert model.calls["risk"] == risk_calls
    risk_event = next(e for e in reversed(events.items) if e["role"] == "risk")
    assert risk_event.get("verdict") == verdict
    assert risk_event.get("issues", []) == [i["question"] for i in issues]
    if completion == "complete":
        assert risk_event["status"] == "done"
        assert any(a.role == "execution" for a in result.artifacts)
    else:
        assert result.status == "review" and result.reason
        assert risk_event["status"] == ("done" if completion == "risk_rejected" else "review")
        assert not any(a.role in {"decision", "execution"} for a in result.artifacts)
        assert result.recommendations and all(
            r.review_required and r.execution_status == "blocked" and r.quantity is None for r in result.recommendations
        )
        if verdict is not None:
            risk_artifact = next(a for a in result.artifacts if a.role == "risk")
            assert risk_artifact.report.verdict == verdict


@pytest.mark.parametrize("persistent", [False, True])
def test_manager_reconsiders_unresolved_objections_once(persistent):
    class ObjectingManager(Model):
        async def complete(self, *, role, messages, **kwargs):
            reply = await super().complete(role=role, messages=messages, **kwargs)
            if role != "manager":
                return reply
            if self.calls[role] == 2:
                assert "Reconsider the prior verdict" in messages[-1]["content"]
            if persistent or self.calls[role] == 1:
                report = json.loads(reply.content)
                report.update(verdict="reject", issues=[
                    {"stock_key": "CN:600519", "domain": "events", "question": "Catalyst timing is disputed"}
                ])
                reply.content = json.dumps(report)
            return reply

    model, events = ObjectingManager(), Events()
    policy = ResearchPolicy(max_feedback=0)
    result = asyncio.run(InvestmentResearch().run(prepared(), model=model, events=events, policy=policy))
    assert model.calls["manager"] == 2 and result.usage["feedback"] == 0
    manager_event = next(e for e in reversed(events.items) if e["role"] == "manager")
    if persistent:
        assert result.completion == "degraded" and not result.recommendations
        assert model.calls["strategy"] == 0
        assert manager_event["status"] == "review" and manager_event["verdict"] == "reject"
        assert manager_event["issues"] == ["Catalyst timing is disputed"]
    else:
        assert result.completion == "complete", result.reason
        assert model.calls["strategy"] == 1 and manager_event["status"] == "done"


def test_research_accepts_structured_prose_without_repairing_the_report():
    class StructuredSummary(Model):
        async def complete(self, *, role, **kwargs):
            reply = await super().complete(role=role, **kwargs)
            report = json.loads(reply.content)
            report["summary"] = {"Finding": ["Price rose", "Volume fell"], "Evidence": {"Limit": "Reported data"}, "Empty": [None, ""]}
            if report.get("session_notes"):
                report["session_notes"][0]["summary"] = {"Focus": "Retest support"}
            reply.content = json.dumps(report)
            return reply

    model = StructuredSummary()
    result = asyncio.run(InvestmentResearch().run(prepared(), model=model))
    assert result.completion == "complete", result.reason
    assert max(model.calls.values()) == 1
    strategy = next(a.report for a in result.artifacts if a.role == "strategy")
    assert strategy.summary == "Finding: Price rose；Volume fell\nEvidence: Limit: Reported data"
    assert strategy.session_notes[0].summary == "Focus: Retest support"
