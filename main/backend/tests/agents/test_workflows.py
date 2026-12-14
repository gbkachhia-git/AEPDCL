"""Workflow tests on the factory network (real tools, real Postgres; load-flow-heavy tools are replaced only where a test says so).

Network (tests/factories.py): FDR-SS01-01 {DT-0001, DT-0002}, FDR-SS01-02 {DT-0003, DT-0004}, one consumer per DT,
tie SW-TIE-001 (normally open), breakers CB-SS01-01/02, PTR-SS01-1 (10 MVA), DTs 500 kVA.
"""
from __future__ import annotations

import io
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.core.db import get_engine, session_scope
from app.models.base import utcnow
from app.modules.agents import proposals as pr
from app.modules.agents import runner, service, tools
from app.modules.agents.models import AgentArtifact, AgentDefinition, AgentRun, AgentStep
from app.modules.agents.tools import ToolOut
from tests.agents.helpers import feed, feed_series

tools.load_all()
NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


def delegations(run):
    return [s["tool"].split(":", 1)[1] for s in run["steps"] if s["kind"] == "delegate"]


def steps_of(run, agent=None, tool=None):
    return [s for s in run["steps"] if (agent is None or s["agent"] == agent) and (tool is None or s["tool"] == tool)]


# ================================================================================================ scenario 1 — overload
def test_overload_workflow_steps_numbers_and_proposal(net, sim, publisher, P, dbs):
    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 118.0, "s_kva": 590.0, "v_pu": 0.985, "p_kw": 520.0, "q_kvar": 180.0, "temp_c": 78.0}, history=True)
    feed(dbs, "FDR-SS01-01", "feeder", {"loading_pct": 41.0, "v_pu": 1.0, "p_kw": 900.0, "q_kvar": 300.0})
    feed(dbs, "PTR-SS01-1", "power_transformer", {"loading_pct": 22.5, "v_pu": 1.0, "p_kw": 2000.0, "q_kvar": 800.0})
    dbs.commit()
    run = service.start_run(dbs, P("operator"), workflow="transformer_overload", params={"asset_id": "DT-0001"}, wait=True)
    assert run["status"] == "awaiting_approval", run.get("error")
    # BRIEF order: detect/confirm → context (upstream feeder, consumers) → history/forecast → health → alternatives/options → recommendation
    d = delegations(run)
    assert d[:2] == ["grid_monitoring.confirm_overload", "grid_monitoring.asset_context"]
    assert "load_forecasting.assess_asset" in d and d[-1] == "network_planning.plan_capacity"
    assert d.index("grid_monitoring.asset_context") < d.index("network_planning.plan_capacity")
    seqs = [s["seq"] for s in run["steps"]]
    assert seqs == sorted(seqs) and run["steps"][-1]["tool"] == "proposal.create" and run["steps"][-1]["agent"] == "orchestrator"
    # figures recomputed independently from the inserted data
    conf = steps_of(run, "grid_monitoring", "assets.get")[0]
    assert "118" in conf["summary"]
    ctxstep = next(s for s in run["steps"] if s["tool"] == "delegate:grid_monitoring.asset_context")
    assert ctxstep["output"]["feeder_loading_pct"] == pytest.approx(41.0) and ctxstep["output"]["ptr_loading_pct"] == pytest.approx(22.5)
    assert ctxstep["output"]["consumers"]["consumers"] == 1  # one consumer behind DT-0001 in the factory network
    p = run["proposals"][0]
    full = service.get_proposal(dbs, P("operator"), p["id"])
    assert full["status"] == "pending" and full["severity"] == "high" and full["target_asset_id"] == "DT-0001"
    assert full["payload_hash"] == pr.hash_payload(full["type"], full["target_asset_id"], full["payload"])
    assert full["evidence"]["asset"]["loading_pct"] == 118.0 and full["evidence"]["consumers"]["count"] == 1
    pub = [a for a in full["payload"]["actions"] if a["type"] == "publish"][0]
    assert pub["args"]["asset_id"] == "DT-0001" and len(pub["args"]["targets"]) >= 2  # ≥2 external systems (BRIEF bidirectional)
    # transparency: every step carries a data_class label and confidence where it is an estimate
    assert all(s["data_class"] for s in run["steps"] if s["kind"] in ("read", "analyse") and s["status"] == "ok")
    assert run["confidence"] is not None and run["confidence_basis"]


