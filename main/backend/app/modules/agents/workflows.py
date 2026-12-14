"""Orchestrator workflows (BRIEF §M8 scenarios 1–4 + executive summary D6) and the objective router.

A workflow decomposes an objective into steps, delegates each to a specialised agent through `ctx.delegate` (so the delegation
graph is recorded), correlates the results and ends by creating **pending proposals** — it never executes anything. Execution
only happens later, in `runner.run_execution`, after a human approval is persisted.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

from app.modules.agents.common import SEV_RANK, num
from app.modules.agents.runner import RunContext, StepFailed

log = logging.getLogger("agents.workflows")


# ---------------------------------------------------------------------------------------------- helpers
def _try(ctx: RunContext, agent: str, skill: str, **kw: Any) -> Optional[dict]:
    """Optional analysis: a failure is recorded in the timeline but does not stop the workflow."""
    try:
        return ctx.delegate(agent, skill, **kw)
    except StepFailed as e:
        ctx.note("orchestrator", f"{agent}.{skill} failed — continuing without it", output={"error": str(e)}, summary=str(e), kind="plan")
        return None


def _cite(ctx: RunContext, query: str) -> list[dict]:
    r = ctx.call("orchestrator", "kb.search", required=False, step_title=f"Look up procedure: {query}", query=query, k=3)
    return [{"title": c.get("title"), "section": c.get("section"), "doc_key": c.get("doc_key")} for c in ((r.output or {}).get("citations") or [])] if r.ok else []


def _propose(ctx: RunContext, **kw: Any) -> Optional[dict]:
    r = ctx.call("orchestrator", "proposal.create", step_title=f"Submit proposal for approval: {kw.get('title', '')}"[:200], **kw)
    return r.output


def _min_conf(*vals: tuple[Optional[float], str]) -> tuple[float, str]:
    c, why = 1.0, []
    for v, label in vals:
        if v is not None:
            c = min(c, float(v))
            why.append(f"{label} {float(v):.2f}")
    return round(c, 2), "minimum of the contributing steps: " + "; ".join(why)


def _publish_action(kind: str, severity: str, asset_id: str, asset_type: Optional[str], title: str, summary: str, recommendation: dict, evidence: dict, generated_by: str,
                    targets: list[str], data_class: str = "ai_inferred") -> dict:
    return {"type": "publish", "title": f"Publish to {', '.join(targets)}", "args": {"kind": kind, "severity": severity, "asset_id": asset_id, "asset_type": asset_type, "title": title,
                                                                                    "summary": summary, "recommendation": recommendation, "evidence": evidence, "data_class": data_class,
                                                                                    "generated_by": generated_by, "targets": targets}}


def _switch_action(asset_id: str, action: str, reason: str) -> dict:
    return {"type": "switching", "title": f"{action.capitalize()} {asset_id}", "args": {"asset_id": asset_id, "action": action, "reason": reason}}


# ---------------------------------------------------------------------------------------------- Scenario 1 — transformer overload
def wf_transformer_overload(ctx: RunContext, params: dict, objective: Optional[str]) -> dict:
    asset_id = params.get("asset_id")
    ctx.set_plan([{"agent": "grid_monitoring", "task": "detect & confirm overload"}, {"agent": "grid_monitoring", "task": "asset / upstream / consumer context"},
                  {"agent": "load_forecasting", "task": "historical loading + forecast"}, {"agent": "asset_health", "task": "thermal health"},
                  {"agent": "network_planning", "task": "alternative supply paths & corrective options (load flow)"}, {"agent": "orchestrator", "task": "recommend, estimate impact, request approval"}])
    if not asset_id:
        scan = ctx.delegate("grid_monitoring", "scan_issues")
        ov = [i for i in scan["issues"] if i["type"] == "overload" and i["asset_type"] in ("distribution_transformer", "power_transformer")]
        if not ov:
            return {"summary": "No transformer is above 100 % loading right now — nothing to investigate.", "result": {"issues": scan["issues"]}, "confidence": 0.95,
                    "confidence_basis": "live measurements", "data_class": "measured"}
        asset_id = ov[0]["asset_id"]
        ctx.note("orchestrator", f"Selected the most loaded transformer: {asset_id}", output={"asset_id": asset_id}, kind="plan")
    thr = float(params.get("threshold_pct", 100.0))
    conf = ctx.delegate("grid_monitoring", "confirm_overload", asset_id=asset_id, threshold_pct=thr)
    if not conf["confirmed"] and not params.get("force"):
        return {"summary": conf["summary"] + " — no corrective action needed.", "result": {"asset_id": asset_id, "confirmed": False, "loading_pct": conf["loading_pct"]},
                "confidence": conf["confidence"], "confidence_basis": conf.get("confidence_basis"), "data_class": "measured"}
    gctx = ctx.delegate("grid_monitoring", "asset_context", asset_id=asset_id)
    hist = _try(ctx, "load_forecasting", "assess_asset", asset_id=asset_id)
    health = _try(ctx, "asset_health", "assess", asset_id=asset_id)
    plan = ctx.delegate("network_planning", "plan_capacity", asset_id=asset_id, target_loading_pct=thr)
    cites = _cite(ctx, "transformer overload response procedure")
    loading, asset = conf["loading_pct"], conf["asset"]
    kva = asset.get("rated_kva")
    transfer, upgrade, shed = plan.get("transfer"), plan.get("upgrade"), plan.get("shedding")
    sev = "critical" if loading >= 120 else "high"
    actions: list[dict] = []
    verify = None
    if transfer:
        ptype, targets = "switching", ["SCADA", "OMS"]
        for s in transfer.get("steps", []):
            actions.append(_switch_action(s["switch"], s["action"], s.get("reason") or "transfer load away from the overloaded transformer"))
        verify = {"type": "loading_below", "asset_id": asset_id, "pct": thr}
        headline = f"Transfer load away from {asset_id} by switching {', '.join(f'{s['action']} {s['switch']}' for s in transfer['steps'])}"
        impact = {"loading_before_pct": loading, "loading_after_pct": transfer.get("trafo_loading_after_pct"), "min_voltage_pu_after": transfer.get("min_vm_pu_after"), "max_loading_pct_elsewhere": transfer.get("max_loading_pct_after")}
    elif upgrade:
        ptype, targets = "capacity_upgrade", ["SCADA", "ASSET"]
        actions.append({"type": "advice", "title": "Schedule capacity upgrade", "detail": upgrade.get("description"), "steps": upgrade.get("steps")})
        headline = f"Upgrade {asset_id}: {upgrade.get('description')}"
        impact = {"loading_before_pct": loading, "loading_after_pct": upgrade.get("trafo_loading_after_pct"), "new_rating_mva": upgrade.get("new_rating_mva"), "note": upgrade.get("note")}
    else:
        ptype, targets = "maintenance", ["SCADA", "ASSET"]
        actions.append({"type": "advice", "title": "Monitor and manage load", "detail": "No load-flow-verified relief option is available; keep under thermal monitoring and manage demand."})
        headline = f"Manage {asset_id} load under thermal monitoring (no verified relief option)"
        impact = {"loading_before_pct": loading}
    if shed and shed.get("load_shed_mw") is not None:
        impact["last_resort_load_shed_mw"] = shed["load_shed_mw"]
    f_load, p_load = gctx.get("feeder_loading_pct"), gctx.get("ptr_loading_pct")
    cons = gctx["consumers"]
    hours100 = ((hist or {}).get("history") or {}).get("hours_above_100")
    evidence = {"asset": {"id": asset_id, "loading_pct": loading, "rated_kva": kva, "temp_c": (conf.get("telemetry") or {}).get("temp_c")}, "upstream_feeder_loading_pct": f_load, "upstream_ptr_loading_pct": p_load,
                "consumers": {"count": cons["consumers"], "by_category": cons["by_category"]}, "history_hours_above_100": hours100,
                "forecast": ((hist or {}).get("forecast") or {}).get("overload"), "health": ({"score": health["health"]["score"], "risk": health["health"]["risk_class"]} if health else None),
                "procedure_citations": cites}
    c, basis = _min_conf((conf["confidence"], "overload confirmation"), (plan.get("confidence"), "load-flow option study"))
    summary = (f"{asset_id} is at {loading}% of its {kva} kVA rating; upstream feeder {f_load}%, power transformer {p_load}%; {cons['consumers']} consumer(s) affected. "
               f"Recommendation: {headline}. Expected loading after: {impact.get('loading_after_pct')}%.")
    alts = [{"type": o["type"], "description": o.get("description"), "feasible": o.get("feasible"), "loading_after_pct": o.get("trafo_loading_after_pct")} for o in plan.get("options", [])[:6]]
    actions.append(_publish_action("recommendation", sev, asset_id, asset.get("asset_type"), f"Overload corrective recommendation for {asset_id}", summary,
                                   {"actions": [headline], "expected_impact": impact}, evidence, "agent:transformer_overload", targets))
    prop = _propose(ctx, type=ptype, title=headline[:240], summary=summary, severity=sev, target_asset_id=asset_id, actions=actions, verify=verify, expected_impact=impact, alternatives=alts,
                    evidence=evidence, confidence=c, confidence_basis=basis, data_class="calculated")
    return {"summary": summary + f" Proposal {prop['proposal_id']} is awaiting operator approval.", "result": {"asset_id": asset_id, "loading_pct": loading, "headline": headline, "impact": impact,
            "alternatives": alts, "evidence": evidence, "proposal": prop}, "confidence": c, "confidence_basis": basis, "data_class": "calculated", "proposals": [prop["proposal_id"]]}


# ---------------------------------------------------------------------------------------------- Scenario 2 — high power loss
def wf_high_power_loss(ctx: RunContext, params: dict, objective: Optional[str]) -> dict:
    hours = float(params.get("hours", 24))
    ctx.set_plan([{"agent": "power_loss", "task": "energy balance, DT stage, load-flow technical estimate"}, {"agent": "report_generation", "task": "loss report"},
                  {"agent": "orchestrator", "task": "recommendations & approval request"}])
    r = ctx.delegate("power_loss", "analyse_losses", feeder_id=params.get("feeder_id"), hours=hours)
    if not r.get("feeder"):
        return {"summary": r["summary"], "result": r, "confidence": 0.0, "data_class": "calculated"}
    fid, bal = r["feeder"], r["balance"]
    cites = _cite(ctx, "loss reduction methodology technical non-technical losses")
    recs = r.get("recommendations", [])
    result = {"feeder_id": fid, "balance": bal, "technical_loss_pct": r.get("technical_loss_pct"), "excess_pp": r.get("excess_pp"), "hotspots": r.get("hotspots"), "recommendations": recs}
    prop = None
    if not params.get("_embedded"):
        content = {"summary_paragraphs": [r["summary"], "Measured loss = feeder input energy − Σ distribution-transformer input energy (cumulative registers). The technical estimate is an AC load flow on the measured snapshot (calculated)."],
                   "kv": {"Feeder": fid, "Window (h)": hours, "Input (kWh)": bal["input_kwh"], "Σ DT input (kWh)": bal["dt_input_kwh"], "Measured loss (%)": bal["loss_pct"], "Technical estimate (%)": r.get("technical_loss_pct"), "Severity": bal["severity"]},
                   "tables": [{"title": "Feeder loss ranking", "columns": [("feeder_id", "Feeder"), ("input_kwh", "Input kWh", "float:1"), ("dt_input_kwh", "Σ DT kWh", "float:1"), ("loss_pct", "Loss %", "float:2"), ("severity", "Severity")],
                               "rows": r["overview"]["feeders"], "data_class": "calculated", "source": "telemetry energy registers"},
                              {"title": f"DT stage on {fid} (DT input vs Σ meters)", "columns": [("dt_id", "DT"), ("dt_input_kwh", "DT input kWh", "float:1"), ("metered_kwh", "Metered kWh", "float:1"), ("gap_pct", "Gap %", "float:2"), ("severity", "Severity")],
                               "rows": r.get("dt_stage") or [], "data_class": "calculated", "source": "telemetry energy registers (DT + smart meters)"}],
                   "recommendations": recs, "notes": [f"Knowledge-base reference: {c['title']}" for c in cites if c.get("title")][:3]}
        rep = _try(ctx, "report_generation", "build", kind="loss", title=f"Power loss report — {fid}", subtitle=f"Last {hours:g} h", content=content)
        result["report"] = (rep or {}).get("artifacts")
    if r.get("abnormal") or r.get("hotspots"):
        sev = "high" if bal["severity"] == "critical" else "medium"
        summary = r["summary"]
        actions = [{"type": "advice", "title": x["title"], "detail": x["detail"]} for x in recs]
        actions.append(_publish_action("power_loss", sev, fid, "feeder", f"Abnormal losses on {fid}", summary, {"actions": [x["title"] for x in recs]}, {"balance": bal, "hotspots": r.get("hotspots"), "citations": cites},
                                       "agent:high_power_loss", ["MDMS", "ERP"], "calculated"))
        prop = _propose(ctx, type="maintenance", title=f"Loss-reduction actions for {fid}", summary=summary, severity=sev, target_asset_id=fid, actions=actions,
                        expected_impact={"measured_loss_pct": bal["loss_pct"], "technical_estimate_pct": r.get("technical_loss_pct")}, alternatives=[], evidence={"balance": bal, "citations": cites},
                        confidence=r.get("confidence"), confidence_basis=r.get("confidence_basis"), data_class="calculated")
        result["proposal"] = prop
    return {"summary": r["summary"] + (f" Proposal {prop['proposal_id']} awaits approval." if prop else " Losses are within limits — no action proposed."), "result": result,
            "confidence": r.get("confidence"), "confidence_basis": r.get("confidence_basis"), "data_class": "calculated", "proposals": [prop["proposal_id"]] if prop else []}


# ---------------------------------------------------------------------------------------------- Scenario 3 — voltage violation
def wf_voltage_violation(ctx: RunContext, params: dict, objective: Optional[str]) -> dict:
    ctx.set_plan([{"agent": "voltage_optimization", "task": "identify affected buses/feeders, RMS profile, load flow, capacitor/tap options"}, {"agent": "orchestrator", "task": "expected improvement & approval request"}])
    r = ctx.delegate("voltage_optimization", "analyse_violations", feeder_id=params.get("feeder_id"), substation_id=params.get("substation_id"))
    if not r.get("violations"):
        return {"summary": "No voltage violation is active — no corrective action needed.", "result": r, "confidence": 0.95, "data_class": "measured"}
    cites = _cite(ctx, "voltage regulation capacitor bank tap changer procedure")
    worst, fid = r["worst"], r["feeder_id"]
    cap, opts = r.get("best_capacitor"), (r.get("options") or {})
    actions, alts, ptype, impact = [], [], "capacitor", {"min_voltage_before_pu": worst["v_pu"]}
    if cap:
        impact.update(min_voltage_after_pu=num(cap["min_vm_after_pu"], 4), loss_reduction_kw=num(cap.get("loss_reduction_kw"), 2), calculated_by="AC load flow (before/after)")
        headline = f"Switch in a {cap['q_mvar']} Mvar capacitor bank at {cap['bus']} (min voltage {cap['min_vm_before_pu']:.4f} → {cap['min_vm_after_pu']:.4f} pu)"
        actions.append({"type": "advice", "title": "Capacitor bank", "detail": headline})
    else:
        headline = f"Review voltage regulation on {fid}: {r['summary']}"
        ptype = "tap_change"
        actions.append({"type": "advice", "title": "Voltage regulation review", "detail": "No load-flow-verified capacitor placement improves the minimum voltage; review OLTC set-point and feeder conductor."})
    tap = (opts.get("tap_setting") or {})
    for t in (tap.get("recommendations") or tap.get("changes") or [])[:3]:
        alts.append({"type": "tap_change", "detail": t})
    for c in (opts.get("capacitor_placement") or {}).get("recommendations", [])[1:4]:
        alts.append({"type": "capacitor", "bus": c.get("bus"), "q_mvar": c.get("q_mvar"), "min_vm_after_pu": c.get("min_vm_after_pu")})
    sev = "high" if worst.get("class") in ("critical", "high") else "medium"
    summary = f"{r['summary']}. Recommendation: {headline}."
    ev = {"worst": worst, "affected_feeders": r.get("affected_feeders"), "profile_min_v_pu": (r.get("profile") or {}).get("min_v_pu"), "load_flow_min_voltage": (r.get("load_flow") or {}).get("min_voltage"), "citations": cites}
    actions.append(_publish_action("voltage_violation", sev, fid, "feeder", f"Voltage violation on {fid}", summary, {"actions": [headline], "expected_impact": impact}, ev, "agent:voltage_violation", ["SCADA"], "calculated"))
    c, basis = _min_conf((r.get("confidence"), "load-flow option study"))
    prop = _propose(ctx, type=ptype, title=headline[:240], summary=summary, severity=sev, target_asset_id=fid, actions=actions, expected_impact=impact, alternatives=alts, evidence=ev,
                    confidence=c, confidence_basis=basis, data_class="calculated")
    return {"summary": summary + f" Proposal {prop['proposal_id']} awaits approval (set-point changes are executed by the operator in SCADA; the simulator exposes switching only).", "result": {**{k: r.get(k) for k in ("worst", "feeder_id", "affected_feeders")}, "impact": impact, "alternatives": alts, "proposal": prop},
            "confidence": c, "confidence_basis": basis, "data_class": "calculated", "proposals": [prop["proposal_id"]]}


# ---------------------------------------------------------------------------------------------- Scenario 4 — feeder outage
def wf_feeder_outage(ctx: RunContext, params: dict, objective: Optional[str]) -> dict:
    feeder = params.get("feeder_id")
    ctx.set_plan([{"agent": "grid_monitoring", "task": "detect feeder interruption"}, {"agent": "fault_detection", "task": "SCADA fault indication & dark assets"},
                  {"agent": "outage_management", "task": "affected assets/consumers, duration, alternate supply, restoration plan (load flow)"}, {"agent": "report_generation", "task": "outage report"},
                  {"agent": "orchestrator", "task": "restoration proposal for approval"}])
    if not feeder:
        scan = ctx.delegate("grid_monitoring", "scan_issues")
        ou = [i for i in scan["issues"] if i["type"] == "outage"]
        if not ou:
            return {"summary": "No feeder interruption is active.", "result": {"issues": scan["issues"]}, "confidence": 0.95, "data_class": "measured"}
        feeder = ou[0].get("feeder_id") or ou[0]["asset_id"]
        ctx.note("orchestrator", f"Selected feeder outage: {feeder}", output={"feeder_id": feeder}, kind="plan")
    fault = ctx.delegate("fault_detection", "locate_fault", feeder_id=feeder)
    om = ctx.delegate("outage_management", "analyse_outage", feeder_id=feeder, fault_switch=fault.get("fault_switch"), breaker=fault.get("breaker"))
    cites = _cite(ctx, "feeder outage restoration procedure isolation tie switch")
    aff, steps, rec = om["affected"], om["plan_steps"], om.get("outage") or {}
    result = {"feeder_id": feeder, "outage": rec, "fault": {"switch": fault.get("fault_switch"), "breaker": fault.get("breaker")}, "dt_count": aff["dt_count"], "customers": aff["customers"],
              "duration_min": rec.get("duration_min"), "plan_steps": steps, "restored_pct": om.get("restored_pct"), "final_metrics": om.get("final_metrics"), "simulator_paths": om.get("simulator_paths"), "citations": cites}
    prop = None
    sev = "critical" if aff["customers"] else "high"
    if not params.get("_embedded"):
        rows = [{"step": i + 1, "action": s["action"], "asset": s["asset_id"], "reason": s.get("reason")} for i, s in enumerate(steps)]
        content = {"summary_paragraphs": [om["summary"], fault["summary"]],
                   "kv": {"Feeder": feeder, "DTs without supply": aff["dt_count"], "Consumers affected": aff["customers"], "Outage duration (min)": rec.get("duration_min"), "Fault indication": fault.get("fault_switch"),
                          "Plan restores (%)": om.get("restored_pct"), "Predicted min voltage (pu)": (om.get("final_metrics") or {}).get("min_vm_pu")},
                   "tables": [{"title": "Proposed restoration sequence", "columns": [("step", "#"), ("action", "Action"), ("asset", "Switch"), ("reason", "Reason")], "rows": rows, "data_class": "calculated", "source": "AC load flow + SCADA indication"},
                              {"title": "Affected distribution transformers", "columns": [("asset_id", "DT"), ("consumers", "Consumers")], "rows": aff.get("dts", []), "data_class": "calculated", "source": "connectivity traversal"}],
                   "recommendations": ([{"title": "Execute the restoration sequence", "severity": sev, "detail": f"restores {om.get('restored_pct')}% of the affected load; every step is validated by the simulator before it is applied"}] if steps else []),
                   "notes": [f"Knowledge-base reference: {c['title']}" for c in cites if c.get("title")][:3]}
        rep = _try(ctx, "report_generation", "build", kind="outage", title=f"Outage report — {feeder}", subtitle="Feeder interruption and restoration plan", content=content)
        result["report"] = (rep or {}).get("artifacts")
    if steps:
        actions = [_switch_action(s["asset_id"], s["action"], s.get("reason") or "restoration step") for s in steps]
        pct = om.get("restored_pct")
        verify_ids = list(om.get("restored_dts") or [])
        impact = {"restored_pct": pct, "restored_load_mw": ((om.get("restoration") or {}).get("recommended_plan") or {}).get("restored_load_mw"), "predicted_min_voltage_pu": (om.get("final_metrics") or {}).get("min_vm_pu"),
                  "predicted_max_loading_pct_elsewhere": (om.get("final_metrics") or {}).get("max_loading_pct"), "consumers_affected": aff["customers"], "restored_dts": om.get("restored_dts"), "stranded_dts": om.get("stranded_dts"), "restored_consumers": om.get("restored_consumers"),
                  "load_flow_verified": om.get("load_flow_verified", True), "warnings": om.get("warnings") or []}
        if not om.get("load_flow_verified", True):
            tie_used = next((s["asset_id"] for s in steps if s["action"] == "close" and s["asset_id"].startswith("SW-TIE")), None)
            sp = next((p for p in (om.get("simulator_paths") or []) if p.get("tie_switch_id") == tie_used), {})
            impact.update(restored_pct=None, restored_load_mw=None, predicted_min_voltage_pu=None, predicted_max_loading_pct_elsewhere=None,
                          simulator_estimate={"tie": tie_used, "restorable_load_kva": sp.get("restorable_load_kva"), "spare_capacity_kva": sp.get("spare_capacity_kva"), "neighbour_loading_pct": sp.get("neighbour_loading_pct"),
                                              "would_overload": sp.get("would_overload")})
        summary = f"{om['summary']}. Fault indication: {fault.get('fault_switch') or 'none'}."
        actions.append(_publish_action("restoration_plan", sev, feeder, "feeder", f"Restoration plan for {feeder}", summary, {"actions": [f"{s['action']} {s['asset_id']}" for s in steps], "expected_impact": impact},
                                       {"fault": result["fault"], "citations": cites}, "agent:feeder_outage", ["OMS", "SCADA"], "calculated"))
        c, basis = _min_conf((om["confidence"], "restoration plan"), (fault.get("confidence"), "fault indication"))
        prop = _propose(ctx, type="restoration_plan", title=f"Restore {feeder}: " + " → ".join(f"{s['action']} {s['asset_id']}" for s in steps)[:200], summary=summary, severity=sev, target_asset_id=feeder,
                        actions=actions, verify={"type": "energised", "asset_ids": verify_ids, "min_v_pu": 0.5} if verify_ids else None, expected_impact=impact,
                        alternatives=[{"switch": o.get("switch"), "feasible": o.get("feasible"), "restored_pct": o.get("restored_pct"), "min_vm_pu": o.get("min_vm_pu")} for o in ((om.get("restoration") or {}).get("options") or [])],
                        evidence={"fault": result["fault"], "simulator_paths": om.get("simulator_paths"), "citations": cites}, confidence=c, confidence_basis=basis, data_class="calculated")
        result["proposal"] = prop
    msg = om["summary"] + (f" Proposal {prop['proposal_id']} awaits operator approval before any switching." if prop else " No restoration plan could be derived — manual restoration required.")
    return {"summary": msg, "result": result, "confidence": (prop and 0.9) or 0.4, "confidence_basis": "see proposal", "data_class": "calculated", "proposals": [prop["proposal_id"]] if prop else []}


# ---------------------------------------------------------------------------------------------- D6 — executive summary
_SUB = {"overload": ("transformer_overload", "asset_id"), "outage": ("feeder_outage", "feeder_id"), "voltage": ("voltage_violation", "feeder_id"), "loss": ("high_power_loss", "feeder_id")}


def wf_executive_summary(ctx: RunContext, params: dict, objective: Optional[str]) -> dict:
    from app.core import settings_service as ss

    mi = params.get("max_issues")
    max_issues = int(mi) if mi is not None else int(ss.get_setting("agents.max_issues_in_summary", 5))
    ctx.set_plan([{"agent": "grid_monitoring", "task": "enumerate critical/high issues"}, {"agent": "orchestrator", "task": f"investigate up to {max_issues} issues with the specialised workflows"},
                  {"agent": "energy_analytics", "task": "energy context"}, {"agent": "report_generation", "task": "executive report"}, {"agent": "orchestrator", "task": "recommended actions → proposals (approval required)"}])
    scan = ctx.delegate("grid_monitoring", "scan_issues")
    issues = scan["issues"]
    energy = _try(ctx, "energy_analytics", "energy_picture", hours=24.0)
    done: list[dict] = []
    proposals: list[str] = []
    investigated = 0
    seen_outage_feeders: set[str] = set()
    for it in issues:
        if investigated >= max_issues:
            break
        sub = _SUB.get(it["type"])
        if not sub:
            continue
        wf_name, key = sub
        if it["type"] == "outage":
            fid = it.get("feeder_id") or it["asset_id"]
            if fid in seen_outage_feeders:  # the OMS also lists the DT-level outages nested inside a feeder outage: one investigation / one proposal per feeder
                ctx.note("orchestrator", f"Skipped {it['asset_id']}: already covered by the outage investigation of feeder {fid}", output={"issue": it, "feeder_id": fid},
                         summary=f"nested outage on {it['asset_id']} (same feeder {fid})", kind="plan")
                continue
            seen_outage_feeders.add(fid)
            p = {"feeder_id": fid, "_embedded": True}
        elif it["type"] == "overload":
            if it["asset_type"] not in ("distribution_transformer", "power_transformer"):
                continue
            p = {"asset_id": it["asset_id"], "_embedded": True}
        else:
            p = {key: it.get("feeder_id") or it["asset_id"], "_embedded": True}
        ctx.note("orchestrator", f"Investigating issue {investigated + 1}: {it['title']}", output={"workflow": wf_name, "params": p, "issue": it}, summary=f"{wf_name} for {it['asset_id']}", kind="plan")
        ctx.plan_locked = True  # the executive summary keeps its own plan; sub-workflow plans are recorded as sub-plans only
        try:
            res = WORKFLOWS[wf_name](ctx, p, None)
        except StepFailed as e:
            res = {"summary": f"investigation failed: {e}", "result": {}, "proposals": []}
            ctx.note("orchestrator", f"Investigation of {it['asset_id']} failed", output={"error": str(e)}, summary=str(e), kind="plan")
        finally:
            ctx.plan_locked = False
        investigated += 1
        done.append({"issue": it, "workflow": wf_name, "summary": res.get("summary"), "result": res.get("result"), "proposals": res.get("proposals", [])})
        proposals += res.get("proposals", [])
    # correlate: alerts per asset vs measured state
    ctx.note("orchestrator", "Correlating alerts, telemetry and outages", output={"issues": len(issues), "investigated": investigated},
             summary=f"{len(issues)} issue(s) listed; {investigated} investigated in depth; {sum(len(i.get('alert_ids', [])) for i in issues)} related alert(s)", kind="plan")
    counts = scan["counts"]
    cites = _cite(ctx, "alert severity policy escalation critical grid events")
    paras = [f"Grid status: {scan['summary']}."]
    if energy:
        paras.append(energy["summary"] + ".")
    if proposals:
        paras.append(f"{len(proposals)} corrective proposal(s) were prepared and are waiting for operator approval; no action has been executed.")
    elif issues:
        paras.append("No automatic corrective proposal could be derived for the listed issues; manual review is required.")
    else:
        paras.append("No critical grid issue is active; the grid is operating within limits.")
    recs = []
    for d in done:
        for pid in d["proposals"]:
            recs.append({"title": d["summary"].split(". Recommendation:")[-1][:160] if "Recommendation:" in (d["summary"] or "") else d["issue"]["title"], "severity": d["issue"]["severity"], "detail": (d["summary"] or "")[:300], "proposal_id": pid})
    content = {"summary_paragraphs": paras,
               "kv": {"Issues listed": len(issues), "Investigated in depth": investigated, "Active outages": counts.get("outage", 0), "Overloads (>100%)": counts.get("overload", 0), "Voltage-violation feeders": counts.get("voltage", 0),
                      "Pending proposals": len(proposals)},
               "tables": [{"title": "Critical and high issues", "columns": [("severity", "Severity"), ("type", "Type"), ("asset_id", "Asset"), ("title", "Finding")], "rows": issues, "data_class": "measured", "source": "telemetry, alerts, outages"}],
               "recommendations": recs, "notes": ["Every recommendation is a proposal: nothing is executed without an authorised human approval.", *[f"Knowledge-base reference: {c['title']}" for c in cites if c.get("title")][:2]]}
    if energy:
        e = energy["energy"]
        content["tables"].append({"title": "Energy by source (last 24 h)", "columns": [("source", "Source"), ("mwh", "MWh", "float:2")],
                                  "rows": [{"source": "Grid import", "mwh": e["grid_import_mwh"]}, {"source": "Solar", "mwh": e["solar_mwh"]}, {"source": "Battery discharge", "mwh": e["bess_discharge_mwh"]}], "data_class": "measured", "source": "energy registers"})
    rep = _try(ctx, "report_generation", "build", kind="executive", title="Executive summary — critical grid issues", subtitle=objective or "Investigation of all critical grid issues", content=content)
    summary = " ".join(paras)
    return {"summary": summary, "result": {"issues": issues, "investigated": [{"issue": d["issue"], "workflow": d["workflow"], "summary": d["summary"], "proposals": d["proposals"]} for d in done], "energy": (energy or {}).get("energy"),
            "report": (rep or {}).get("artifacts"), "recommendations": recs}, "confidence": 0.9, "confidence_basis": "each investigated issue carries its own confidence (see steps); the issue list is a direct read of live data",
            "data_class": "ai_inferred", "proposals": proposals}


def wf_investigate(ctx: RunContext, params: dict, objective: Optional[str]) -> dict:
    """General 'what is the state of the grid' request: scan + energy, no deep dives, no proposals."""
    return wf_executive_summary(ctx, {**params, "max_issues": 0}, objective)


WORKFLOWS = {"transformer_overload": wf_transformer_overload, "high_power_loss": wf_high_power_loss, "voltage_violation": wf_voltage_violation, "feeder_outage": wf_feeder_outage,
             "executive_summary": wf_executive_summary, "investigate": wf_investigate}

WORKFLOW_CATALOG = [
    {"key": "transformer_overload", "name": "Transformer overload investigation", "scenario": 1, "params": [{"key": "asset_id", "label": "Transformer (optional — worst one if empty)", "type": "asset"}],
     "description": "Confirm overload, retrieve context, analyse history/forecast/health, evaluate alternative supply and capacity options by load flow, request approval, publish to IT/OT."},
    {"key": "high_power_loss", "name": "High power-loss investigation", "scenario": 2, "params": [{"key": "feeder_id", "label": "Feeder (optional — worst if empty)", "type": "asset"}, {"key": "hours", "label": "Window (h)", "type": "number", "default": 24}],
     "description": "Energy balance input vs output, DT-stage gaps, hotspots, load-flow technical estimate, recommendations and a report."},
    {"key": "voltage_violation", "name": "Voltage violation investigation", "scenario": 3, "params": [{"key": "feeder_id", "label": "Feeder (optional)", "type": "asset"}],
     "description": "Affected buses/feeders, RMS profile, load flow, capacitor/tap options with calculated voltage improvement, approval request."},
    {"key": "feeder_outage", "name": "Feeder outage investigation", "scenario": 4, "params": [{"key": "feeder_id", "label": "Feeder (optional — active outage if empty)", "type": "asset"}],
     "description": "Fault indication, affected assets and consumers, duration, alternate supply paths, ranked restoration plan, outage report, approval → simulator switching → verification."},
    {"key": "executive_summary", "name": "Executive summary of critical issues", "scenario": 6, "params": [{"key": "max_issues", "label": "Max issues investigated in depth", "type": "number", "default": 5}],
     "description": "Investigate all critical grid issues with the specialised workflows and prepare an executive report with recommended actions (all pending approval)."},
]


# ---------------------------------------------------------------------------------------------- objective routing
_ASSET_RE = re.compile(r"\b(DT-\d{3,5}|PTR-SS\d{2}-\d|FDR-SS\d{2}-\d{2}|SS\d{2})\b", re.I)


def route_objective(objective: str, llm: Any = None) -> tuple[str, dict, bool]:
    """objective text → (workflow, params, llm_used). Deterministic keyword router; an optional LLM may choose among the SAME whitelist."""
    text = (objective or "").strip()
    params: dict[str, Any] = {}
    for m in _ASSET_RE.finditer(text):
        a = m.group(1).upper()
        if a.startswith("FDR"):
            params["feeder_id"] = a
        elif a.startswith(("DT", "PTR")):
            params["asset_id"] = a
        elif a.startswith("SS"):
            params["substation_id"] = a
    low = text.lower()
    if llm is not None and getattr(llm, "available", False):
        try:
            from app.modules.ai.llm.base import ChatMessage

            msg = [ChatMessage("system", "Choose exactly one workflow key from: " + ", ".join(WORKFLOWS) + '. Reply JSON {"workflow": "..."} only.'), ChatMessage("user", text)]
            import json

            data = json.loads(llm.chat(msg, json_mode=True, temperature=0.0, purpose="agent_route").text)
            if data.get("workflow") in WORKFLOWS:
                return data["workflow"], params, True
        except Exception:  # noqa: BLE001 — fall back to the deterministic router
            log.info("LLM routing failed; using rules", exc_info=True)
    if any(w in low for w in ("executive", "summary", "all critical", "all grid", "critical grid", "grid issues", "status of the grid")):
        return "executive_summary", params, False
    if any(w in low for w in ("outage", "interruption", "trip", "restor", "de-energ", "no supply", "blackout")):
        return "feeder_outage", params, False
    if any(w in low for w in ("overload", "overloaded", "over-load", "loaded above", "transformer loading")):
        return "transformer_overload", params, False
    if any(w in low for w in ("voltage", "undervoltage", "overvoltage", "capacitor", "tap")):
        return "voltage_violation", params, False
    if any(w in low for w in ("loss", "losses", "theft", "energy balance", "at&c")):
        return "high_power_loss", params, False
    if params.get("asset_id"):  # "Why is DT-0169 so high?" - a named transformer with no other cue: check its loading (says honestly when it is NOT overloaded)
        return "transformer_overload", params, False
    return "investigate", params, False


def run_workflow(ctx: RunContext, wf: str, params: dict, objective: Optional[str], agent_key: Optional[str] = None) -> dict:
    llm_used = False
    if wf == "auto":
        from app.modules.ai.llm import get_provider

        try:
            provider = get_provider()
        except Exception:  # noqa: BLE001
            provider = None
        wf, routed, llm_used = route_objective(objective or "", provider)
        params = {**routed, **params}
        ctx.note("orchestrator", f"Objective routed to workflow '{wf}'", output={"objective": objective, "workflow": wf, "params": params, "llm_used": llm_used},
                 summary=f"deterministic router → {wf}" if not llm_used else f"LLM-assisted router → {wf} (whitelisted workflows only)", kind="plan")
    if wf.startswith("playbook:"):
        from app.modules.agents import playbooks

        return playbooks.run_playbook(ctx, wf.split(":", 1)[1], params)
    if wf.startswith("agent:"):
        key = wf.split(":", 1)[1]
        skill = params.get("skill")
        from app.modules.agents.agents import AGENT_SPECS

        spec = AGENT_SPECS.get(key)
        if spec is None:
            raise StepFailed(f"unknown agent '{key}'")
        skill = skill or spec.skills[0]
        if skill not in spec.skills:
            raise StepFailed(f"agent '{key}' has no skill '{skill}'")
        res = ctx.delegate(key, skill, **(params.get("args") or {}))
        return {"summary": res["summary"], "result": res, "confidence": res.get("confidence"), "confidence_basis": res.get("confidence_basis"), "data_class": res.get("data_class")}
    fn = WORKFLOWS.get(wf)
    if fn is None:
        raise StepFailed(f"unknown workflow '{wf}'")
    out = fn(ctx, params, objective)
    out["llm_used"] = llm_used
    return out
