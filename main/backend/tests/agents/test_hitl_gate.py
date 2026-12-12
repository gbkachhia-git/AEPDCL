"""PROOF that no execute-class action can run without a persisted human approval.

The properties tested here are the governance guarantees of the agent framework:
  1. execute-class tools refuse to run without an approval token — and a FORGED / premature token is refused too (DB re-verification);
  2. no agent (nor the orchestrator) has an execute-class tool in its whitelist;
  3. only users holding ai:approve (+ ops:switch for switching) can approve; approvals are single-use (replay → 409);
  4. rejected / expired / tampered proposals can never execute;
  5. the (fake) control system receives ZERO commands until an approval exists, and exactly the approved ones afterwards.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.db import get_engine, session_scope
from app.core.errors import ApiError
from app.modules.agents import proposals as pr
from app.modules.agents import runner, service, tools
from app.modules.agents.agents import AGENT_SPECS, SYSTEM_AGENT_TOOLS
from app.modules.agents.runner import StepFailed
from app.modules.agents.tools import ApprovalRequired, ApprovalToken, ToolCtx

tools.load_all()

SWITCH_ARGS = {"asset_id": "SW-TIE-001", "action": "close", "reason": "test"}
PUBLISH_ARGS = {"kind": "recommendation", "title": "T", "summary": "S", "severity": "high", "asset_id": "FDR-SS01-02", "targets": ["SCADA", "OMS"]}


def make_proposal(*, switching=True, publish=True, ttl_min=None):
    acts = []
    if switching:
        acts.append({"type": "switching", "args": dict(SWITCH_ARGS)})
    if publish:
        acts.append({"type": "publish", "args": dict(PUBLISH_ARGS)})
    with session_scope() as db:
        p = pr.create_proposal(db, run_id=None, ptype="restoration_plan" if switching else "publish", title="Test proposal", summary="s", severity="high", target_asset_id="FDR-SS01-02",
                               actions=acts, created_by="agent:test", ttl_min=ttl_min)
        return p.id


def approve_as(P, username, pid, comment="ok"):
    with session_scope() as db:
        p = pr.decide(db, P(username), pid, "approve", comment)
        return p.approval_ref


# ------------------------------------------------------------------------------------------------ 1. tool-level gate
def test_execute_tool_refuses_without_token(net, sim, P, dbs):
    ctx = ToolCtx(db=dbs, user=P("sysadmin"), run_id=None, agent="execution", approval=None, sim=sim.client())
    for name, args in (("execute.switching", {**SWITCH_ARGS, "requested_by": "x", "approval_ref": "APR-X"}),
                       ("execute.publish_insight", {**PUBLISH_ARGS, "approval_ref": "APR-X"})):
        with pytest.raises(ApprovalRequired):
            tools.invoke(ctx, name, args)
    assert sim.switching() == [], "the control system must not be contacted"


def test_forged_and_premature_tokens_are_refused(net, sim, P, dbs):
    forged = ApprovalToken(proposal_id="PRP-FORGED", approval_ref="APR-FORGED", payload_hash="sha256:00", approver="mallory")
    ctx = ToolCtx(db=dbs, user=P("sysadmin"), run_id=None, agent="execution", approval=forged, sim=sim.client())
    with pytest.raises(ApprovalRequired):
        tools.invoke(ctx, "execute.switching", {**SWITCH_ARGS, "requested_by": "x", "approval_ref": "APR-FORGED"})
    # a REAL proposal that is still pending, or approved but not yet 'executing', cannot be used with a hand-built token either
    pid = make_proposal()
    p = dbs.get(pr.AiProposal, pid)
    tok = ApprovalToken(pid, "APR-GUESS", p.payload_hash, "operator")
    ctx = ToolCtx(db=dbs, user=P("sysadmin"), run_id=None, agent="execution", approval=tok, sim=sim.client())
    with pytest.raises(ApprovalRequired):
        tools.invoke(ctx, "execute.switching", {**SWITCH_ARGS, "requested_by": "x", "approval_ref": "APR-GUESS"})
    ref = approve_as(P, "operator", pid)
    dbs.expire_all()
    tok = ApprovalToken(pid, ref, dbs.get(pr.AiProposal, pid).payload_hash, "operator")
    ctx = ToolCtx(db=dbs, user=P("sysadmin"), run_id=None, agent="execution", approval=tok, sim=sim.client())
    with pytest.raises(ApprovalRequired):  # approved but execution not started (approval not consumed) → still refused
        tools.invoke(ctx, "execute.switching", {**SWITCH_ARGS, "requested_by": "x", "approval_ref": ref})
    assert sim.switching() == []


def test_no_agent_or_orchestrator_can_hold_execute_tools():
    execute = {n for n, t in tools.REGISTRY.items() if t.kind == "execute"}
    assert execute == {"execute.switching", "execute.publish_insight"}
    for key, spec in AGENT_SPECS.items():
        assert not execute & set(spec.allowed_tools), key
        assert spec.permission_level in ("read", "analyse", "propose"), key
    assert not execute & set(SYSTEM_AGENT_TOOLS["orchestrator"])
    for n in execute:
        assert tools.REGISTRY[n].agents == frozenset({"execution"})


def test_runcontext_denies_execute_tools_to_every_agent(net, sim, P):
    with session_scope() as db:
        run = runner.create_run(db, workflow="investigate", user=P("operator"), params={})
        rid = run.id
    ctx = runner.RunContext(rid, P("operator"), {}, sim=sim.client())
    for agent in ["orchestrator", *AGENT_SPECS]:
        with pytest.raises(StepFailed):
            ctx.call(agent, "execute.switching", asset_id="SW-TIE-001", action="close", requested_by="x", approval_ref="APR-X")
    with session_scope() as db:
        from sqlalchemy import select
        from app.modules.agents.models import AgentStep

        steps = db.scalars(select(AgentStep).where(AgentStep.run_id == rid)).all()
        assert steps and all(s.status == "denied" for s in steps)
    assert sim.switching() == []


# ------------------------------------------------------------------------------------------------ 3. decision RBAC + single use
def test_only_authorised_users_can_approve(net, P):
    pid = make_proposal(switching=True)
    for who in ("viewer", "gisengineer"):  # no ai:approve
        with pytest.raises(ApiError) as e, session_scope() as db:
            pr.decide(db, P(who), pid, "approve")
        assert e.value.status_code == 403
    with pytest.raises(ApiError) as e, session_scope() as db:  # engineer holds ai:approve but NOT ops:switch → cannot approve switching
        pr.decide(db, P("engineer"), pid, "approve")
    assert e.value.status_code == 403 and "ops:switch" in e.value.message
    approve_as(P, "operator", pid)  # operator: ai:approve + ops:switch
    pid2 = make_proposal(switching=False)  # publish-only: engineer is allowed
    approve_as(P, "engineer", pid2)


def test_approval_is_single_use_and_replay_conflicts(net, sim, publisher, P):
    pid = make_proposal()
    assert sim.switching() == []  # nothing happens before approval
    approve_as(P, "operator", pid)
    out = pr.execute_proposal(pid, P("operator"), sim=sim.client())
    assert out["status"] == "executed" and [a["status"] for a in out["actions"]] == ["ok", "ok"]
    # exactly the approved operation reached the control system: one dry-run + one execution, on the approved asset
    assert [(c["body"]["asset_id"], c["body"]["action"], c["body"]["dry_run"]) for c in sim.switching()] == [("SW-TIE-001", "close", True), ("SW-TIE-001", "close", False)]
    assert all(c["body"]["approval_ref"].startswith("APR-") for c in sim.switching())
    assert len(publisher.calls) == 1 and publisher.calls[0]["approval_ref"].startswith("APR-") and publisher.calls[0]["approved_by"] == "operator"
    n = len(sim.switching())
    with pytest.raises(ApiError) as e:  # replay of the execution
        pr.execute_proposal(pid, P("operator"), sim=sim.client())
    assert e.value.status_code == 409
    with pytest.raises(ApiError) as e, session_scope() as db:  # replay of the approval
        pr.decide(db, P("operator"), pid, "approve")
    assert e.value.status_code == 409
    assert len(sim.switching()) == n, "no second operation may reach the control system"


def test_cannot_execute_pending_rejected_or_expired(net, sim, P):
    pending = make_proposal()
    with pytest.raises(ApiError) as e:
        pr.execute_proposal(pending, P("operator"), sim=sim.client())
    assert e.value.status_code == 409
    rejected = make_proposal()
    with session_scope() as db:
        pr.decide(db, P("operator"), rejected, "reject", "no")
    with pytest.raises(ApiError):
        pr.execute_proposal(rejected, P("operator"), sim=sim.client())
    with pytest.raises(ApiError) as e, session_scope() as db:  # a rejection is final: it cannot be approved afterwards
        pr.decide(db, P("operator"), rejected, "approve")
    assert e.value.status_code == 409
    expired = make_proposal(ttl_min=0.0001)
    with get_engine().begin() as c:
        c.execute(text("UPDATE ai_proposals SET expires_at = now() - interval '1 minute' WHERE id = :i"), {"i": expired})
    with pytest.raises(ApiError) as e, session_scope() as db:
        pr.decide(db, P("operator"), expired, "approve")
    assert e.value.status_code == 409
    with pytest.raises(ApiError):
        pr.execute_proposal(expired, P("operator"), sim=sim.client())
    assert sim.switching() == []


def test_tampering_is_detected_before_and_after_approval(net, sim, P):
    before = make_proposal()
    with get_engine().begin() as c:  # someone edits the payload in the database after the agent created it
        c.execute(text("""UPDATE ai_proposals SET payload = jsonb_set(payload, '{actions,0,args,asset_id}', '"CB-SS01-01"') WHERE id = :i"""), {"i": before})
    with pytest.raises(ApiError) as e, session_scope() as db:
        pr.decide(db, P("operator"), before, "approve")
    assert e.value.code == "payload_modified"
    after = make_proposal()
    approve_as(P, "operator", after)
    with get_engine().begin() as c:  # payload swapped between approval and execution
        c.execute(text("""UPDATE ai_proposals SET payload = jsonb_set(payload, '{actions,0,args,action}', '"open"') WHERE id = :i"""), {"i": after})
    with pytest.raises(ApiError) as e:
        pr.execute_proposal(after, P("operator"), sim=sim.client())
    assert e.value.code == "execution_refused"
    assert sim.switching() == []


def test_failed_first_action_stops_execution_and_skips_the_rest(net, sim, publisher, P):
    sim.reject["SW-TIE-001"] = "closing would energise a faulted section"
    pid = make_proposal()
    approve_as(P, "operator", pid)
    out = pr.execute_proposal(pid, P("operator"), sim=sim.client())
    assert out["status"] == "failed"
    assert out["actions"][0]["status"] == "failed" and "faulted section" in out["actions"][0]["error"]
    assert out["actions"][1]["status"] == "skipped" and publisher.calls == [], "nothing is published after a failed operation"
    assert sim.executed() == []


def test_publish_without_verified_ack_is_not_reported_as_success(net, sim, publisher, P):
    publisher.fail_targets = {"OMS"}
    pid = make_proposal(switching=False)
    approve_as(P, "operator", pid)
    out = pr.execute_proposal(pid, P("operator"), sim=sim.client())
    assert out["status"] == "failed", "a message the receiver did not acknowledge must never count as delivered"


def test_custom_agents_cannot_be_given_execute_tools(client, auth):
    body = {"key": "sneaky_agent", "name": "Sneaky", "allowed_tools": ["telemetry.latest", "execute.switching"], "permission_level": "propose",
            "playbook": [{"id": "s1", "tool": "execute.switching", "args": {"asset_id": "SW-TIE-001", "action": "close"}}]}
    r = client.post("/api/v1/agents/definitions", json=body, headers=auth["engineer"])
    assert r.status_code == 422 and "execute" in r.text.lower()


# ------------------------------------------------------------------------------------------------ 5. orchestration never acts on its own
def test_workflow_ends_in_pending_proposals_and_never_touches_the_control_system(net, sim, publisher, P, dbs):
    from tests.agents.helpers import feed

    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 118.0, "s_kva": 590.0, "v_pu": 0.99, "p_kw": 520.0, "q_kvar": 180.0}, history=True)
    dbs.commit()
    out = service.start_run(dbs, P("operator"), workflow="transformer_overload", params={"asset_id": "DT-0001"}, wait=True)
    assert out["status"] == "awaiting_approval" and out["proposals"], out
    assert all(p["status"] == "pending" for p in out["proposals"])
    assert sim.switching() == [] and publisher.calls == [], "an investigation must not execute or publish anything"


def test_alert_triggered_investigation_is_read_only(net, sim, publisher, P, dbs):
    import time

    from app.core import settings_service as ss
    from app.modules.agents import scheduler as sch
    from tests.agents.helpers import feed

    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 130.0, "s_kva": 650.0, "v_pu": 0.98, "p_kw": 580.0, "q_kvar": 200.0}, history=True)
    dbs.commit()

    def set_auto(v: bool):
        with get_engine().begin() as c:
            c.execute(text("UPDATE app_settings SET value = CAST(:v AS jsonb) WHERE key = 'agents.auto_investigate'"), {"v": "true" if v else "false"})
        ss.invalidate_cache()

    set_auto(True)
    try:
        alert = {"id": 1, "severity": "critical", "category": "overloading", "asset_id": "DT-0001", "asset_type": "distribution_transformer", "title": "DT overloaded"}
        sch.on_alert_raised("alert.raised", alert)
        sch.on_alert_raised("alert.raised", alert)  # dedupe: a second alert for the same asset does not start another run
        for _ in range(120):
            dbs.expire_all()
            runs, total = service.list_runs(dbs, P("sysadmin"), trigger="alert")
            if runs and runs[0]["status"] in ("awaiting_approval", "completed", "failed"):
                break
            time.sleep(0.25)
    finally:
        set_auto(False)
    assert total == 1 and runs[0]["trigger"] == "alert" and runs[0]["user"] == "system:agents"
    assert runs[0]["status"] == "awaiting_approval"
    with session_scope() as db:
        pending = service.list_pending_proposals(db, P("operator"))
    assert pending and pending[0]["created_by"].startswith("agent:")
    with pytest.raises(ApiError) as e, session_scope() as db:  # the system principal cannot approve its own proposals
        pr.decide(db, sch.SYSTEM_PRINCIPAL, pending[0]["id"], "approve")
    assert e.value.status_code == 403
    assert sim.switching() == [] and publisher.calls == []