def test_overload_workflow_does_nothing_when_not_overloaded(net, sim, publisher, P, dbs):
    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 62.0, "s_kva": 310.0, "v_pu": 1.0}, history=True)
    dbs.commit()
    run = service.start_run(dbs, P("operator"), workflow="transformer_overload", params={"asset_id": "DT-0001"}, wait=True)
    assert run["status"] == "completed" and run["proposals"] == [] and "below" in run["summary"]


# ================================================================================================ scenario 2 — power loss
def _energy(db, asset_id, atype, e0, e1):
    feed(db, asset_id, atype, {"energy_kwh": e0}, ts=NOW() - timedelta(hours=12), history=True)
    feed(db, asset_id, atype, {"energy_kwh": e1}, ts=NOW() - timedelta(minutes=1), history=True)


def test_power_loss_workflow_balance_matches_independent_calculation(net, sim, publisher, P, dbs):
    _energy(dbs, "FDR-SS01-01", "feeder", 1000.0, 1100.0)  # input 100 kWh
    _energy(dbs, "DT-0001", "distribution_transformer", 40.0, 70.0)  # 30
    _energy(dbs, "DT-0002", "distribution_transformer", 30.0, 60.0)  # 30   → loss 40 kWh = 40 %
    _energy(dbs, "MTR-000001", "smart_meter", 10.0, 30.0)  # 20 behind DT-0001 (DT gap 10 kWh = 33.3 %)
    dbs.commit()
    run = service.start_run(dbs, P("operator"), workflow="high_power_loss", params={"feeder_id": "FDR-SS01-01", "hours": 24}, wait=True)
    assert run["status"] == "awaiting_approval", run.get("error")
    res = run["result"]
    assert res["feeder_id"] == "FDR-SS01-01"
    bal = res["balance"]
    assert bal["input_kwh"] == pytest.approx(100.0) and bal["dt_input_kwh"] == pytest.approx(60.0)
    assert bal["loss_kwh"] == pytest.approx(40.0) and bal["loss_pct"] == pytest.approx(40.0) and bal["severity"] == "critical"
    stage = {r["dt_id"]: r for r in (res["hotspots"] or [])}
    assert stage["DT-0001"]["gap_pct"] == pytest.approx(100 * (30 - 20) / 30, abs=0.01)
    assert delegations(run)[0] == "power_loss.analyse_losses" and "report_generation.build" in delegations(run)
    prop = service.get_proposal(dbs, P("operator"), run["proposals"][0]["id"])
    assert [a["type"] for a in prop["payload"]["actions"]][-1] == "publish" and prop["payload"]["actions"][-1]["args"]["kind"] == "power_loss"
    # the PDF report really exists and says what the run says
    from pypdf import PdfReader

    art = next(a for a in run["artifacts"] if a["name"].endswith(".pdf"))
    with session_scope() as db:
        data = db.get(AgentArtifact, art["id"]).content
    text_ = " ".join(pg.extract_text() or "" for pg in PdfReader(io.BytesIO(data)).pages)
    assert "Power loss report" in text_ and "FDR-SS01-01" in text_


def test_power_loss_within_limits_proposes_nothing(net, sim, publisher, P, dbs):
    _energy(dbs, "FDR-SS01-01", "feeder", 1000.0, 1100.0)
    _energy(dbs, "DT-0001", "distribution_transformer", 40.0, 90.0)  # 50
    _energy(dbs, "DT-0002", "distribution_transformer", 30.0, 78.0)  # 48 → 2 % loss
    dbs.commit()
    run = service.start_run(dbs, P("operator"), workflow="high_power_loss", params={"feeder_id": "FDR-SS01-01"}, wait=True)
    assert run["status"] == "completed" and run["proposals"] == [] and run["result"]["balance"]["loss_pct"] == pytest.approx(2.0)


