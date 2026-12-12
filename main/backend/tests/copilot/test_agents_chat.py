"""Investigations from chat (D2 step 12, D6): the Copilot starts agent runs, relays their steps, and shows proposals — it never decides them."""
from __future__ import annotations

import json

from tests.copilot.helpers import card

API = "/api/v1/copilot"


def sse_events(resp) -> list[tuple[str, dict]]:
    out, ev = [], None
    for line in resp.iter_lines():
        line = line.decode() if isinstance(line, bytes) else line
        if line.startswith("event: "):
            ev = line[7:]
        elif line.startswith("data: ") and ev:
            out.append((ev, json.loads(line[6:])))
            ev = None
    return out


def test_investigate_overload_d2_step_12(ask, net, fake_agents):
    m = ask("Investigate the overload on DT-0001")
    assert m["intent"] == "investigate" and m["status"] == "ok"
    call = fake_agents.calls[0]
    assert call["workflow"] == "transformer_overload" and call["params"]["asset_id"] == "DT-0001" and call["trigger"] == "chat"
    run = card(m, "agent_run")
    assert run["run_id"] == "RUN-FAKE-1" and run["status"] == "awaiting_approval" and run["n_steps"] == 3
    assert [s["seq"] for s in run["steps"]] == [1, 2, 3] and run["link"].endswith("run=RUN-FAKE-1")
    assert "112" in run["summary"] and m["provenance"]["data_class"] == "ai_inferred"
    props = card(m, "proposals")
    assert [p["id"] for p in props["items"]] == ["PRP-1", "PRP-2"]
    assert any("cannot execute" in n or "need" in n.lower() for n in m["notes"])
    assert "DT-0001" in {a["asset_id"] for a in card(m, "assets")["items"]}


def test_executive_summary_d6_is_routed_to_the_orchestrator(ask, net, fake_agents):
    q = "Investigate all critical grid issues and prepare an executive summary with recommended corrective actions"
    m = ask(q)
    assert m["intent"] == "investigate_critical" and fake_agents.calls[0]["workflow"] == "executive_summary"
    assert fake_agents.calls[0]["objective"] == q


def test_workflow_routing_for_outage_loss_and_voltage(ask, net, fake_agents):
    ask("Investigate the outage on FDR-SS01-02")
    ask("Investigate the power loss on FDR-SS01-02")
    ask("Investigate the voltage violation on FDR-SS01-01")
    assert [c["workflow"] for c in fake_agents.calls] == ["feeder_outage", "high_power_loss", "voltage_violation"]
    assert fake_agents.calls[0]["params"]["feeder_id"] == "FDR-SS01-02"


def test_a_run_that_is_still_running_reports_progress_so_far(ask, net, fake_agents, monkeypatch):
    from app.core import settings_service as ss

    fake_agents.final_status = "running"
    fake_agents.polls = -1000  # never reaches the 'done' poll
    orig = ss.get_setting
    monkeypatch.setattr(ss, "get_setting", lambda k, d=None: 0.0001 if k == "copilot.investigation_timeout_s" else orig(k, d))
    m = ask("Investigate the overload on DT-0001")
    assert "still running" in m["answer"] and card(m, "agent_run")["status"] == "running"


def test_failed_run_is_reported(ask, net, fake_agents):
    fake_agents.final_status = "failed"
    m = ask("Investigate the overload on DT-0001")
    assert "failed" in m["answer"].lower() and card(m, "agent_run")["status"] == "failed"


def test_streaming_relays_agent_steps_in_order(client, auth, net, fake_agents):
    with client.stream("POST", f"{API}/chat", json={"message": "Investigate the overload on DT-0001", "stream": True}, headers=auth["operator"]) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        ev = sse_events(r)
    kinds = [k for k, _ in ev]
    assert kinds[0] == "meta" and kinds[-1] == "done" and "delta" in kinds
    steps = [p["step"]["seq"] for k, p in ev if k == "agent_step"]
    assert steps == [1, 2, 3]  # each step relayed once, in order
    assert any(k == "agent_run" for k in kinds)
    tools = [(p["tool"], p["status"]) for k, p in ev if k == "tool"]
    assert ("ops.investigate", "running") in tools and ("ops.investigate", "ok") in tools
    done = ev[-1][1]
    text = "".join(p["text"] for k, p in ev if k == "delta").strip()
    assert text == done["answer"].strip() and done["status"] == "ok" and done["session_id"] == ev[0][1]["session_id"]
    # the persisted message equals what was streamed
    sess = client.get(f"{API}/sessions/{done['session_id']}", headers=auth["operator"]).json()
    assert sess["messages"][-1]["id"] == done["message_id"] and sess["messages"][-1]["payload"]["intent"] == "investigate"


def test_pending_proposals_are_listed_read_only(ask, net, monkeypatch):
    from app.modules.agents import service as AG
    from tests.copilot.stubs import FakeAgents

    f = FakeAgents()
    monkeypatch.setattr(AG, "list_pending_proposals", lambda db, user: f.proposals)
    m = ask("What needs my approval?")
    assert m["intent"] == "pending_proposals"
    assert [p["can_decide"] for p in card(m, "proposals")["items"]] == [True, True]
    assert "Typing 'approve' in chat does nothing" in " ".join(m["notes"])
    e = ask("What needs my approval?", user="analyst")
    assert [p["can_decide"] for p in card(e, "proposals")["items"]] == [False, False] and "cannot approve" in e["answer"]
