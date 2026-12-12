"""REST API + RBAC, agent builder (playbooks), schedules (injected clock), restart recovery, Copilot service API."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.core.db import get_engine, session_scope
from app.models.base import utcnow
from app.modules.agents import playbooks, runner, scheduler, service, tools
from app.modules.agents import proposals as pr
from app.modules.agents.models import AgentRun, AgentSchedule, AiProposal
from tests.agents.helpers import feed
from tests.agents.test_hitl_gate import make_proposal

tools.load_all()
A = "/api/v1/agents"


def poll_run(client, headers, rid, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f"{A}/runs/{rid}", headers=headers)
        assert r.status_code == 200, r.text
        if r.json()["status"] not in ("queued", "running"):
            return r.json()
        time.sleep(0.3)
    raise TimeoutError(rid)


# ================================================================================================ catalogue / RBAC / runs
def test_catalog_lists_ten_agents_and_workflows(client, auth):
    r = client.get(f"{A}/catalog", headers=auth["operator"])
    assert r.status_code == 200
    d = r.json()
    assert len(d["agents"]) == 10 and {a["key"] for a in d["agents"]} >= {"grid_monitoring", "load_forecasting", "fault_detection", "power_loss", "asset_health", "voltage_optimization",
                                                                         "outage_management", "energy_analytics", "network_planning", "report_generation"}
    assert all(a["responsibilities"] and a["allowed_tools"] and a["permission_level"] in ("read", "analyse", "propose") for a in d["agents"])
    assert len(d["workflows"]) == 5 and d["governance"]["autonomous_execution"] is False and d["ai"]["mode"] in ("deterministic", "llm")


def test_rbac_matrix_for_agent_endpoints(client, auth):
    assert client.get(f"{A}/catalog", headers=auth["viewer"]).status_code == 403  # management_viewer has no ai:agents:read
    assert client.post(f"{A}/runs", json={"workflow": "investigate"}, headers=auth["viewer"]).status_code == 403
    assert client.post(f"{A}/runs", json={"workflow": "investigate"}, headers=auth["gisengineer"]).status_code == 403
    assert client.get(f"{A}/catalog").status_code == 401
    # tool catalogue hides execute-class tools from users who cannot approve
    names = lambda h: {t["name"] for t in client.get(f"{A}/tools", headers=h).json()["tools"]}  # noqa: E731
    assert "execute.switching" not in names(auth["analyst"]) and "execute.switching" in names(auth["operator"])
    assert client.post(f"{A}/definitions", json={"name": "x", "key": "abc_agent", "allowed_tools": [], "playbook": []}, headers=auth["operator"]).status_code == 403  # no manage


def test_run_via_api_background_execution_steps_graph_and_artifacts(client, auth, net, dbs):
    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 125.0, "s_kva": 625.0, "v_pu": 0.98}, history=True)
    dbs.commit()
    r = client.post(f"{A}/runs", json={"objective": "Investigate all critical grid issues and prepare an executive summary"}, headers=auth["operator"])
    assert r.status_code == 202 and r.json()["status"] in ("queued", "running")  # returns immediately; the user keeps working
    run = poll_run(client, auth["operator"], r.json()["id"])
    assert run["status"] == "awaiting_approval" and run["steps"] and run["graph"]["nodes"] and run["proposals"]
    inc = client.get(f"{A}/runs/{run['id']}?after_seq={run['steps'][3]['seq']}", headers=auth["operator"]).json()  # incremental polling for live timelines
    assert inc["steps"][0]["seq"] == run["steps"][3]["seq"] + 1
    pdf = next(a for a in run["artifacts"] if a["name"].endswith(".pdf"))
    dl = client.get(f"{A}/runs/{run['id']}/artifacts/{pdf['id']}", headers=auth["operator"])
    assert dl.status_code == 200 and dl.content[:4] == b"%PDF"
    lst = client.get(f"{A}/runs?status=awaiting_approval", headers=auth["operator"]).json()
    assert lst["total"] >= 1 and lst["items"][0]["id"] == run["id"]
    # a user without manage/approve only ever sees their own runs
    assert client.get(f"{A}/runs/{run['id']}", headers=auth["gisengineer"]).status_code == 403
    nb = client.get(f"{A}/runs/{run['id']}", headers=auth["engineer"])  # engineer holds ai:approve → may review
    assert nb.status_code == 200


def test_invalid_or_out_of_scope_runs_are_rejected(client, auth, net):
    assert client.post(f"{A}/runs", json={"workflow": "launch_missiles"}, headers=auth["operator"]).status_code == 400
    assert client.post(f"{A}/runs", json={}, headers=auth["operator"]).status_code == 400
    assert client.get(f"{A}/runs/RUN-NOPE", headers=auth["operator"]).status_code == 404


def test_approve_endpoint_flow_over_http(client, auth, net, sim, publisher):
    pid = make_proposal()
    assert client.get(f"{A}/proposals/{pid}", headers=auth["operator"]).json()["status"] == "pending"
    r = client.post(f"{A}/proposals/{pid}/approve", json={"comment": "x"}, headers=auth["engineer"])
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_forbidden"
    r = client.post(f"{A}/proposals/{pid}/approve", json={"comment": "go"}, headers=auth["operator"])
    assert r.status_code == 200
    for _ in range(60):
        p = client.get(f"{A}/proposals/{pid}", headers=auth["operator"]).json()
        if p["status"] in ("executed", "failed"):
            break
        time.sleep(0.3)
    assert p["status"] == "executed" and p["approval_ref"].startswith("APR-") and p["decided_by"] == "operator"
    assert [a["status"] for a in p["execution"]["actions"]] == ["ok", "ok"]
    assert p["approvals"][0]["decision"] == "approve" and p["approvals"][0]["consumed_at"]
    assert client.post(f"{A}/proposals/{pid}/approve", json={}, headers=auth["operator"]).status_code == 409
    assert len(sim.executed()) == 1
    # audit trail: creation, approval, execution start, execution, tool calls
    actions = {r[0] for r in get_engine().connect().execute(text("SELECT action FROM audit_log WHERE entity_id = :i OR detail->>'approval_ref' = :r"), {"i": pid, "r": p["approval_ref"]}).all()}
    assert {"agent.proposal.create", "agent.proposal.approve", "agent.proposal.execute_start", "agent.proposal.executed"} <= actions


def test_reject_and_reopen_over_http(client, auth, net, sim):
    pid = make_proposal(switching=False)
    assert client.post(f"{A}/proposals/{pid}/reject", json={"comment": "not now"}, headers=auth["operator"]).status_code == 200
    n = client.post(f"{A}/proposals/{pid}/reopen", json={"comment": "retry"}, headers=auth["analyst"])
    assert n.status_code == 200 and n.json()["status"] == "pending" and n.json()["id"] != pid  # needs a NEW human decision
    assert client.post(f"{A}/proposals/{pid}/reopen", json={}, headers=auth["analyst"]).status_code == 200  # rejected proposals can be re-proposed again
    assert client.get(f"{A}/proposals/{n.json()['id']}", headers=auth["operator"]).json()["payload_hash"] == client.get(f"{A}/proposals/{pid}", headers=auth["operator"]).json()["payload_hash"]


# ================================================================================================ agent builder
PLAYBOOK = {"key": "overload_watch", "name": "Overload watch", "description": "Custom agent", "objective": "Find overloaded DTs and describe their consumers",
            "business_rules": ["report only above 100 %"], "allowed_tools": ["telemetry.overloaded", "assets.get", "assets.consumers"], "permission_level": "analyse",
            "playbook": [{"id": "s1", "tool": "assets.get", "args": {"asset_id": "{{params.asset_id}}"}, "title": "Fetch asset"},
                         {"id": "s2", "tool": "assets.consumers", "args": {"asset_id": "{{steps.s1.output.asset_id}}", "top": 3}, "title": "Consumers behind it"},
                         {"id": "s3", "tool": "telemetry.overloaded", "args": {"threshold_pct": 100}, "if": "steps.s2.output.consumers", "title": "Overloads"}]}


def test_builder_create_validate_version_run_disable_delete(client, auth, net, dbs):
    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 90.0, "s_kva": 450.0})
    dbs.commit()
    h = auth["engineer"]  # ai:agents:manage
    assert client.post(f"{A}/definitions/validate", json={**PLAYBOOK, "allowed_tools": ["assets.get"]}, headers=h).json()["valid"] is False  # step tools outside the allow-list
    bad = client.post(f"{A}/definitions", json={**PLAYBOOK, "key": "Bad Key!"}, headers=h)
    assert bad.status_code == 422
    r = client.post(f"{A}/definitions", json=PLAYBOOK, headers=h)
    assert r.status_code == 201 and r.json()["version"] == 1 and client.post(f"{A}/definitions", json=PLAYBOOK, headers=h).status_code == 409
    up = client.put(f"{A}/definitions/overload_watch", json={**PLAYBOOK, "description": "v2", "note": "tweak"}, headers=h)
    assert up.status_code == 200 and up.json()["version"] == 2
    vs = client.get(f"{A}/definitions/overload_watch/versions", headers=h).json()["items"]
    assert [v["version"] for v in vs] == [2, 1] and vs[0]["snapshot"]["description"] == "v2" and vs[1]["snapshot"]["description"] == "Custom agent"
    # run it: templating passes outputs between steps; conditional step executes; recorded like any run
    run = client.post(f"{A}/runs", json={"agent_key": "overload_watch", "params": {"asset_id": "DT-0001"}}, headers=auth["operator"])
    assert run.status_code == 202
    done = poll_run(client, auth["operator"], run.json()["id"])
    assert done["status"] == "completed" and done["workflow"] == "playbook:overload_watch"
    tools_called = [s["tool"] for s in done["steps"] if s["kind"] == "read"]
    assert tools_called == ["assets.get", "assets.consumers", "telemetry.overloaded"]
    s2 = next(s for s in done["steps"] if s["tool"] == "assets.consumers")
    assert s2["input"]["asset_id"] == "DT-0001"  # {{steps.s1.output.asset_id}} resolved
    assert all(s["agent"] == "overload_watch" for s in done["steps"] if s["kind"] != "plan")
    # a custom agent cannot call a tool outside its allow-list even if a playbook is edited in the DB
    with get_engine().begin() as c:
        c.execute(text("""UPDATE agent_definitions SET playbook = '[{"id":"s1","tool":"alerts.list","args":{}}]'::jsonb WHERE key='overload_watch'"""))
    run2 = poll_run(client, auth["operator"], client.post(f"{A}/runs", json={"agent_key": "overload_watch"}, headers=auth["operator"]).json()["id"])
    assert run2["status"] == "failed" and "not allowed" in run2["error"]
    assert client.patch(f"{A}/definitions/overload_watch/enabled", json={"enabled": False}, headers=h).status_code == 200
    assert client.post(f"{A}/runs", json={"agent_key": "overload_watch"}, headers=auth["operator"]).status_code == 404
    assert client.put(f"{A}/definitions/grid_monitoring", json=PLAYBOOK, headers=h).status_code == 409  # built-in agents are not editable
    assert client.delete(f"{A}/definitions/grid_monitoring", headers=h).status_code == 409
    assert client.delete(f"{A}/definitions/overload_watch", headers=h).status_code == 204


def test_playbook_template_rendering():
    scope = {"params": {"a": "DT-1", "n": 3}, "steps": {"s1": {"output": {"items": [{"asset_id": "X"}, {"asset_id": "Y"}], "count": 2}}}}
    assert playbooks.render("{{params.n}}", scope) == 3  # exact template keeps its type
    assert playbooks.render("asset {{params.a}}/{{steps.s1.output.items.1.asset_id}}", scope) == "asset DT-1/Y"
    assert playbooks.render({"k": ["{{steps.s1.output.count}}", "{{missing.path}}"]}, scope) == {"k": [2, None]}


# ================================================================================================ schedules + recovery
def test_schedule_crud_and_validation(client, auth):
    h = auth["engineer"]
    assert client.post(f"{A}/schedules", json={"name": "bad", "workflow": "investigate"}, headers=h).status_code == 400  # neither interval nor daily
    assert client.post(f"{A}/schedules", json={"name": "bad", "workflow": "investigate", "interval_min": 5, "daily_at": "07:00"}, headers=h).status_code == 400
    assert client.post(f"{A}/schedules", json={"name": "bad", "workflow": "nope", "interval_min": 5}, headers=h).status_code == 400
    assert client.post(f"{A}/schedules", json={"name": "ok", "workflow": "investigate", "daily_at": "25:99"}, headers=h).status_code == 422
    r = client.post(f"{A}/schedules", json={"name": "Morning summary", "workflow": "executive_summary", "daily_at": "07:30", "notify_roles": ["management_viewer"]}, headers=h)
    assert r.status_code == 201 and r.json()["next_run_at"]
    sid = r.json()["id"]
    assert client.put(f"{A}/schedules/{sid}", json={"name": "Hourly", "workflow": "investigate", "interval_min": 60}, headers=h).json()["interval_min"] == 60
    assert len(client.get(f"{A}/schedules", headers=h).json()["items"]) == 1
    assert client.delete(f"{A}/schedules/{sid}", headers=h).status_code == 204


def test_next_run_times_follow_ist_and_intervals():
    s = AgentSchedule(name="d", daily_at="07:30")
    after = datetime(2026, 11, 12, 3, 0, tzinfo=timezone.utc)  # 08:30 IST → today's 07:30 IST already passed
    assert scheduler.next_run_after(s, after) == datetime(2026, 11, 13, 2, 0, tzinfo=timezone.utc)  # 07:30 IST = 02:00 UTC next day
    before = datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)  # 05:30 IST
    assert scheduler.next_run_after(s, before) == datetime(2026, 11, 12, 2, 0, tzinfo=timezone.utc)
    assert scheduler.next_run_after(AgentSchedule(name="i", interval_min=15), after) == after + timedelta(minutes=15)


def test_scheduler_tick_starts_due_runs_as_the_creator_with_injected_clock(client, auth, net, dbs):
    h = auth["engineer"]
    sid = client.post(f"{A}/schedules", json={"name": "every 10", "workflow": "investigate", "interval_min": 10}, headers=h).json()["id"]
    sid2 = client.post(f"{A}/schedules", json={"name": "disabled", "workflow": "investigate", "interval_min": 10, "enabled": False}, headers=h).json()["id"]
    now = utcnow()
    assert scheduler.tick(now)["started"] == []  # not due yet
    out = scheduler.tick(now + timedelta(minutes=11))
    assert len(out["started"]) == 1
    run = poll_run(client, auth["sysadmin"], out["started"][0])
    assert run["trigger"] == "schedule" and run["user"] == "engineer" and run["status"] in ("completed", "awaiting_approval")
    with session_scope() as db:
        s = db.get(AgentSchedule, sid)
        assert s.last_run_id == out["started"][0] and s.next_run_at > now + timedelta(minutes=11)  # advanced
        assert db.get(AgentSchedule, sid2).last_run_id is None
    assert scheduler.tick(now + timedelta(minutes=12))["started"] == []  # not due again yet


def test_scheduler_expires_stale_proposals(net):
    pid = make_proposal()
    with get_engine().begin() as c:
        c.execute(text("UPDATE ai_proposals SET expires_at = now() - interval '1 minute' WHERE id=:i"), {"i": pid})
    assert scheduler.tick()["expired"] == 1
    with session_scope() as db:
        assert db.get(AiProposal, pid).status == "expired"


def test_restart_recovery_fails_interrupted_runs_and_executions(net, P):
    pid = make_proposal()
    with session_scope() as db:
        r = runner.create_run(db, workflow="investigate", user=P("operator"), params={})
        r.status = "running"
        rid = r.id
    with get_engine().begin() as c:
        c.execute(text("UPDATE ai_proposals SET status='executing' WHERE id=:i"), {"i": pid})
    rec = scheduler.recover_after_restart()
    assert rec["runs"] >= 1 and rec["proposals"] == 1
    with session_scope() as db:
        assert db.get(AgentRun, rid).status == "failed" and "restart" in db.get(AgentRun, rid).error
        p = db.get(AiProposal, pid)
        assert p.status == "failed" and p.execution["status"] == "interrupted"  # never silently re-executed


# ================================================================================================ Copilot-facing service API
def test_service_api_for_copilot(net, sim, publisher, P, dbs):
    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 121.0, "s_kva": 605.0, "v_pu": 0.97}, history=True)
    dbs.commit()
    run = service.ask_agent(dbs, P("operator"), "grid_monitoring", "Is DT-0001 overloaded? confirm it", wait=True)
    assert run["status"] == "completed" and run["workflow"] == "agent:grid_monitoring" and run["trigger"] == "chat"
    assert "CONFIRMED" in run["summary"] and run["steps"][0]["kind"] == "delegate"
    with pytest.raises(Exception):  # an agent that needs an asset refuses to guess
        service.ask_agent(dbs, P("operator"), "fault_detection", "what happened?", wait=True)
    r2 = service.start_run(dbs, P("operator"), objective="please check the overloaded transformer DT-0001", wait=True)
    assert r2["workflow"] == "auto" and "transformer_overload" in r2["steps"][0]["title"]  # routed by the deterministic keyword router
    assert any(s["tool"] == "delegate:grid_monitoring.confirm_overload" for s in r2["steps"])
    pend = service.list_pending_proposals(dbs, P("operator"))
    assert pend and pend[0]["target_asset_id"] == "DT-0001"
    out = service.approve(dbs, P("operator"), pend[0]["id"], "approved via service API", wait=True, sim=sim.client())
    assert out["proposal"]["status"] == "executed" and out["execution"]["status"] == "executed"
    assert service.list_pending_proposals(dbs, P("operator")) == []
    done = service.get_run(dbs, P("operator"), r2["id"])
    assert done["status"] == "completed", "the run completes once its last proposal is decided and executed"
    rj = service.reject  # API surface the Copilot relies on
    assert callable(rj) and callable(service.get_run) and callable(service.cancel_run)