# ================================================================================================ scenario 3 — voltage
def test_voltage_workflow_flags_violation_and_requests_approval(net, sim, publisher, P, dbs):
    feed(dbs, "DT-0003", "distribution_transformer", {"v_pu": 0.91, "loading_pct": 70.0, "p_kw": 300.0, "q_kvar": 100.0, "s_kva": 316.0})
    feed(dbs, "DT-0001", "distribution_transformer", {"v_pu": 1.0, "loading_pct": 50.0})
    feed(dbs, "FDR-SS01-02", "feeder", {"v_pu": 0.99, "loading_pct": 55.0, "p_kw": 600.0})
    dbs.commit()
    run = service.start_run(dbs, P("operator"), workflow="voltage_violation", params={}, wait=True)
    assert run["status"] == "awaiting_approval", run.get("error")
    res = run["result"]
    assert res["worst"]["asset_id"] == "DT-0003" and res["worst"]["v_pu"] == pytest.approx(0.91) and res["feeder_id"] == "FDR-SS01-02"
    assert [d for d in delegations(run)][0] == "voltage_optimization.analyse_violations"
    prop = service.get_proposal(dbs, P("operator"), run["proposals"][0]["id"])
    assert prop["type"] in ("capacitor", "tap_change") and prop["payload"]["actions"][-1]["args"]["kind"] == "voltage_violation"
    assert prop["required_permissions"] == ["ai:approve"]  # advice + publish only: no simulator operation exists for set-points


def test_voltage_workflow_without_violation_is_a_no_op(net, sim, publisher, P, dbs):
    feed(dbs, "DT-0003", "distribution_transformer", {"v_pu": 0.99})
    dbs.commit()
    run = service.start_run(dbs, P("operator"), workflow="voltage_violation", wait=True)
    assert run["status"] == "completed" and run["proposals"] == []


# ================================================================================================ scenario 4 — feeder outage
def _outage_world(dbs, *, breaker_open=True):
    """FDR-SS01-02 tripped: DTs dark, SCADA fault indication received, breaker open, OMS/outage record created."""
    from app.modules.integration.models import ExternalEvent
    from app.modules.outages import service as osvc

    feed(dbs, "FDR-SS01-02", "feeder", {"v_pu": 0.0, "loading_pct": 0.0, "p_kw": 0.0, "supply_ok": False})
    for dt in ("DT-0003", "DT-0004"):
        feed(dbs, dt, "distribution_transformer", {"v_pu": 0.0, "loading_pct": 0.0, "p_kw": 0.0, "supply_ok": False})
    if breaker_open:
        dbs.execute(text("UPDATE assets SET switch_state='open' WHERE asset_id='CB-SS01-02'"))
    dbs.add(ExternalEvent(source="SIM-SCADA", event_id=1, ts=NOW(), type="equipment_fault", severity="critical", asset_id="FDR-SS01-02", asset_type="feeder", title="fault",
                          details={"breaker": "CB-SS01-02", "fault_switch": "SW-FDR-SS01-02-03"}))
    osvc.create_outage(dbs, root_asset_id="FDR-SS01-02", kind="fault", source="SCADA", cause="Feeder fault — breaker tripped", fault_type="feeder_interruption")
    dbs.commit()


def fake_restoration(monkeypatch, *, plan=True, partial=False, tie="SW-TIE-001"):
    def fn(ctx, a):
        steps = [{"action": "open", "switch": "SW-FDR-SS01-02-03", "reason": "isolate faulted line"}]
        out = {"feeder_id": a.feeder_id, "faulted": {"kind": "line", "id": a.faulted_switch}, "affected_load_mw": 0.4, "affected_asset_ids": ["DT-0004"] if partial else ["DT-0003", "DT-0004"],
               "isolation_steps": steps, "options": [], "message": None, "snapshot": {"mode": "historical"}, "requires_human_approval": True, "recommended_plan": None}
        if plan:
            out["recommended_plan"] = {"steps": steps + [{"action": "close", "switch": tie, "reason": "restore supply via alternate path"}], "restored_load_mw": 0.4, "restored_pct": 100.0,
                                       "unrestored_buses": [], "final_metrics": {"min_vm_pu": 0.95, "max_loading_pct": 68.0}, "feasible": True, "requires_human_approval": True}
        return ToolOut(out, "fake plan", data_class="calculated", confidence=0.9)

    monkeypatch.setattr(tools.REGISTRY["loadflow.restoration"], "fn", fn)


