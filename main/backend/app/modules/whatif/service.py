"""What-if / Analysis-mode service (GRID-LF). Sandbox only: edits are applied to a COPY of the network model and results are stored as
``lf_studies``; the asset registry is never modified. Functions are importable by the AI agents.

    run_study(db, ...)            baseline + scenario load flows + comparison/impact/cost   (stores a WhatIfStudy)
    preview(db, ...)              same without storing
    catalog(db, scope, scope_id)  operations and pickable elements
    growth_analysis(...)          multi-year load growth + equivalent load
    merge_mods(...)               merge two studies' edit lists (distributed work) with conflict detection
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.engines import whatif as wi
from app.modules.loadflow import service as lf
from app.modules.loadflow.model_builder import BuildOptions, build_model, limits_from_settings
from app.modules.loadflow.models import LfStudy

from .models import WhatIfStudy

DATA_CLASS = "calculated"
MODE = "analysis"  # the RFP's "Analysis mode": nothing here can change actual network data


class WhatIfRequestError(ValueError):
    pass


# ------------------------------------------------------------------------------------------------ operations catalog
OPS: list[dict[str, Any]] = [
    {"op": "scale_load", "label": "Scale load (increase / decrease)", "group": "Load",
     "params": [{"key": "target", "label": "Target", "type": "target", "default": "all", "help": "all | load id | {feeder_id|substation_id|category}"},
                {"key": "factor", "label": "Factor (1.2 = +20 %)", "type": "number", "default": 1.2, "min": 0, "max": 5}]},
    {"op": "set_load", "label": "Set a load", "group": "Load", "params": [{"key": "load", "label": "Load", "type": "element:load"},
                                                                        {"key": "p_mw", "label": "P [MW]", "type": "number"}, {"key": "q_mvar", "label": "Q [MVAr]", "type": "number"}]},
    {"op": "add_load", "label": "Add new load", "group": "Load", "params": [{"key": "bus", "label": "At bus", "type": "element:bus"}, {"key": "p_mw", "label": "P [MW]", "type": "number", "default": 0.2},
                                                                          {"key": "q_mvar", "label": "Q [MVAr]", "type": "number", "default": 0.08}]},
    {"op": "add_dt", "label": "Add new distribution transformer (+line section)", "group": "Network",
     "params": [{"key": "at_bus", "label": "Tap from bus", "type": "element:bus"}, {"key": "kva", "label": "Rating [kVA]", "type": "number", "default": 315},
                {"key": "load_kw", "label": "Load [kW]", "type": "number", "default": 150}, {"key": "line_length_km", "label": "Line length [km]", "type": "number", "default": 0.8},
                {"key": "conductor", "label": "Conductor", "type": "select", "options": ["squirrel", "weasel", "rabbit", "dog", "wolf", "panther"], "default": "rabbit"}]},
    {"op": "add_line", "label": "Add new line section", "group": "Network", "params": [{"key": "from_bus", "label": "From bus", "type": "element:bus"}, {"key": "to_bus", "label": "To bus", "type": "element:bus"},
                                                                                     {"key": "length_km", "label": "Length [km]", "type": "number", "default": 1.0},
                                                                                     {"key": "conductor", "label": "Conductor", "type": "select", "options": ["squirrel", "weasel", "rabbit", "dog", "wolf", "panther"], "default": "dog"}]},
    {"op": "change_conductor", "label": "Change conductor size", "group": "Network", "params": [{"key": "feeder_id", "label": "Feeder", "type": "element:feeder"},
                                                                                              {"key": "conductor", "label": "Conductor", "type": "select", "options": ["squirrel", "weasel", "rabbit", "dog", "wolf", "panther"], "default": "dog"}]},
    {"op": "set_switch", "label": "Reconfigure topology (open / close switch)", "group": "Topology", "params": [{"key": "switch", "label": "Switch / tie", "type": "element:switch"},
                                                                                                                {"key": "closed", "label": "Closed", "type": "boolean", "default": True}]},
    {"op": "set_in_service", "label": "Take element in / out of service", "group": "Topology", "params": [{"key": "kind", "label": "Kind", "type": "select", "options": ["line", "trafo", "load", "der", "shunt"]},
                                                                                                           {"key": "id", "label": "Element id", "type": "text"}, {"key": "in_service", "label": "In service", "type": "boolean", "default": False}]},
    {"op": "add_capacitor", "label": "Add shunt capacitor bank", "group": "Reactive power / voltage", "params": [{"key": "bus", "label": "At bus", "type": "element:bus"}, {"key": "q_mvar", "label": "Size [MVAr]", "type": "number", "default": 0.3}]},
    {"op": "set_tap", "label": "Change transformer tap (voltage regulator)", "group": "Reactive power / voltage", "params": [{"key": "trafo", "label": "Power transformer", "type": "element:trafo"},
                                                                                                                         {"key": "tap_pos", "label": "Tap position", "type": "number", "default": 0, "min": -8, "max": 8}]},
    {"op": "set_transformer_rating", "label": "Upgrade transformer rating", "group": "Network", "params": [{"key": "trafo", "label": "Transformer", "type": "element:trafo"}, {"key": "sn_mva", "label": "Rating [MVA]", "type": "number", "default": 10}]},
    {"op": "add_der", "label": "Add DER (solar / wind / BESS)", "group": "DER", "params": [{"key": "bus", "label": "At bus", "type": "element:bus"}, {"key": "p_mw", "label": "Output [MW]", "type": "number", "default": 0.3},
                                                                                         {"key": "kind", "label": "Kind", "type": "select", "options": ["solar", "wind", "bess", "other"], "default": "solar"}]},
    {"op": "scale_der", "label": "Scale DER output", "group": "DER", "params": [{"key": "target", "label": "Target", "type": "target", "default": "all"}, {"key": "factor", "label": "Factor", "type": "number", "default": 1.5}]},
    {"op": "remove", "label": "Remove element", "group": "Network", "params": [{"key": "kind", "label": "Kind", "type": "select", "options": ["load", "der", "shunt", "line", "trafo", "switch"]}, {"key": "id", "label": "Element id", "type": "text"}]},
]


def catalog(db: Session, scope: str = "network", scope_id: Optional[str] = None) -> dict[str, Any]:
    b = build_model(db, BuildOptions(scope=scope, scope_id=scope_id))
    m = b.model
    el = b.elements

    def pick(kind: str, ids: list[str], extra=None) -> list[dict[str, Any]]:
        return [{"id": i, "name": (el.get(f"{kind}:{i}") or {}).get("name", i), "asset_id": (el.get(f"{kind}:{i}") or {}).get("asset_id"), **(extra(i) if extra else {})} for i in ids]

    sw = [s for s in m.switches if s.element_type in ("line", "trafo") and s.asset_id]
    return {"mode": MODE, "data_class": DATA_CLASS, "scope": b.scope, "ops": OPS, "snapshot": b.snapshot,
            "elements": {
                "bus": pick("bus", [x.id for x in m.buses if not x.id.endswith(".LV")], lambda i: {"vn_kv": m.bus(i).vn_kv}),
                "load": pick("load", [x.id for x in m.loads], lambda i: {"p_mw": m.get("load", i).p_mw}),
                "trafo": pick("trafo", [x.id for x in m.trafos if x.kind == "power"] + [x.id for x in m.trafos if x.kind != "power"][:200],
                              lambda i: {"sn_mva": m.get("trafo", i).sn_mva, "kind": m.get("trafo", i).kind, "tap_pos": m.get("trafo", i).tap_pos}),
                "switch": [{"id": s.id, "name": s.id, "asset_id": s.asset_id, "closed": s.closed, "normally_open": s.normally_open, "line": s.element_id} for s in sw],
                "feeder": [{"id": f, "name": f} for f in sorted({l.feeder_id for l in m.lines if l.feeder_id})],
                "der": pick("der", [x.id for x in m.ders]),
            }}


# ------------------------------------------------------------------------------------------------ graph of the changed region
def _scenario_graph(scen: lf.LfRun, base: lf.LfRun, hops: int = 2, cap: int = 140) -> dict[str, Any]:
    """Compact node/edge graph around every changed element (proposed elements dashed) — map-free view of the sandbox."""
    m = scen.model
    changed: set[str] = set()
    prop = scen.proposed or {}
    for d in scen.diff:
        kind, eid = d["kind"], d["id"]
        try:
            e = m.get(kind, eid)
        except KeyError:
            continue
        for attr in ("bus", "from_bus", "to_bus", "hv_bus", "lv_bus"):
            if hasattr(e, attr):
                changed.add(getattr(e, attr))
    if not changed:
        return {"nodes": [], "edges": []}
    import networkx as nx

    g = nx.Graph()
    for ln in m.lines:
        g.add_edge(ln.from_bus, ln.to_bus, id=ln.id, kind="line", proposed=ln.proposed, closed=ln.in_service and all(s.closed for s in m.switches if s.element_id == ln.id and s.element_type == "line"))
    for t in m.trafos:
        g.add_edge(t.hv_bus, t.lv_bus, id=t.id, kind="trafo", proposed=t.proposed, closed=t.in_service)
    keep: set[str] = set()
    for c in changed:
        if c in g:
            keep |= set(nx.single_source_shortest_path_length(g, c, cutoff=hops))
    keep = set(list(keep)[:cap])
    lvl_s = {b["bus"]: b for b in (scen.result.get("bus_results") or [])}
    lvl_b = {b["bus"]: b for b in (base.result.get("bus_results") or [])}
    bus_by = {b.id: b for b in m.buses}
    nodes = [{"id": i, "name": (bus_by[i].name or i), "vn_kv": bus_by[i].vn_kv, "proposed": bus_by[i].proposed, "changed": i in changed,
              "vm_pu": (lvl_s.get(i) or {}).get("vm_pu"), "vm_pu_base": (lvl_b.get(i) or {}).get("vm_pu"), "level": (lvl_s.get(i) or {}).get("level")} for i in keep if i in bus_by]
    edges = [{"id": d["id"], "from": u, "to": v, "kind": d["kind"], "proposed": d["proposed"], "closed": d["closed"]} for u, v, d in g.edges(data=True) if u in keep and v in keep]
    return {"nodes": nodes, "edges": edges, "proposed": prop}


# ------------------------------------------------------------------------------------------------ run
def _compare_payload(base: lf.LfRun, scen: lf.LfRun, **cmp_kw: Any) -> dict[str, Any]:
    cmp_ = wi.compare_results(base.result, scen.result, scen.diff, **cmp_kw)
    return cmp_


def preview(db: Session, *, scope: str, scope_id: Optional[str], ts: Any, mods: list[dict[str, Any]], options: Optional[dict] = None,
            limits: Optional[dict] = None, cmp_kw: Optional[dict] = None, persist: bool = False, name: str = "what-if",
            created_by: Optional[str] = None) -> dict[str, Any]:
    if not mods:
        raise WhatIfRequestError("add at least one modification")
    bo = BuildOptions(scope=scope, scope_id=scope_id, ts=lf.parse_ts(ts))
    try:
        built = build_model(db, bo)
    except ValueError as e:
        raise WhatIfRequestError(str(e)) from e
    base = lf.run_load_flow(db, scope=scope, scope_id=scope_id, ts=ts, options=options, limits=limits, built=built)
    scen = lf.run_load_flow(db, scope=scope, scope_id=scope_id, ts=ts, options=options, limits=limits, built=built, mods=mods)
    cmp_ = _compare_payload(base, scen, **(cmp_kw or {}))
    out = {"mode": MODE, "data_class": DATA_CLASS, "scope": built.scope, "snapshot": built.snapshot, "mods": mods, "diff": scen.diff,
           "proposed": scen.proposed, "warnings": scen.warnings, "base": {"converged": base.converged, "summary": base.result.get("summary"), "power_balance": base.result.get("power_balance")},
           "scenario": {"converged": scen.converged, "summary": scen.result.get("summary"), "power_balance": scen.result.get("power_balance")},
           "comparison": cmp_.get("comparison"), "impact": cmp_.get("impact"), "cost": cmp_.get("cost"),
           "graph": _scenario_graph(scen, base), "fallbacks": built.fallbacks, "assumptions": built.assumptions,
           "note": "Analysis mode: edits were applied to a copy of the network model; no actual network data was changed."}
    if persist:
        sb = lf.save_run(db, base, name=f"{name} — baseline", kind="whatif_base", created_by=created_by, saved=True)
        ss = lf.save_run(db, scen, name=f"{name} — scenario", kind="whatif", created_by=created_by, saved=True, parent_study_id=sb.study_id)
        out["base_study_id"], out["scenario_study_id"] = sb.study_id, ss.study_id
    return out


def run_study(db: Session, *, name: str, scope: str, scope_id: Optional[str], ts: Any, mods: list[dict[str, Any]], description: Optional[str] = None,
              options: Optional[dict] = None, limits: Optional[dict] = None, cmp_kw: Optional[dict] = None, created_by: Optional[str] = None,
              existing: Optional[WhatIfStudy] = None) -> tuple[WhatIfStudy, dict[str, Any]]:
    out = preview(db, scope=scope, scope_id=scope_id, ts=ts, mods=mods, options=options, limits=limits, cmp_kw=cmp_kw, persist=True, name=name, created_by=created_by)
    imp = {"impact": out["impact"], "cost": out["cost"], "comparison_headline": ((out["comparison"] or {}).get("summary") if isinstance(out["comparison"], dict) else None)}
    summ = {"base": out["base"]["summary"], "scenario": out["scenario"]["summary"], "n_mods": len(mods), "converged": out["scenario"]["converged"]}
    if existing is None:
        st = WhatIfStudy(study_id=uuid.uuid4().hex[:12], name=name[:160], description=description, scope=scope, scope_id=scope_id, snapshot_ts=lf.parse_ts(ts),
                         mods=mods, base_study_id=out["base_study_id"], scenario_study_id=out["scenario_study_id"], impact=json.loads(json.dumps(imp, default=str)),
                         summary=json.loads(json.dumps(summ, default=str)), status="ok" if out["scenario"]["converged"] else "failed", created_by=created_by)
        db.add(st)
    else:
        st = existing
        st.name, st.description, st.scope, st.scope_id, st.snapshot_ts, st.mods = name[:160], description, scope, scope_id, lf.parse_ts(ts), mods
        st.base_study_id, st.scenario_study_id = out["base_study_id"], out["scenario_study_id"]
        st.impact, st.summary = json.loads(json.dumps(imp, default=str)), json.loads(json.dumps(summ, default=str))
        st.status = "ok" if out["scenario"]["converged"] else "failed"
    db.commit()
    out["study"] = study_out(st)
    return st, out


def study_out(st: WhatIfStudy) -> dict[str, Any]:
    return {"study_id": st.study_id, "name": st.name, "description": st.description, "scope": st.scope, "scope_id": st.scope_id,
            "snapshot_ts": st.snapshot_ts, "mods": st.mods, "n_mods": len(st.mods or []), "base_study_id": st.base_study_id,
            "scenario_study_id": st.scenario_study_id, "impact": st.impact, "summary": st.summary, "status": st.status, "created_by": st.created_by,
            "created_at": st.created_at, "updated_at": st.updated_at, "mode": MODE, "data_class": DATA_CLASS}


# ------------------------------------------------------------------------------------------------ merge two studies
_ID_KEYS = ("target", "load", "trafo", "switch", "line", "bus", "at_bus", "shunt", "feeder_id", "id", "from_bus", "to_bus")


def _sig(mod: dict[str, Any]) -> str:
    ident = {k: mod[k] for k in _ID_KEYS if k in mod}
    return f"{mod.get('op')}|{json.dumps(ident, sort_keys=True, default=str)}"


def merge_mods(lists: list[list[dict[str, Any]]], policy: str = "last") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge edit lists of several studies (facility to merge two studies, distributed work). Identical edits collapse; edits of the same
    operation+target with DIFFERENT parameters are reported as conflicts and resolved by ``policy`` (first | last)."""
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for si, mods in enumerate(lists):
        for mod in mods:
            sg = _sig(mod)
            if sg in merged:
                if json.dumps(merged[sg], sort_keys=True, default=str) != json.dumps(mod, sort_keys=True, default=str):
                    conflicts.append({"signature": sg, "kept": mod if policy == "last" else merged[sg], "dropped": merged[sg] if policy == "last" else mod, "study_index": si})
                    if policy == "last":
                        merged[sg] = mod
                continue
            merged[sg] = mod
            order.append(sg)
    return [merged[s] for s in order], conflicts


