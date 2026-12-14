"""The ten specialised agents.

Each agent has: defined responsibilities, a tool WHITELIST (enforced by `RunContext.call`, on top of per-tool RBAC), an
input/output schema, a permission level (read | analyse | propose — never execute) and a set of *skills* (methods). A skill calls
tools only through `self.call`, so every step is logged with evidence, confidence and data_class, and returns a result dict with
at least `summary`. Skills are deterministic (rules + engines + services) and therefore work with `ai.provider = none`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from app.modules.agents.common import SEV_RANK, num


@dataclass
class AgentSpec:
    key: str
    name: str
    description: str
    responsibilities: list[str]
    allowed_tools: list[str]
    permission_level: str = "analyse"
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    skills: list[str] = field(default_factory=list)


_OUT = {"type": "object", "properties": {"summary": {"type": "string"}, "confidence": {"type": "number"}, "data_class": {"type": "string"}, "evidence": {"type": "object"}}}


def _in(**props: str) -> dict[str, Any]:
    return {"type": "object", "properties": {k: {"type": v} for k, v in props.items()}}


AGENT_SPECS: dict[str, AgentSpec] = {s.key: s for s in [
    AgentSpec("grid_monitoring", "Grid Monitoring Agent", "Watches live RMS data, alerts and outages; confirms and prioritises issues.",
              ["Scan the grid for overloads, voltage violations, outages and critical alerts", "Confirm an issue against live measurements", "Retrieve asset and network context"],
              ["telemetry.overloaded", "telemetry.voltage_violations", "telemetry.latest", "alerts.list", "outages.active", "assets.get", "assets.context", "assets.consumers", "rms.feeder_profile"],
              "read", _in(asset_id="string", threshold_pct="number"), _OUT, ["scan_issues", "confirm_overload", "asset_context"]),
    AgentSpec("load_forecasting", "Load Forecasting Agent", "Analyses historical loading and forecasts demand / overload risk.",
              ["Summarise historical loading", "Forecast the next 24–48 h with prediction intervals", "State forecast validity (history length, back-test metrics)"],
              ["telemetry.series_summary", "forecast.predict", "anomaly.detect", "assets.get"], "analyse", _in(asset_id="string", horizon_h="integer"), _OUT, ["assess_asset"]),
    AgentSpec("fault_detection", "Fault Detection Agent", "Detects and localises feeder faults from SCADA indications and RMS data.",
              ["Read the SCADA fault indication (faulted section, tripped breaker)", "Profile voltage along the feeder", "List de-energised assets"],
              ["outages.fault_indication", "outages.active", "outages.get", "outages.affected", "rms.feeder_profile", "telemetry.latest", "alerts.list", "assets.context", "topology.impact"],
              "analyse", _in(feeder_id="string"), _OUT, ["locate_fault"]),
    AgentSpec("power_loss", "Power Loss Analytics Agent", "Finds abnormal technical/non-technical losses by comparing input and output energy.",
              ["Energy balance per feeder (input vs Σ DT input)", "DT stage gap (DT input vs Σ meters)", "Compare measured loss with the load-flow technical estimate", "Rank loss hotspots"],
              ["losses.feeder_balance", "loadflow.run", "telemetry.latest", "assets.context", "anomaly.detect"], "analyse", _in(feeder_id="string", hours="number"), _OUT, ["analyse_losses"]),
    AgentSpec("asset_health", "Asset Health Agent", "Assesses transformer health and ageing risk.",
              ["Health index with drivers", "Temperature and overload history", "Indicative remaining life (labelled)"],
              ["health.assess", "telemetry.series_summary", "assets.get", "anomaly.detect"], "analyse", _in(asset_id="string"), _OUT, ["assess"]),
    AgentSpec("voltage_optimization", "Voltage Optimization Agent", "Analyses voltage violations and evaluates capacitor/tap corrections with load flow.",
              ["Identify affected feeders and buses", "Analyse the RMS voltage profile", "Run load flow and evaluate capacitor/tap options with calculated improvement"],
              ["telemetry.voltage_violations", "rms.feeder_profile", "loadflow.run", "loadflow.voltage_options", "assets.context", "assets.get"], "propose",
              _in(feeder_id="string", substation_id="string"), _OUT, ["analyse_violations"]),
    AgentSpec("outage_management", "Outage Management Agent", "Assesses outages and recommends load-flow-verified restoration plans.",
              ["Affected downstream assets and consumers", "Outage duration", "Alternate supply paths", "Rank restoration options and compose the switching sequence"],
              ["outages.active", "outages.get", "outages.affected", "topology.impact", "topology.ties", "loadflow.restoration", "assets.consumers", "assets.context", "assets.get"], "propose",
              _in(feeder_id="string"), _OUT, ["analyse_outage"]),
    AgentSpec("energy_analytics", "Energy Analytics Agent", "Energy by source, peak demand and period comparisons.",
              ["Grid vs solar vs battery energy", "Peak demand", "Comparison with the previous window", "Answer data questions via the NL query engine"],
              ["energy.summary", "nlq.ask", "telemetry.latest", "telemetry.series_summary"], "analyse", _in(hours="number"), _OUT, ["energy_picture"]),
    AgentSpec("network_planning", "Network Planning Agent", "Capacity planning and corrective-option studies.",
              ["Peak-loading trend and growth headroom", "Capacity-upgrade sizing", "Overload-relief options verified by load flow"],
              ["capacity.plan", "loadflow.overload_relief", "loadflow.run", "forecast.predict", "assets.get"], "propose", _in(asset_id="string"), _OUT, ["plan_capacity"]),
    AgentSpec("report_generation", "Report Generation Agent", "Compiles executive and incident reports (PDF + Markdown) with provenance.",
              ["Assemble findings into reports", "Cite knowledge-base procedures", "Attach artefacts to the run"],
              ["report.build", "kb.search", "nlq.ask"], "analyse", _in(kind="string"), _OUT, ["build"]),
]}

# non-agent actors: the orchestrator may only create proposals / look up procedures; the execution actor is used by approved execution only
SYSTEM_AGENT_TOOLS: dict[str, list[str]] = {
    "orchestrator": ["proposal.create", "kb.search"],
    "execution": ["execute.switching", "execute.publish_insight", "verify.effect"],
}

_LOAD_TYPES = ("distribution_transformer", "power_transformer", "feeder")


def _sev_of_loading(p: float) -> str:
    return "critical" if p >= 120 else ("high" if p >= 100 else "medium")


def _issue_type(category: str) -> str:
    c = (category or "").lower()
    if "overload" in c:
        return "overload"
    if "voltage" in c:
        return "voltage"
    if "outage" in c or "supply" in c or "failure" in c:
        return "outage"
    if "loss" in c:
        return "loss"
    return "other"


class Agent:
    key = ""

    def __init__(self, ctx: Any):
        self.ctx = ctx

    def call(self, tool: str, required: bool = True, **args: Any):
        return self.ctx.call(self.key, tool, required=required, **args)

    @staticmethod
    def result(summary: str, data_class: str = "calculated", confidence: Optional[float] = None, basis: Optional[str] = None, evidence: Optional[dict] = None, **data: Any) -> dict:
        return {"summary": summary, "data_class": data_class, "confidence": confidence, "confidence_basis": basis, "evidence": evidence, **data}


# ================================================================================================ 1. grid monitoring
class GridMonitoringAgent(Agent):
    key = "grid_monitoring"

    def scan_issues(self, limit: int = 30) -> dict:
        ov = self.call("telemetry.overloaded", threshold_pct=100.0).output
        vv = self.call("telemetry.voltage_violations").output
        al = self.call("alerts.list", severity="critical,high", active=True, limit=100).output
        ou = self.call("outages.active").output
        issues: dict[str, dict] = {}

        def add(typ: str, asset_id: str, atype: str, sev: str, title: str, feeder: Optional[str], evidence: dict, rank: float = 0.0) -> None:
            k = f"{typ}:{asset_id}"
            cur = issues.get(k)
            if cur is None:
                issues[k] = {"issue_id": k, "type": typ, "asset_id": asset_id, "asset_type": atype, "severity": sev, "title": title, "feeder_id": feeder, "evidence": evidence, "rank": rank, "alert_ids": []}
            elif SEV_RANK.get(sev, 0) > SEV_RANK.get(cur["severity"], 0):
                cur["severity"] = sev

        for o in ov["items"]:
            add("overload", o["asset_id"], o["asset_type"], _sev_of_loading(o["loading_pct"]), f"{o['name'] or o['asset_id']} loaded {o['loading_pct']}%", o.get("feeder_id"),
                {"loading_pct": o["loading_pct"], "rated_kva": o.get("rated_kva"), "temp_c": o.get("temp_c")}, o["loading_pct"])
        for o in ou["items"]:
            add("outage", o["root_asset_id"], o.get("root_asset_type") or "feeder", "critical" if (o.get("customers_affected") or 0) > 0 else "high",
                f"Outage on {o.get('root_asset_name') or o['root_asset_id']} — {o.get('customers_affected', 0)} consumers", o.get("feeder_id") or o["root_asset_id"],
                {"outage_id": o["id"], "customers_affected": o.get("customers_affected"), "duration_min": o.get("duration_min"), "fault_type": o.get("fault_type")}, float(o.get("customers_affected") or 0))
        worst_v: dict[str, dict] = {}
        for v in vv["items"]:
            f = v.get("feeder_id") or v["asset_id"]
            if f not in worst_v or abs(v["v_pu"] - 1) > abs(worst_v[f]["v_pu"] - 1):
                worst_v[f] = v
        for f, v in worst_v.items():
            add("voltage", f, "feeder", "high" if v["class"] in ("critical", "high") else "medium", f"{v['direction']}voltage {v['v_pu']} pu at {v['asset_id']}", f, {"worst_asset": v["asset_id"], "v_pu": v["v_pu"], "class": v["class"]}, abs(v["v_pu"] - 1) * 100)
        for a in al["items"]:
            typ = _issue_type(a.get("category") or "")
            if typ == "other":
                add("other", a["asset_id"], a.get("asset_type") or "asset", a["severity"], a["title"], a.get("feeder_id"), {"category": a.get("category"), "value": a.get("value")}, 0.0)
                issues[f"other:{a['asset_id']}"]["alert_ids"].append(a["id"])
                continue
            key = f"{typ}:{a['asset_id']}"
            if key not in issues and typ == "voltage":
                key = f"voltage:{a.get('feeder_id') or a['asset_id']}"
            if key in issues:
                issues[key]["alert_ids"].append(a["id"])
            else:
                add(typ, a["asset_id"], a.get("asset_type") or "asset", a["severity"], a["title"], a.get("feeder_id"), {"category": a.get("category"), "value": a.get("value"), "threshold": a.get("threshold")}, 0.0)
                # add() files the issue under the ASSET-based key; `key` may have been re-pointed at the feeder-based
                # key above (voltage alerts), which add() never created -> KeyError (found by the final e2e run, D6).
                issues[f"{typ}:{a['asset_id']}"]["alert_ids"].append(a["id"])
        rows = sorted(issues.values(), key=lambda i: (-SEV_RANK.get(i["severity"], 0), -i["rank"]))[:limit]
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["type"]] = counts.get(r["type"], 0) + 1
        return self.result(f"{len(rows)} grid issue(s): " + (", ".join(f"{n} {t}" for t, n in counts.items()) if counts else "none — no overload, voltage violation, outage or critical alert is active"),
                           "measured", 0.95, "direct read of live measurements, alerts and outage records", {"sources": ["telemetry_latest", "alerts", "outages"]}, issues=rows, counts=counts)

    def confirm_overload(self, asset_id: str, threshold_pct: float = 100.0) -> dict:
        a = self.call("assets.get", asset_id=asset_id).output
        t = a.get("telemetry") or {}
        loading = t.get("loading_pct")
        confirmed = bool(loading is not None and loading >= threshold_pct and not t.get("stale"))
        return self.result((f"{asset_id} is at {loading}% of rating ({a.get('rated_kva')} kVA) — " + ("overload CONFIRMED" if confirmed else f"below the {threshold_pct:.0f}% threshold") + (", measurement stale" if t.get("stale") else "")),
                           "measured", 0.97 if loading is not None and not t.get("stale") else 0.3, "live RMS measurement" + (" (stale)" if t.get("stale") else ""), {"source": "telemetry_latest"},
                           confirmed=confirmed, loading_pct=loading, asset=a, telemetry=t)

    def asset_context(self, asset_id: str) -> dict:
        c = self.call("assets.context", asset_id=asset_id).output
        cons = self.call("assets.consumers", asset_id=asset_id).output
        feeder = next((u for u in c["upstream"] if u["asset_type"] == "feeder"), None)
        ptr = next((u for u in c["upstream"] if u["asset_type"] == "power_transformer"), None)
        f_load = ((feeder or {}).get("telemetry") or {}).get("loading_pct")
        p_load = ((ptr or {}).get("telemetry") or {}).get("loading_pct")
        return self.result(f"{asset_id}: feeder {c.get('feeder_id')} at {f_load}%, power transformer {(ptr or {}).get('asset_id')} at {p_load}%; {cons['consumers']} consumer(s) supplied; {len(c['tie_switches'])} tie point(s)",
                           "measured", 0.95, "registry topology + live telemetry", {"source": "asset_connections, telemetry_latest, consumers"},
                           context=c, consumers=cons, upstream_feeder=feeder, upstream_ptr=ptr, feeder_loading_pct=f_load, ptr_loading_pct=p_load)


# ================================================================================================ 2. load forecasting
class LoadForecastingAgent(Agent):
    key = "load_forecasting"

    def assess_asset(self, asset_id: str, horizon_h: int = 24, hours: float = 72.0) -> dict:
        h = self.call("telemetry.series_summary", asset_id=asset_id, fields=["loading_pct"], hours=hours, bucket="15m").output
        f = self.call("forecast.predict", required=False, asset_id=asset_id, field="loading_pct", horizon_h=horizon_h)
        st = (h.get("stats") or {}).get("loading_pct", {})
        txt = f"{asset_id} loading over the last {hours:g} h: max {st.get('max')}%, mean {st.get('mean')}%, {h.get('hours_above_100', 0)} h above 100%, {h.get('hours_above_80', 0)} h above 80%"
        if f.ok:
            txt += f"; forecast peak {f.output['peak']['value']}% ({'LIMITED HISTORY — not validated' if f.output.get('limited_history') else 'validated engine'})"
        else:
            txt += f"; forecast unavailable ({f.error})"
        return self.result(txt, "forecast" if f.ok else "measured", f.confidence if f.ok else 0.7, f.confidence_basis if f.ok else "history statistics only",
                           {"history_points": h.get("points")}, history=h, forecast=f.output if f.ok else None, forecast_error=None if f.ok else f.error)


# ================================================================================================ 3. fault detection
class FaultDetectionAgent(Agent):
    key = "fault_detection"

    def locate_fault(self, feeder_id: str) -> dict:
        fi = self.call("outages.fault_indication", feeder_id=feeder_id).output
        prof = self.call("rms.feeder_profile", required=False, feeder_id=feeder_id)
        dark = [p["asset_id"] for p in ((prof.output or {}).get("profile") or []) if p.get("supply_ok") is False or (p.get("v_pu") or 0) < 0.2] if prof.ok else []
        txt = (f"SCADA indicates a permanent fault behind {fi['fault_switch']} (breaker {fi['breaker']} tripped); {len(dark)} DT(s) show no supply" if fi.get("fault_switch")
               else f"no SCADA fault indication for {feeder_id}; {len(dark)} DT(s) show no supply — fault section must be assumed")
        return self.result(txt, "measured", 0.9 if fi.get("fault_switch") else 0.4, "fault indication from the SCADA event stream" if fi.get("fault_switch") else "no indication available",
                           {"source": "external_events, telemetry_latest"}, fault_switch=fi.get("fault_switch"), breaker=fi.get("breaker"), de_energised=dark, indication=fi)


# ================================================================================================ 4. power loss
class PowerLossAgent(Agent):
    key = "power_loss"

    def analyse_losses(self, feeder_id: Optional[str] = None, hours: float = 24.0) -> dict:
        overview = self.call("losses.feeder_balance", hours=hours, top=10).output
        rows = overview["feeders"]
        if not rows:
            return self.result("no feeder has enough energy-register samples in the window to balance", "calculated", 0.0, "no data", None, feeder=None, overview=overview, abnormal=False)
        pick = next((r for r in rows if r["feeder_id"] == feeder_id), None) if feeder_id else rows[0]
        if pick is None:
            pick = self.call("losses.feeder_balance", feeder_id=feeder_id, hours=hours).output["feeders"][0]
        fid = pick["feeder_id"]
        det = self.call("losses.feeder_balance", feeder_id=fid, hours=hours, top=8).output
        lf = self.call("loadflow.run", required=False, scope="feeder", scope_id=fid)
        tech_pct = None
        if lf.ok:
            s = lf.output
            tech_pct = None
            for b in (s.get("losses_by_feeder") or []):
                if b.get("feeder_id") == fid and b.get("load_mw"):
                    tech_pct = 100.0 * b["line_p_mw"] / (b["load_mw"] + b["line_p_mw"])
        measured = pick["loss_pct"]
        excess = (measured - tech_pct) if (measured is not None and tech_pct is not None) else None
        thr = overview["thresholds"]
        abnormal = measured is not None and measured >= thr["feeder_warn_pct"]
        hotspots = [d for d in (det.get("dt_stage") or []) if d["severity"] != "normal"][:5]
        recs = []
        if abnormal or hotspots:
            if excess is not None and excess > 2.0:
                recs.append({"title": f"Audit metering and unmetered tapping on {fid}", "severity": "high", "detail": f"measured line loss {measured}% exceeds the load-flow technical estimate {num(tech_pct, 2)}% by {num(excess, 1)} pp — likely non-technical (metering error, theft, unmetered connections)"})
            else:
                recs.append({"title": f"Reduce technical losses on {fid}", "severity": "medium", "detail": f"measured loss {measured}% is consistent with the technical estimate ({num(tech_pct, 2) if tech_pct is not None else 'n/a'}%): consider reconductoring the heaviest section, power-factor correction and load balancing"})
            for d in hotspots[:3]:
                recs.append({"title": f"Meter reconciliation at {d['dt_id']}", "severity": "high" if d["severity"] == "critical" else "medium", "detail": f"DT input vs Σ meters gap {d['gap_pct']}% ({d['gap_kwh']} kWh) — inspect LT network, meters, illegal taps"})
        txt = (f"{fid}: input {pick['input_kwh']} kWh vs Σ DT input {pick['dt_input_kwh']} kWh → loss {measured}% ({pick['severity']}); load-flow technical line loss {num(tech_pct, 2) if tech_pct is not None else 'n/a'}%; {len(hotspots)} DT hotspot(s)")
        return self.result(txt, "calculated", pick.get("dt_coverage_pct", 0) / 100.0 * 0.9 if pick.get("dt_coverage_pct") is not None else 0.5,
                           "cumulative-register balance (measured) compared with an AC load-flow technical estimate (calculated)", {"source": "telemetry energy registers + load flow"},
                           feeder=fid, balance=pick, dt_stage=det.get("dt_stage"), hotspots=hotspots, technical_loss_pct=num(tech_pct, 2), excess_pp=num(excess, 2) if excess is not None else None,
                           abnormal=abnormal, recommendations=recs, overview=overview)


# ================================================================================================ 5. asset health
class AssetHealthAgent(Agent):
    key = "asset_health"

    def assess(self, asset_id: str) -> dict:
        h = self.call("health.assess", asset_id=asset_id)
        t = self.call("telemetry.series_summary", required=False, asset_id=asset_id, fields=["loading_pct", "temp_c"], hours=72.0, bucket="15m")
        o = h.output
        return self.result(f"{asset_id}: health {o['score']}/100 ({o['risk_class']})" + (f"; top driver — {o['drivers'][0]['explanation']}" if o.get("drivers") else ""), "calculated", h.confidence,
                           h.confidence_basis, h.evidence, health=o, history=t.output if t.ok else None)


# ================================================================================================ 6. voltage optimisation
class VoltageOptimizationAgent(Agent):
    key = "voltage_optimization"

    def analyse_violations(self, feeder_id: Optional[str] = None, substation_id: Optional[str] = None) -> dict:
        vv = self.call("telemetry.voltage_violations").output
        items = [v for v in vv["items"] if (not feeder_id or v.get("feeder_id") == feeder_id) and (not substation_id or v.get("substation_id") == substation_id)]
        if not items:
            return self.result("no voltage violation in scope", "measured", 0.95, "live RMS measurements", None, violations=0, items=[])
        worst = items[0]
        fid, sub = feeder_id or worst.get("feeder_id"), substation_id or worst.get("substation_id")
        affected = sorted({v.get("feeder_id") for v in items if v.get("feeder_id")})
        prof = self.call("rms.feeder_profile", required=False, feeder_id=fid) if fid else None
        lf = self.call("loadflow.run", required=False, scope="feeder", scope_id=fid) if fid else None
        opts = self.call("loadflow.voltage_options", required=False, scope="substation" if sub else "network", scope_id=sub)
        caps = ((opts.output or {}).get("capacitor_placement") or {}).get("recommendations") or [] if opts.ok else []
        best_cap = max(caps, key=lambda c: (c.get("min_vm_after_pu") or 0) - (c.get("min_vm_before_pu") or 0)) if caps else None
        direction = worst["direction"]
        txt = (f"{len(items)} voltage violation(s) ({vv['undervoltage']} under / {vv['overvoltage']} over) across {len(affected)} feeder(s); worst {worst['asset_id']} at {worst['v_pu']} pu on {fid}"
               + (f"; best capacitor option raises min voltage {best_cap['min_vm_before_pu']:.4f}→{best_cap['min_vm_after_pu']:.4f} pu" if best_cap else ""))
        return self.result(txt, "calculated", opts.confidence if opts.ok else 0.6, opts.confidence_basis if opts.ok else "options unavailable",
                           {"source": "telemetry_latest + AC load flow"}, violations=len(items), items=items[:15], worst=worst, feeder_id=fid, substation_id=sub, affected_feeders=affected,
                           direction=direction, profile=prof.output if prof and prof.ok else None, load_flow=lf.output if lf and lf.ok else None,
                           options=opts.output if opts.ok else None, best_capacitor=best_cap, options_error=None if opts.ok else opts.error)


# ================================================================================================ 7. outage management
class OutageManagementAgent(Agent):
    key = "outage_management"

    def analyse_outage(self, feeder_id: str, fault_switch: Optional[str] = None, breaker: Optional[str] = None) -> dict:
        ov = self.call("outages.active").output
        rec = next((o for o in ov["items"] if o.get("feeder_id") == feeder_id or o.get("root_asset_id") == feeder_id), None)
        aff = self.call("outages.affected", asset_id=feeder_id).output
        cons = self.call("assets.consumers", asset_id=feeder_id, top=5).output
        ties = self.call("topology.ties", required=False, feeder_id=feeder_id)
        sim_known = [p["tie_switch_id"] for p in ((ties.output or {}).get("simulator_paths") or []) if p.get("tie_switch_id")] if ties.ok else []
        snap_ts = None
        if rec and rec.get("started_at"):  # loads of de-energised DTs read zero: evaluate on the snapshot just before the outage began
            from datetime import datetime, timedelta

            snap_ts = (datetime.fromisoformat(str(rec["started_at"]).replace("Z", "+00:00")) - timedelta(minutes=10)).isoformat()
        rest = self.call("loadflow.restoration", required=False, feeder_id=feeder_id, faulted_switch=fault_switch, assume_closed=[breaker] if breaker else [],
                         allowed_ties=sim_known or None, ts=snap_ts)
        r_out = (rest.output or {}) if rest.ok else {}
        plan_o = r_out.get("recommended_plan")
        iso = [x for x in (r_out.get("isolation_steps") or []) if x.get("switch")]
        stranded = set(r_out.get("affected_asset_ids") or [])
        steps: list[dict[str, Any]] = []
        if plan_o:
            for s in plan_o.get("steps", []):
                steps.append({"action": s["action"], "asset_id": s["switch"], "reason": s.get("reason")})
        elif iso:
            # no tie can back-feed the stranded section: the valid partial plan is "isolate the fault, re-close the breaker"
            steps = [{"action": x.get("action", "open"), "asset_id": x["switch"], "reason": x.get("reason") or "isolate the faulted section"} for x in iso]
        # NEVER re-close a tripped breaker onto an un-isolated fault: the breaker step is only added after an isolating `open` step
        if breaker and any(s["action"] == "open" for s in steps):
            b = self.call("assets.get", required=False, asset_id=breaker)
            if b.ok and b.output.get("switch_state") == "open" and not any(s["asset_id"] == breaker and s["action"] == "close" for s in steps):
                idx = max([i for i, s in enumerate(steps) if s["action"] == "open"], default=-1) + 1
                steps.insert(idx, {"action": "close", "asset_id": breaker, "reason": "re-close the tripped head breaker after the faulted section is isolated"})
        dts = [d["asset_id"] for d in aff.get("dts", [])]
        cons_of = {d["asset_id"]: d.get("consumers", 0) for d in aff.get("dts", [])}
        unrestored = ({b.split(".")[0] for b in (plan_o or {}).get("unrestored_buses", [])} if plan_o else set(stranded))
        restored_dts = [d for d in dts if d not in unrestored] if steps else []
        total_c = sum(cons_of.values()) or 1
        restored_c = sum(cons_of.get(d, 0) for d in restored_dts)
        restored_pct = round(100.0 * restored_c / total_c, 1) if steps else None
        fm = (plan_o or {}).get("final_metrics") or {}
        sim_paths = (ties.output or {}).get("simulator_paths") if ties.ok else []
        # Pre-flight against the control system's own (read-only) view: the registry may lag the SCADA topology.
        warnings: list[str] = []
        verified = True
        sim_ties = {p["tie_switch_id"]: p for p in (sim_paths or []) if p.get("tie_switch_id")}
        reg_ties = {t["switch_id"] for t in ((ties.output or {}).get("registry_ties") or [])} if ties.ok else set()
        if sim_ties:
            for s in [s for s in steps if s["action"] == "close" and (s["asset_id"] in reg_ties or s["asset_id"].startswith("SW-TIE"))]:
                if s["asset_id"] in sim_ties:
                    continue
                feas = [p for p in sim_paths if p.get("feasible") and not p.get("would_overload")]
                alt = max(feas, key=lambda p: p.get("restorable_load_kva") or 0, default=None)
                if alt is None:
                    warnings.append(f"tie {s['asset_id']} is not known to the control system and it reports no feasible alternate path — no executable plan")
                    steps = []
                    break
                warnings.append(f"registry tie {s['asset_id']} is unknown to the control system (registry topology is out of date — re-sync recommended); substituted its tie {alt['tie_switch_id']} "
                                f"(back-feeds via {alt.get('neighbour_feeder_id')}, spare {alt.get('spare_capacity_kva')} kVA) — capacity from the simulator's estimate, NOT load-flow verified")
                s["asset_id"], s["reason"] = alt["tie_switch_id"], f"restore supply via {alt.get('neighbour_feeder_id')} (control-system alternate path)"
                verified = False
        elif ties.ok and steps:
            warnings.append("the control system's alternate-path data was unavailable — the plan could not be cross-checked against SCADA topology")
        txt = (f"{feeder_id}: {aff['dt_count']} DT(s) / {aff['customers']} consumer(s) without supply"
               + (f", out for {rec['duration_min']:.0f} min" if rec and rec.get("duration_min") is not None else "")
               + (f"; plan of {len(steps)} switching step(s) restores {len(restored_dts)} of {len(dts)} DT(s) ({restored_pct:.0f}% of consumers)" + (f", predicted min voltage {round(fm['min_vm_pu'], 3)} pu, max loading {round(fm['max_loading_pct'], 1)}%" if fm and fm.get('min_vm_pu') is not None and fm.get('max_loading_pct') is not None else "")
                  + (f"; {len(unrestored)} DT(s) beyond the faulted section ({', '.join(sorted(unrestored))}) cannot be back-fed and need repair" if unrestored and steps else "") if steps else "; NO restoration plan found"))
        if warnings:
            txt += ". WARNING: " + " | ".join(warnings)
        conf = (0.9 if plan_o and plan_o.get("feasible") else 0.4) if verified else 0.5
        basis = ("switching sequence verified by full AC load flow on the measured snapshot; the simulator re-validates before execution" if verified
                 else "tie substituted from the control system's alternate-path data (not load-flow verified because the registry topology is out of date)")
        if not steps:
            conf = 0.3
        return self.result(txt, "calculated", conf, basis, {"source": "outages, connectivity, AC load flow, simulator alternate paths"}, feeder_id=feeder_id, outage=rec, affected=aff,
                           consumers=cons, ties=ties.output if ties.ok else None, simulator_paths=sim_paths, restoration=rest.output if rest.ok else None,
                           restoration_error=None if rest.ok else rest.error, plan_steps=steps, restored_pct=restored_pct, final_metrics=fm, affected_dts=dts, restored_dts=restored_dts, stranded_dts=sorted(unrestored), restored_consumers=restored_c, fault_switch=fault_switch,
                           breaker=breaker, warnings=warnings, load_flow_verified=verified)


# ================================================================================================ 8. energy analytics
class EnergyAnalyticsAgent(Agent):
    key = "energy_analytics"

    def energy_picture(self, hours: float = 24.0) -> dict:
        e = self.call("energy.summary", hours=hours).output
        return self.result(f"grid import {e['grid_import_mwh']} MWh, solar {e['solar_mwh']} MWh over {hours:g} h; peak {e['peak_demand_mw']} MW"
                           + (f"; {e['change_vs_previous_pct']:+.1f}% vs previous window" if e.get("change_vs_previous_pct") is not None else ""), "measured", 0.9,
                           "cumulative energy registers", {"source": "telemetry"}, energy=e)


# ================================================================================================ 9. network planning
class NetworkPlanningAgent(Agent):
    key = "network_planning"

    def plan_capacity(self, asset_id: str, target_loading_pct: float = 100.0) -> dict:
        cap = self.call("capacity.plan", required=False, asset_id=asset_id)
        rel = self.call("loadflow.overload_relief", required=False, trafo_id=asset_id, target_loading_pct=target_loading_pct)
        opts = (rel.output or {}).get("options") or [] if rel.ok else []
        feasible = [o for o in opts if o.get("feasible")]
        transfer = next((o for o in feasible if o["type"] == "load_transfer"), None)
        upgrade = next((o for o in feasible if o["type"] == "capacity_upgrade"), None)
        shed = next((o for o in opts if o["type"] == "load_shedding"), None)
        txt = (f"{asset_id}: {len(opts)} corrective option(s) evaluated by load flow — " + ", ".join(f"{o['type']}{'' if o.get('feasible') else ' (infeasible)'}" for o in opts[:5]) if opts else f"{asset_id}: no option list ({rel.error if not rel.ok else 'empty'})")
        return self.result(txt, "calculated", rel.confidence if rel.ok else 0.3, rel.confidence_basis if rel.ok else "load-flow study unavailable", {"source": "AC load flow what-if"},
                           capacity=cap.output if cap.ok else None, relief=rel.output if rel.ok else None, options=opts, transfer=transfer, upgrade=upgrade, shedding=shed, capacity_error=None if cap.ok else cap.error,
                           relief_error=None if rel.ok else rel.error)


# ================================================================================================ 10. report generation
class ReportGenerationAgent(Agent):
    key = "report_generation"

    def build(self, kind: str, title: str, subtitle: Optional[str], content: dict) -> dict:
        r = self.call("report.build", kind=kind, title=title, subtitle=subtitle, content=content).output
        return self.result(f"report '{title}' compiled ({', '.join(a['name'] for a in r['artifacts'])})", "ai_inferred", None, None, {"artifacts": [a["name"] for a in r["artifacts"]]},
                           artifacts=r["artifacts"], markdown=r["markdown"])


AGENT_CLASSES: dict[str, type[Agent]] = {c.key: c for c in (GridMonitoringAgent, LoadForecastingAgent, FaultDetectionAgent, PowerLossAgent, AssetHealthAgent, VoltageOptimizationAgent,
                                                            OutageManagementAgent, EnergyAnalyticsAgent, NetworkPlanningAgent, ReportGenerationAgent)}


def make_agent(key: str, ctx: Any) -> Agent:
    cls = AGENT_CLASSES.get(key)
    if cls is None:
        raise KeyError(f"unknown agent '{key}'")
    return cls(ctx)