def test_outage_workflow_composes_isolate_reclose_tie_sequence(net, sim, publisher, P, dbs, monkeypatch):
    _outage_world(dbs)
    fake_restoration(monkeypatch)
    run = service.start_run(dbs, P("operator"), workflow="feeder_outage", params={"feeder_id": "FDR-SS01-02"}, wait=True, sim=sim.client())
    assert run["status"] == "awaiting_approval", run.get("error")
    d = delegations(run)
    assert d[:2] == ["fault_detection.locate_fault", "outage_management.analyse_outage"] and "report_generation.build" in d
    fault = next(s for s in run["steps"] if s["tool"] == "delegate:fault_detection.locate_fault")["output"]
    assert fault["fault_switch"] == "SW-FDR-SS01-02-03" and fault["breaker"] == "CB-SS01-02"  # from the SCADA event, not guessed
    prop = service.get_proposal(dbs, P("operator"), run["proposals"][0]["id"])
    sw = [(a["args"]["action"], a["args"]["asset_id"]) for a in prop["payload"]["actions"] if a["type"] == "switching"]
    assert sw == [("open", "SW-FDR-SS01-02-03"), ("close", "CB-SS01-02"), ("close", "SW-TIE-001")], "isolate → re-close breaker → tie (never re-close first)"
    assert prop["payload"]["verify"] == {"type": "energised", "asset_ids": ["DT-0003", "DT-0004"], "min_v_pu": 0.5}
    assert prop["required_permissions"] == ["ai:approve", "ops:switch"] and prop["type"] == "restoration_plan" and prop["severity"] == "critical"
    imp = prop["expected_impact"]
    assert imp["restored_pct"] == 100.0 and imp["consumers_affected"] == 2 and imp["load_flow_verified"] is True and imp["predicted_min_voltage_pu"] == 0.95
    assert any(a["name"].endswith(".pdf") for a in run["artifacts"])
    assert sim.executed() == []


def test_outage_plan_substitutes_tie_unknown_to_the_control_system(net, sim, publisher, P, dbs, monkeypatch):
    _outage_world(dbs)
    fake_restoration(monkeypatch, tie="SW-TIE-001")
    sim.alt_paths[0]["tie_switch_id"] = "SW-TIE-777"  # the control system has a different tie than the (stale) registry
    run = service.start_run(dbs, P("operator"), workflow="feeder_outage", params={"feeder_id": "FDR-SS01-02"}, wait=True, sim=sim.client())
    prop = service.get_proposal(dbs, P("operator"), run["proposals"][0]["id"])
    ties = [a["args"]["asset_id"] for a in prop["payload"]["actions"] if a["type"] == "switching" and a["args"]["action"] == "close" and "TIE" in a["args"]["asset_id"]]
    assert ties == ["SW-TIE-777"]
    imp = prop["expected_impact"]
    assert imp["load_flow_verified"] is False and imp["predicted_min_voltage_pu"] is None and any("out of date" in w for w in imp["warnings"])
    assert prop["confidence"] <= 0.5 and "NOT load-flow verified" in prop["summary"]


def test_partial_plan_reports_stranded_dts_honestly(net, sim, publisher, P, dbs, monkeypatch):
    _outage_world(dbs)
    fake_restoration(monkeypatch, plan=False, partial=True)  # no tie can back-feed the section beyond the fault
    run = service.start_run(dbs, P("operator"), workflow="feeder_outage", params={"feeder_id": "FDR-SS01-02"}, wait=True, sim=sim.client())
    prop = service.get_proposal(dbs, P("operator"), run["proposals"][0]["id"])
    sw = [(a["args"]["action"], a["args"]["asset_id"]) for a in prop["payload"]["actions"] if a["type"] == "switching"]
    assert sw == [("open", "SW-FDR-SS01-02-03"), ("close", "CB-SS01-02")]
    assert prop["expected_impact"]["restored_dts"] == ["DT-0003"] and prop["expected_impact"]["stranded_dts"] == ["DT-0004"]
    assert prop["expected_impact"]["restored_pct"] == pytest.approx(50.0)  # 1 of 2 consumers
    assert prop["payload"]["verify"]["asset_ids"] == ["DT-0003"]
    assert "DT-0004" in run["summary"] and "cannot be back-fed" in run["summary"]