# ------------------------------------------------------------------------------------------------ growth analysis
def growth_analysis(db: Session, *, scope: str, scope_id: Optional[str], ts: Any = None, growth_rate: float = 0.05, years: int = 5,
                    discount_rate: float = 0.08, options: Optional[dict] = None, limits: Optional[dict] = None) -> dict[str, Any]:
    """Multi-year load growth: scale every load by (1+g)^y and run a real load flow per year; plus the RFP's *equivalent load* factor."""
    if years < 1 or years > 20:
        raise WhatIfRequestError("years must be 1..20")
    built = build_model(db, BuildOptions(scope=scope, scope_id=scope_id, ts=lf.parse_ts(ts)))
    traj = wi.load_growth_trajectory(growth_rate, years)
    rows: list[dict[str, Any]] = []
    for y in range(0, years + 1):
        f = (1 + growth_rate) ** y
        r = lf.run_load_flow(db, scope=scope, scope_id=scope_id, ts=ts, options=options, limits=limits, built=built, mods=[{"op": "scale_load", "target": "all", "factor": f}] if y else None)
        s = r.result.get("summary") or {}
        first_viol = next(iter(r.result.get("violations") or []), None)
        rows.append({"year": y, "factor": f, "converged": r.converged, "load_mw": s.get("total_load_mw"), "losses_mw": s.get("losses_mw"), "min_vm_pu": s.get("min_vm_pu"),
                     "max_line_loading_pct": s.get("max_line_loading_pct"), "max_trafo_loading_pct": s.get("max_trafo_loading_pct"),
                     "n_violations": s.get("n_violations"), "n_critical": s.get("n_critical"), "worst": first_viol})
    el = wi.equivalent_load_factor(growth_rate, discount_rate, years)
    return {"mode": MODE, "data_class": DATA_CLASS, "scope": built.scope, "snapshot": built.snapshot, "growth_rate": growth_rate, "discount_rate": discount_rate,
            "years": years, "trajectory": traj, "equivalent_load_factor": el, "rows": rows,
            "note": "Planning aid: uniform growth on all loads; each year is a real AC load flow on the snapshot network."}


