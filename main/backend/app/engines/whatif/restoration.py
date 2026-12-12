"""
Restoration (FLISR-style) and overload-relief option generators.

Every candidate action is evaluated with a REAL AC load flow on the post-action network (no heuristics for the
electrical consequences): restored buses / load, minimum voltage, worst element loading, losses, violations.
These engines only PROPOSE switching actions - executing them is a human-approved operation outside this package.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import networkx as nx

from ..limits import DEFAULT_LIMITS, Limits
from ..loadflow import PFOptions
from ..network_model import NetworkModel
from .modifications import standard_sizes_above
from .session import WhatIfSession

Faulted = Union[str, Mapping[str, Any]]


def _parse_faulted(f: Faulted) -> Tuple[str, str]:
    if isinstance(f, str):
        return "line", f
    return str(f["kind"]), str(f["id"])


def _worst_element(res: Dict[str, Any]) -> Dict[str, Any]:
    best: Dict[str, Any] = {"element": None, "kind": None, "loading_percent": None}
    for kind, rows, key in (("line", res["line_results"], "line"), ("trafo", res["trafo_results"], "trafo")):
        for r in rows:
            if r["status"] == "energized" and r["loading_percent"] is not None:
                if best["loading_percent"] is None or r["loading_percent"] > best["loading_percent"]:
                    best = {"element": r[key], "kind": kind, "loading_percent": r["loading_percent"]}
    return best


def _metrics(res: Dict[str, Any]) -> Dict[str, Any]:
    if not res["converged"]:
        return {"converged": False, "error": (res["errors"][0]["message"] if res["errors"] else "not converged")}
    s = res["summary"]
    crit = [v for v in res["violations"] if v["level"] == "critical" and v["type"] != "unserved_load"]
    warn = [v for v in res["violations"] if v["level"] in ("warning", "high") and v["type"] != "unserved_load"]
    w = _worst_element(res)
    return {
        "converged": True, "min_vm_pu": s["min_vm_pu"], "max_vm_pu": s["max_vm_pu"], "losses_mw": s["losses_mw"],
        "max_loading_pct": w["loading_percent"], "max_loading_element": w["element"], "max_loading_kind": w["kind"],
        "n_critical": len(crit), "n_warning": len(warn),
        "critical_set": sorted(f"{v['element']}|{v['type']}" for v in crit),
        "critical_violations": [{"element": v["element"], "type": v["type"], "value": v["value"]} for v in crit[:10]],
        "unserved_load_mw": s["unserved_load_mw"],
    }


# --------------------------------------------------------------------------- restoration
def restoration_options(
    model: NetworkModel,
    faulted: Faulted,
    *,
    limits: Optional[Limits] = None,
    options: Optional[PFOptions] = None,
    max_rounds: int = 3,
) -> Dict[str, Any]:
    """
    Rank the switching actions that restore supply after ``faulted`` is isolated.

    ``faulted``: a line id, or ``{"kind": "line"|"bus"|"trafo"|"switch", "id": ...}``
        line   -> the line is taken out of service (faulted section isolated)
        bus    -> bus out of service
        trafo  -> transformer out of service (e.g. power-transformer failure)
        switch -> switch opened (breaker trip); the downstream is de-energised but NOT considered faulted

    Candidates are all currently open switches whose closure energises at least one affected bus.  Each is simulated
    with a full AC load flow.  If no single closure restores everything, further closures are added greedily
    (up to ``max_rounds``) to build a multi-step ``recommended_plan``.
    """
    lim = limits or DEFAULT_LIMITS
    kind, fid = _parse_faulted(faulted)
    pre_supplied = model.supplied_buses()
    sim = WhatIfSession(model, options, lim)   # one net: pre-fault baseline first, then the fault is applied in place
    base_res = sim.run()
    baseline = sim
    isolation_steps: List[Dict[str, Any]] = []
    if kind in ("line", "bus", "trafo"):
        sim.set_in_service(kind, fid, False)
        if kind == "line":  # open the switches that terminate the faulted line (isolation)
            for s in model.switches:
                if s.element_type == "line" and s.element_id == fid and s.closed:
                    isolation_steps.append({"action": "open", "switch": s.id, "reason": f"isolate faulted line {fid}"})
    elif kind == "switch":
        sim.set_switch(fid, False)
        isolation_steps.append({"action": "open", "switch": fid, "reason": "breaker tripped / opened"})
    else:
        raise ValueError(f"unsupported faulted kind '{kind}'")

    post_supplied = sim.supplied()
    faulted_bus = {fid} if kind == "bus" else set()
    affected = (pre_supplied - post_supplied) - faulted_bus
    affected_loads = [l for l in model.loads if l.in_service and l.bus in affected]
    affected_mw = sum(l.p_mw * l.scaling for l in affected_loads)
    base_out = {
        "data_class": "calculated", "faulted": {"kind": kind, "id": fid},
        "affected_buses": sorted(affected), "affected_loads": [l.id for l in affected_loads],
        "affected_asset_ids": sorted({l.asset_id for l in affected_loads if l.asset_id}),
        "affected_load_mw": affected_mw, "n_affected_buses": len(affected),
        "isolation_steps": isolation_steps, "pre_fault": _metrics(base_res),
    }
    if not affected:
        return {**base_out, "outage": False, "options": [], "recommended_plan": None,
                "message": "the fault does not de-energise any bus (network stays supplied)"}

    post_res = sim.run()
    base_out["post_fault"] = _metrics(post_res)
    pre_crit = set(base_out["pre_fault"].get("critical_set", []))

    def evaluate(current_supplied: set, already_restored: set) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        still = affected - already_restored
        for sw in list(sim.model.switches):
            if sw.closed or (kind == "switch" and sw.id == fid):
                continue
            sim.set_switch(sw.id, True)
            newly = (sim.supplied() - current_supplied) & still
            if newly:
                res = sim.run()
                m = _metrics(res)
                restored_loads = [l for l in affected_loads if l.bus in (newly | already_restored)]
                restored_mw = sum(l.p_mw * l.scaling for l in restored_loads)
                # feasible = converged and NO critical violation that was not already present before the outage
                new_crit = sorted(set(m.get("critical_set", ["?"])) - pre_crit) if m.get("converged") else ["not_converged"]
                feasible = bool(m.get("converged")) and not new_crit
                m["new_critical"] = new_crit
                shed = 0.0
                if m.get("converged") and m.get("max_loading_pct") and m["max_loading_pct"] > lim.loading_high_max:
                    shed = restored_mw * (1.0 - lim.loading_high_max / m["max_loading_pct"])
                out.append({
                    "switch": sw.id, "asset_id": sw.asset_id, "tie": sw.normally_open, "element": f"{sw.element_type}:{sw.element_id}",
                    "restored_buses": sorted(newly), "n_restored_buses": len(newly),
                    "restored_load_mw": restored_mw, "restored_pct": (100.0 * restored_mw / affected_mw) if affected_mw > 0 else 100.0,
                    "restores_all": len((still - newly)) == 0, "feasible": feasible, "metrics": m,
                    "estimated_load_shed_mw_to_clear_overload": shed,
                    "warnings": ([f"{m['max_loading_element']} would run at {m['max_loading_pct']:.0f} %"]
                                 if m.get("converged") and (m.get("max_loading_pct") or 0) >= lim.loading_warning_max else []),
                })
            sim.set_switch(sw.id, False)
        out.sort(key=lambda o: (not o["feasible"], -o["restored_load_mw"], len(o["metrics"].get("new_critical", [])),
                                o["metrics"].get("max_loading_pct") or 1e9, -(o["metrics"].get("min_vm_pu") or 0.0),
                                o["metrics"].get("losses_mw") or 1e9))
        for i, o in enumerate(out, start=1):
            o["rank"] = i
        return out

    options_list = evaluate(post_supplied, set())

    # greedy multi-step plan
    plan: List[Dict[str, Any]] = []
    restored: set = set()
    cur_supplied = post_supplied
    rounds = 0
    cand = options_list
    while cand and rounds < max_rounds:
        best = cand[0]
        if not best["feasible"] and rounds == 0 and not any(o["feasible"] for o in cand):
            pass  # still report the least-bad plan, flagged infeasible
        sim.set_switch(best["switch"], True)
        restored |= set(best["restored_buses"])
        cur_supplied = sim.supplied()
        plan.append({"action": "close", "switch": best["switch"], "reason": "restore supply via alternate path",
                     "restores_mw": best["restored_load_mw"]})
        rounds += 1
        if not (affected - restored):
            break
        cand = evaluate(cur_supplied, restored)
    final_res = sim.run()
    restored_loads = [l for l in affected_loads if l.bus in restored]
    restored_mw = sum(l.p_mw * l.scaling for l in restored_loads)
    recommended = None
    if plan:
        recommended = {
            "steps": [*isolation_steps, *plan], "restored_load_mw": restored_mw,
            "restored_pct": (100.0 * restored_mw / affected_mw) if affected_mw > 0 else 100.0,
            "unrestored_buses": sorted(affected - restored), "final_metrics": _metrics(final_res),
            "feasible": bool(final_res["converged"]) and not (set(_metrics(final_res).get("critical_set", ["?"])) - pre_crit),
            "requires_human_approval": True,
        }
    return {**base_out, "outage": True, "options": options_list, "recommended_plan": recommended,
            "evaluations": sim.evaluations,
            "message": None if options_list else "no normally-open switch can re-energise the affected buses"}


def flisr_options(model: NetworkModel, feeder_id: str, *, limits: Optional[Limits] = None,
                  options: Optional[PFOptions] = None) -> Dict[str, Any]:
    """
    Feeder lock-out with unknown fault location: for every line section of the feeder assume it is the faulted one,
    isolate it, re-close the head breaker for the upstream part and find the best tie for the downstream part.
    Returns one entry per candidate section (best plan each) so the operator can pair it with a fault-location estimate.
    """
    secs = [l for l in model.lines if l.feeder_id == feeder_id and l.in_service]
    if not secs:
        raise ValueError(f"no lines found for feeder '{feeder_id}'")
    sections = []
    for ln in secs:
        r = restoration_options(model, {"kind": "line", "id": ln.id}, limits=limits, options=options, max_rounds=2)
        sections.append({
            "faulted_line": ln.id, "from_bus": ln.from_bus, "to_bus": ln.to_bus, "length_km": ln.length_km,
            "affected_load_mw": r["affected_load_mw"], "affected_asset_ids": r["affected_asset_ids"],
            "best_plan": r.get("recommended_plan"), "n_options": len(r["options"]),
        })
    return {"data_class": "calculated", "feeder_id": feeder_id, "sections": sections,
            "note": "Isolation + upstream re-closure + tie transfer evaluated per candidate faulted section."}


# --------------------------------------------------------------------------- overload relief
def overload_relief_options(
    model: NetworkModel,
    overloaded_trafo: str,
    *,
    limits: Optional[Limits] = None,
    options: Optional[PFOptions] = None,
    target_loading_pct: float = 100.0,
    max_pairs: int = 60,
) -> Dict[str, Any]:
    """
    Corrective options for an overloaded transformer, all verified with a real load flow:
      1. load_transfer  - close a normally-open tie and open a switch on the path to move downstream load to another source
      2. capacity_upgrade - replace by the next standard size
      3. load_shedding  - MW that must be curtailed (estimate, last resort)
    """
    lim = limits or DEFAULT_LIMITS
    t = model.get("trafo", overloaded_trafo)
    sim = WhatIfSession(model, options, lim)
    base = sim.run()
    if not base["converged"]:
        return {"data_class": "calculated", "overloaded": None, "error": "base case did not converge", "options": []}
    tr = next(r for r in base["trafo_results"] if r["trafo"] == overloaded_trafo)
    loading0, p0 = tr["loading_percent"], tr["p_hv_mw"]
    base_m = _metrics(base)
    out: Dict[str, Any] = {"data_class": "calculated", "trafo": overloaded_trafo, "kind": t.kind, "rating_mva": t.sn_mva,
                           "loading_percent": loading0, "target_loading_pct": target_loading_pct, "base": base_m}
    if loading0 is None or loading0 <= target_loading_pct:
        return {**out, "overloaded": False, "options": [], "message": "transformer is not above the target loading"}
    out["overloaded"] = True

    # ---- downstream region of the transformer (buses supplied through it)
    g = model.graph()
    edge_keys = [(u, v, k) for u, v, k, d in g.edges(keys=True, data=True) if d.get("id") == overloaded_trafo]
    gg = g.copy()
    for u, v, k in edge_keys:
        gg.remove_edge(u, v, key=k)
    downstream = nx.node_connected_component(gg, t.lv_bus) if t.lv_bus in gg else {t.lv_bus}
    supplied = model.supplied_buses()

    options_list: List[Dict[str, Any]] = []
    pairs = 0
    for sw in model.switches:
        if sw.closed:
            continue
        # buses on both sides of this open switch (element ends)
        if sw.element_type == "line":
            ln = model.get("line", sw.element_id)
            ends = (ln.from_bus, ln.to_bus)
        elif sw.element_type == "trafo":
            tt = model.get("trafo", sw.element_id)
            ends = (tt.hv_bus, tt.lv_bus)
        else:
            ends = (sw.bus, sw.element_id)
        in_d = [b for b in ends if b in downstream]
        out_d = [b for b in ends if b not in downstream and b in supplied]
        if not in_d or not out_d:
            continue
        tie_bus_in = in_d[0]
        # break candidates: closed line switches on the path T.lv -> tie_bus_in
        try:
            path = nx.shortest_path(gg, t.lv_bus, tie_bus_in)
        except nx.NetworkXNoPath:
            continue
        on_path_edges = {frozenset((a, b)) for a, b in zip(path, path[1:])}
        breaks = []
        for s2 in model.switches:
            if not s2.closed or s2.element_type != "line":
                continue
            ln2 = model.get("line", s2.element_id)
            if frozenset((ln2.from_bus, ln2.to_bus)) in on_path_edges:
                breaks.append(s2)
        for brk in breaks:
            if pairs >= max_pairs:
                break
            pairs += 1
            sim.set_switch(sw.id, True)
            sim.set_switch(brk.id, False)
            res = sim.run()
            m = _metrics(res)
            if res["converged"]:
                trr = next(r for r in res["trafo_results"] if r["trafo"] == overloaded_trafo)
                after = trr["loading_percent"]
                unserved = res["summary"]["unserved_load_mw"]
                moved = (p0 or 0.0) - (trr["p_hv_mw"] or 0.0)
                other = [r for r in res["trafo_results"] if r["trafo"] != overloaded_trafo and r["status"] == "energized"]
                other_max = max((r["loading_percent"] for r in other if r["loading_percent"] is not None), default=None)
                lmax = max((r["loading_percent"] for r in res["line_results"] if r["status"] == "energized" and r["loading_percent"] is not None), default=None)
                # no critical violation other than those already present (the overloaded transformer itself must be relieved)
                new_crit = sorted(set(m["critical_set"]) - set(base_m["critical_set"]))
                m["new_critical"] = new_crit
                feasible = (after is not None and after <= target_loading_pct and
                            unserved <= base["summary"]["unserved_load_mw"] + 1e-9 and not new_crit)
                options_list.append({
                    "type": "load_transfer",
                    "description": f"close tie {sw.id} and open {brk.id}: transfer ≈{moved * 1000:.0f} kW away from {overloaded_trafo}",
                    "steps": [{"action": "close", "switch": sw.id, "reason": "tie to alternate source"},
                              {"action": "open", "switch": brk.id, "reason": "isolate transferred section from overloaded source"}],
                    "load_transferred_mw": moved, "trafo_loading_after_pct": after, "max_other_trafo_loading_pct": other_max,
                    "max_line_loading_pct": lmax, "unserved_load_mw": unserved, "metrics": m, "feasible": bool(feasible),
                })
            else:
                options_list.append({"type": "load_transfer", "description": f"close {sw.id}, open {brk.id}", "feasible": False,
                                     "steps": [], "error": m.get("error"), "metrics": m})
            sim.set_switch(sw.id, False)
            sim.set_switch(brk.id, True)

    # ---- capacity upgrade: smallest standard size that brings the loading to the target (else the largest, flagged infeasible)
    chosen = None
    for size in standard_sizes_above(t.sn_mva, t.kind):
        old = sim.set_trafo_rating(overloaded_trafo, size)
        res = sim.run()
        sim.set_trafo_rating(overloaded_trafo, old)
        if not res["converged"]:
            continue
        trr = next(r for r in res["trafo_results"] if r["trafo"] == overloaded_trafo)
        chosen = (size, trr, res)
        if trr["loading_percent"] <= target_loading_pct:
            break
    if chosen is not None:
        size, trr, res = chosen
        options_list.append({
            "type": "capacity_upgrade",
            "description": f"replace {overloaded_trafo} ({t.sn_mva * 1000:.0f} kVA) by {size * 1000:.0f} kVA "
                           f"(smallest standard size that clears the overload)" if trr["loading_percent"] <= target_loading_pct else
                           f"replace {overloaded_trafo} by {size * 1000:.0f} kVA (largest standard size - still above target)",
            "steps": [{"action": "replace_transformer", "trafo": overloaded_trafo, "new_sn_mva": size}],
            "trafo_loading_after_pct": trr["loading_percent"], "new_rating_mva": size,
            "feasible": trr["loading_percent"] <= target_loading_pct, "metrics": _metrics(res),
            "lead_time_note": "capital work - not an immediate operational action",
        })
    # ---- load shedding estimate
    shed = (p0 or 0.0) * (1.0 - target_loading_pct / loading0)
    options_list.append({
        "type": "load_shedding", "description": f"curtail ≈{shed * 1000:.0f} kW downstream of {overloaded_trafo} until relieved",
        "steps": [], "load_shed_mw": shed, "trafo_loading_after_pct": target_loading_pct, "feasible": True,
        "metrics": None, "note": "estimate (proportional); last resort - affects consumers",
    })
    rank_type = {"load_transfer": 0, "capacity_upgrade": 1, "load_shedding": 2}
    options_list.sort(key=lambda o: (not o["feasible"], rank_type[o["type"]],
                                     (o.get("trafo_loading_after_pct") or 1e9), (o.get("max_other_trafo_loading_pct") or 0)))
    for i, o in enumerate(options_list, start=1):
        o["rank"] = i
    return {**out, "options": options_list, "downstream_buses": len(downstream), "evaluations": sim.evaluations,
            "requires_human_approval": True}