def test_agent_never_proposes_reclosing_a_breaker_onto_an_unisolated_fault(net, sim, publisher, P, dbs, monkeypatch):
    _outage_world(dbs)

    def fn(ctx, a):  # the engine finds nothing: no isolation point, no plan
        return ToolOut({"feeder_id": a.feeder_id, "isolation_steps": [], "recommended_plan": None, "affected_asset_ids": [], "message": "no plan"}, "none", data_class="calculated")

    monkeypatch.setattr(tools.REGISTRY["loadflow.restoration"], "fn", fn)
    run = service.start_run(dbs, P("operator"), workflow="feeder_outage", params={"feeder_id": "FDR-SS01-02"}, wait=True, sim=sim.client())
    assert run["status"] == "completed" and run["proposals"] == [] and "NO restoration plan" in run["summary"]


# ================================================================================================ executive summary (D6)
def test_executive_summary_investigates_correlates_and_prepares_report(net, sim, publisher, P, dbs, monkeypatch):
    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 123.0, "s_kva": 615.0, "v_pu": 0.98, "p_kw": 540.0, "q_kvar": 190.0}, history=True)
    _outage_world(dbs)
    fake_restoration(monkeypatch)
    run = service.start_run(dbs, P("operator"), objective="Investigate all critical grid issues and prepare an executive summary with recommended corrective actions", wait=True, sim=sim.client())
    assert run["workflow"] == "auto" and run["status"] == "awaiting_approval", run.get("error")
    routed = steps_of(run, "orchestrator", "plan")[0]
    assert routed["title"].startswith("Objective routed to workflow 'executive_summary'")
    d = delegations(run)
    assert d[0] == "grid_monitoring.scan_issues" and "energy_analytics.energy_picture" in d and d[-1] == "report_generation.build"
    for sub in ("grid_monitoring.confirm_overload", "fault_detection.locate_fault", "outage_management.analyse_outage"):
        assert sub in d, sub
    res = run["result"]
    kinds = {i["issue"]["type"] for i in res["investigated"]}
    assert kinds == {"overload", "outage"} and len(run["proposals"]) == 2 and all(p["status"] == "pending" for p in run["proposals"])
    assert any(a["name"].endswith(".pdf") for a in run["artifacts"]) and any(a["name"].endswith(".md") for a in run["artifacts"])
    md = next(a for a in run["artifacts"] if a["name"].endswith(".md"))
    with session_scope() as db:
        body = db.get(AgentArtifact, md["id"]).content.decode()
    assert "Executive summary" in body and "pending human approval" in body and run["proposals"][0]["id"] in body
    assert sim.switching() == [] and publisher.calls == []
    g = run["graph"]
    assert {"orchestrator", "grid_monitoring", "outage_management", "report_generation"} <= {n["id"] for n in g["nodes"]}
    assert ["orchestrator", "grid_monitoring"] in [[e["from"], e["to"]] for e in g["edges"]]
    # UI audit B: the run's plan is the D6 plan, not the plan of the last embedded overload/outage sub-workflow
    assert run["plan"] and any("executive" in str(x).lower() or "report" in str(x).lower() for x in run["plan"]), run["plan"]
    assert not any("switching" in str(x).lower() and "restor" in str(x).lower() and len(run["plan"]) < 4 for x in run["plan"])
    assert sum(1 for s in run["steps"] if s["title"] == "Sub-plan") >= 1


def test_executive_summary_when_grid_is_healthy(net, sim, publisher, P, dbs):
    feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 55.0, "s_kva": 275.0, "v_pu": 1.0})
    dbs.commit()
    run = service.start_run(dbs, P("operator"), workflow="executive_summary", wait=True)
    assert run["status"] == "completed" and run["proposals"] == [] and "within limits" in run["summary"]