# ------------------------------------------------------------------------------------------------ optimisers (dispatch)
def optimise(db: Session, kind: str, *, scope: str, scope_id: Optional[str], ts: Any, params: dict[str, Any]) -> dict[str, Any]:
    lim = limits_from_settings()
    if kind == "capacitor":
        b = build_model(db, BuildOptions(scope=scope, scope_id=scope_id, ts=lf.parse_ts(ts)))
        out = wi.suggest_capacitor_placement(b.model, limits=lim, max_banks=int(params.get("max_banks", 3)),
                                             sizes_mvar=tuple(params.get("sizes_mvar", (0.1, 0.2, 0.3, 0.6))))
        return {"kind": kind, "data_class": DATA_CLASS, "snapshot": b.snapshot, "requires_human_approval": True, "result": json.loads(json.dumps(out, default=str))}
    if kind == "tap":
        b = build_model(db, BuildOptions(scope=scope, scope_id=scope_id, ts=lf.parse_ts(ts)))
        out = wi.suggest_tap_setting(b.model, limits=lim, trafo_ids=params.get("trafo_ids"))
        return {"kind": kind, "data_class": DATA_CLASS, "snapshot": b.snapshot, "requires_human_approval": True, "result": json.loads(json.dumps(out, default=str))}
    if kind == "hosting":
        b = build_model(db, BuildOptions(scope=scope, scope_id=scope_id, ts=lf.parse_ts(ts)))
        bus = params.get("bus")
        if not bus:
            raise WhatIfRequestError("params.bus is required for hosting capacity")
        out = wi.der_hosting_capacity(b.model, bus, limits=lim, max_mw=float(params.get("max_mw", 5.0)), kind=params.get("der_kind", "solar"))
        return {"kind": kind, "data_class": DATA_CLASS, "snapshot": b.snapshot, "result": json.loads(json.dumps(out, default=str))}
    if kind in ("restoration", "flisr"):
        if not params.get("feeder_id"):
            raise WhatIfRequestError("params.feeder_id is required")
        return {"kind": kind, **lf.restoration_options(db, params["feeder_id"], ts=ts, section=params.get("faulted") if kind == "restoration" else None)}
    if kind == "relief":
        if not params.get("trafo_id"):
            raise WhatIfRequestError("params.trafo_id is required")
        return {"kind": kind, **lf.overload_relief_options(db, params["trafo_id"], ts=ts, target_loading_pct=float(params.get("target_loading_pct", 100.0)))}
    raise WhatIfRequestError("kind must be capacitor | tap | hosting | restoration | flisr | relief")


def counts_of_registry(db: Session) -> dict[str, Any]:
    """Fingerprint of the actual-network registry (used by tests to prove analysis mode never writes to it)."""
    from sqlalchemy import text

    r = db.execute(text("SELECT (SELECT count(*) FROM assets), (SELECT count(*) FROM asset_connections), "
                        "(SELECT coalesce(max(updated_at)::text,'') FROM assets), (SELECT coalesce(max(updated_at)::text,'') FROM asset_connections), "
                        "(SELECT count(*) FROM asset_history)")).one()
    return {"assets": r[0], "connections": r[1], "assets_max_updated": r[2], "connections_max_updated": r[3], "asset_history": r[4]}