# ================================================================================================ failure handling
def test_tool_error_fails_the_run_with_a_message_and_does_not_hang(net, P, dbs, monkeypatch):
    def boom(ctx, a):
        raise RuntimeError("alert store exploded")

    monkeypatch.setattr(tools.REGISTRY["alerts.list"], "fn", boom)
    t0 = time.time()
    run = service.start_run(dbs, P("operator"), workflow="executive_summary", wait=True)
    assert time.time() - t0 < 30 and run["status"] == "failed"
    assert "alerts.list" in run["error"] and "alert store exploded" in run["error"]
    bad = steps_of(run, tool="alerts.list")[0]
    assert bad["status"] == "error" and "alert store exploded" in bad["error"]


def test_tool_timeout_is_enforced(net, P, dbs, monkeypatch):
    def slow(ctx, a):
        time.sleep(2.0)
        return ToolOut({}, "late")

    td = tools.REGISTRY["outages.active"]
    monkeypatch.setattr(td, "fn", slow)
    monkeypatch.setattr(td, "timeout_s", 0.3)
    run = service.start_run(dbs, P("operator"), workflow="executive_summary", wait=True)
    assert run["status"] == "failed" and "timed out" in run["error"]


def test_disabled_agent_cannot_be_delegated_to(net, P, dbs):
    with get_engine().begin() as c:
        c.execute(text("UPDATE agent_definitions SET enabled = false WHERE key = 'grid_monitoring'"))
    run = service.start_run(dbs, P("operator"), workflow="executive_summary", wait=True)
    assert run["status"] == "failed" and "disabled by an administrator" in run["error"]


def test_queued_run_can_be_cancelled_and_cancel_is_checked_between_steps(net, P, dbs):
    with session_scope() as db:
        r = runner.create_run(db, workflow="investigate", user=P("operator"), params={})
        rid = r.id
    out = service.cancel_run(dbs, P("operator"), rid)
    assert out["status"] == "cancelled"
    # a running run observes the flag at its next step
    with session_scope() as db:
        r2 = runner.create_run(db, workflow="investigate", user=P("operator"), params={})
        r2.status, r2.cancel_requested = "running", True
        rid2 = r2.id
    ctx = runner.RunContext(rid2, P("operator"), {})
    with pytest.raises(runner.RunCancelled):
        ctx.call("grid_monitoring", "telemetry.overloaded")


def test_a_bare_question_about_a_named_transformer_is_routed_to_the_overload_workflow_not_a_grid_wide_scan():
    """UI audit B: "Why is the top one so high? (DT-0169)" used to start a generic all-grid investigation."""
    from app.modules.agents.workflows import route_objective

    assert route_objective("Why is the top one so high? (DT-0169)")[0:2] == ("transformer_overload", {"asset_id": "DT-0169"})
    assert route_objective("Why is the voltage low at DT-0169")[0] == "voltage_violation"
    assert route_objective("Look into the situation")[0] == "investigate"


def test_executive_summary_investigates_a_feeder_outage_once_even_when_the_oms_lists_nested_dt_outages(net, sim, publisher, P, dbs, monkeypatch):
    """UI audit B: with a feeder outage plus the DT-level outages nested inside it the summary created one identical proposal per outage."""
    from app.modules.outages import service as osvc

    _outage_world(dbs)
    osvc.create_outage(dbs, root_asset_id="DT-0003", kind="fault", source="SCADA", cause="nested DT outage", fault_type="supply_loss")
    dbs.commit()
    fake_restoration(monkeypatch)
    run = service.start_run(dbs, P("operator"), workflow="executive_summary", wait=True, sim=sim.client())
    assert run["status"] == "awaiting_approval", run.get("error")
    outage_items = [i for i in run["result"]["investigated"] if i["issue"]["type"] == "outage"]
    assert len(outage_items) == 1 and len(run["proposals"]) == 1, [p["title"] for p in run["proposals"]]
    assert any(s["title"].startswith("Skipped DT-0003") for s in run["steps"]), "the skipped nested outage must be visible in the timeline"
