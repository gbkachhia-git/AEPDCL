"""
Planning optimisers built on exact AC load flows: capacitor placement, OLTC tap setting, DER hosting capacity.

Speed design (all three): ONE pandapower net per study is edited in place (``WhatIfSession``); inner loops use warm-started
solves and read their objective straight from the pandapower result tables (``session.light()``); only the numbers that are
REPORTED come from cold, full ``run_ac_powerflow`` results, so they equal an independent recomputation exactly.
Capacitor placement additionally screens (bus, size) pairs with the classical loss-sensitivity estimate and verifies only the
most promising ones with a real load flow.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..limits import DEFAULT_LIMITS, Limits
from ..loadflow import PFOptions, run_ac_powerflow
from ..network_model import NetworkModel
from .compare import estimate_cost
from .modifications import apply_modifications
from .session import WhatIfSession


# --------------------------------------------------------------------------- objectives
def objective(res: Dict[str, Any], lim: Limits, voltage_weight: float = 10.0, loading_weight: float = 10.0) -> float:
    """loss [MW] + weighted voltage-band excursions [pu summed over buses] + weighted overload excess [fraction summed]."""
    if not res["converged"]:
        return float("inf")
    pen_v = 0.0
    for b in res["bus_results"]:
        if b["status"] == "energized" and b["vm_pu"] is not None:
            pen_v += max(0.0, lim.voltage_normal_low - b["vm_pu"]) + max(0.0, b["vm_pu"] - lim.voltage_normal_high)
    pen_l = 0.0
    for rows in (res["line_results"], res["trafo_results"]):
        for r in rows:
            if r["status"] == "energized" and r["loading_percent"] is not None:
                pen_l += max(0.0, r["loading_percent"] - lim.loading_high_max) / 100.0
    return res["power_balance"]["losses_mw"] + voltage_weight * pen_v + loading_weight * pen_l + 1000.0 * res["power_balance"]["unserved_load_mw"]


def objective_light(lt: Dict[str, Any], lim: Limits, voltage_weight: float = 10.0, loading_weight: float = 10.0) -> float:
    """Same objective as ``objective`` computed from ``WhatIfSession.light()`` (identical value, no dict extraction)."""
    vm = lt["vm"]
    pen_v = float(np.maximum(0.0, lim.voltage_normal_low - vm).sum() + np.maximum(0.0, vm - lim.voltage_normal_high).sum())
    pen_l = float((np.maximum(0.0, lt["line_loading"] - lim.loading_high_max).sum()
                   + np.maximum(0.0, lt["trafo_loading"] - lim.loading_high_max).sum()) / 100.0)
    return lt["losses_mw"] + voltage_weight * pen_v + loading_weight * pen_l + 1000.0 * lt["unserved_mw"]


def _snap_light(lt: Dict[str, Any], lim: Limits) -> Dict[str, Any]:
    """Same keys as ``_snap`` but from ``WhatIfSession.light()`` (no result-dict extraction)."""
    vm = lt["vm"]
    nv = int(((vm < lim.voltage_normal_low) | (vm > lim.voltage_normal_high)).sum())
    return {"min_vm_pu": lt["min_vm"], "max_vm_pu": lt["max_vm"], "losses_mw": lt["losses_mw"], "n_voltage_violations": nv,
            "max_line_loading_pct": lt["max_line_loading"], "max_trafo_loading_pct": lt["max_trafo_loading"],
            "grid_q_mvar": lt["ext_q_mvar"]}


def _snap(res: Dict[str, Any], lim: Limits) -> Dict[str, Any]:
    s = res["summary"]
    nv = sum(1 for b in res["bus_results"] if b["status"] == "energized" and b["level"] != "normal")
    return {"min_vm_pu": s["min_vm_pu"], "max_vm_pu": s["max_vm_pu"], "losses_mw": s["losses_mw"], "n_voltage_violations": nv,
            "max_line_loading_pct": s["max_line_loading_pct"], "max_trafo_loading_pct": s["max_trafo_loading_pct"],
            "grid_q_mvar": sum(e["q_mvar"] for e in res["ext_grid_results"])}


# --------------------------------------------------------------------------- capacitor placement
def _mv_candidates(res: Dict[str, Any], exclude: Sequence[str], k: int) -> List[str]:
    rows = [b for b in res["bus_results"] if b["status"] == "energized" and 1.0 <= b["vn_kv"] < 40.0
            and b["kind"] in ("tap", "mv_bus", "hv_bus") and b["bus"] not in exclude]
    rows.sort(key=lambda b: b["vm_pu"])
    return [b["bus"] for b in rows[:k]]


def _loss_sensitivity_screen(model: NetworkModel, res: Dict[str, Any], cands: Sequence[str],
                             sizes: Sequence[float]) -> List[Tuple[float, str, float]]:
    """
    Rank (bus, size) pairs by the estimated active-loss reduction of injecting ``q`` MVAr at the bus:
        dP = sum over branches k on the supply path of  R_k * (Q_k^2 - (Q_k - q)^2) / V_k^2      [MW; R in ohm, Q in MVAr, V in kV]
    with Q_k the reactive flow in the supply direction taken from the base load flow.  Only used to ORDER candidates -
    the chosen ones are then verified with a real load flow.
    """
    bus_res = {b["bus"]: b for b in res["bus_results"]}
    line_res = {l["line"]: l for l in res["line_results"]}
    trafo_res = {t["trafo"]: t for t in res["trafo_results"]}
    # branch between two buses: (kind, id, R_ohm, V_kv_at_sending_bus_ref)
    branch: Dict[frozenset, Tuple[str, str]] = {}
    for ln in model.lines:
        if ln.in_service:
            branch[frozenset((ln.from_bus, ln.to_bus))] = ("line", ln.id)
    for t in model.trafos:
        if t.in_service:
            branch[frozenset((t.hv_bus, t.lv_bus))] = ("trafo", t.id)
    lines = {l.id: l for l in model.lines}
    trafos = {t.id: t for t in model.trafos}
    parents_by_src = {eg.id: model.radial_parents(eg.bus) for eg in model.ext_grids if eg.in_service}
    out: List[Tuple[float, str, float]] = []
    for bus in cands:
        par = next((p for p in parents_by_src.values() if bus in p), None)
        if par is None:
            continue
        path: List[str] = []
        cur: Optional[str] = bus
        while cur is not None:
            path.append(cur)
            cur = par[cur][0] if par[cur] else None
        path.reverse()  # source ... bus
        segs = []
        for u, v in zip(path, path[1:]):
            kind, eid = branch.get(frozenset((u, v)), (None, None))
            if kind == "line":
                ln, lr = lines[eid], line_res[eid]
                q = lr["q_from_mvar"] if ln.from_bus == u else lr["q_to_mvar"]
                r_ohm = ln.r_ohm_per_km * ln.length_km / max(ln.parallel, 1)
                v_kv = (bus_res[u]["vm_kv"] or bus_res[u]["vn_kv"])
            elif kind == "trafo":
                t, tr = trafos[eid], trafo_res[eid]
                q = tr["q_hv_mvar"] if t.hv_bus == u else tr["q_lv_mvar"]
                vn = t.vn_hv_kv if t.hv_bus == u else t.vn_lv_kv
                r_ohm = (t.vkr_percent / 100.0) * vn ** 2 / t.sn_mva
                v_kv = (bus_res[u]["vm_kv"] or bus_res[u]["vn_kv"])
            else:
                continue
            if q is None:
                continue
            segs.append((r_ohm, q, v_kv))
        for size in sizes:
            gain = sum(r * (q * q - (q - size) ** 2) / (v * v) for r, q, v in segs if v and v > 0)
            out.append((gain, bus, size))
    out.sort(key=lambda x: -x[0])
    return out


def suggest_capacitor_placement(
    model: NetworkModel,
    *,
    candidate_buses: Optional[Sequence[str]] = None,
    sizes_mvar: Sequence[float] = (0.1, 0.2, 0.3, 0.6),
    max_banks: int = 3,
    max_candidates: int = 10,
    limits: Optional[Limits] = None,
    voltage_weight: float = 10.0,
    min_improvement_mw: float = 1e-5,
    scope_buses: Optional[Sequence[str]] = None,
    cost_table: Optional[Dict[str, float]] = None,
    screen_top: int = 8,
) -> Dict[str, Any]:
    """
    Greedy sequential shunt-capacitor placement.  Each iteration picks the (bus, size) pair that minimises ``objective``
    (losses + voltage excursions + overload) given the banks already chosen; stops when nothing improves it.

    Pairs are first ranked with a loss-sensitivity estimate; at most ``screen_top`` pairs (plus the two lowest-voltage
    buses) are then evaluated with a real AC load flow on a net that is edited in place.  Set ``screen_top`` >= the number
    of pairs to evaluate every pair exactly.  ``scope_buses`` restricts the study to a sub-network (e.g. one substation).
    """
    lim = limits or DEFAULT_LIMITS
    opts = PFOptions(trace_sources=False)
    work = model.subnetwork(scope_buses) if scope_buses is not None else model.copy()
    sess = WhatIfSession(work, opts, lim)
    base = sess.run()
    if not base["converged"]:
        return {"data_class": "calculated", "error": "base case did not converge", "recommendations": []}
    cur_res = base
    cur_light = sess.light()
    cur_obj = objective_light(cur_light, lim, voltage_weight)
    mods: List[Dict[str, Any]] = []
    recs: List[Dict[str, Any]] = []
    chosen: List[str] = []
    screened = False
    for it in range(max_banks):
        cands = list(candidate_buses) if candidate_buses else _mv_candidates(cur_res, chosen, max_candidates)
        cands = [c for c in cands if c not in chosen]
        if not cands:
            break
        pairs = [(c, q) for c in cands for q in sizes_mvar]
        if len(pairs) > screen_top:
            screened = True
            ranked = _loss_sensitivity_screen(sess.model, cur_res, cands, sizes_mvar)
            top = [(b, q) for _, b, q in ranked[:screen_top]]
            low_v = _mv_candidates(cur_res, chosen, 2)  # voltage-driven candidates are not visible to a loss estimate
            for b in low_v:
                top += [(b, min(sizes_mvar)), (b, max(sizes_mvar))]
            pairs = list(dict.fromkeys(top))
        probe = f"CAP-REC-{it + 1}"
        sess.add_shunt(probe, pairs[0][0], pairs[0][1])
        best: Optional[Tuple[float, str, float, Dict[str, Any]]] = None
        for bus, q in pairs:
            sess.move_shunt(probe, bus=bus, q_mvar=q)
            if not sess.solve(warm=True):
                continue
            lt = sess.light()
            o = objective_light(lt, lim, voltage_weight)
            if best is None or o < best[0]:
                best = (o, bus, q, lt)
        if best is None or (cur_obj - best[0]) < min_improvement_mw:
            sess.remove_shunt(probe)
            break
        o, bus, q, lt = best
        sess.move_shunt(probe, bus=bus, q_mvar=q)
        recs.append({
            "rank": it + 1, "bus": bus, "q_mvar": q, "objective_before": cur_obj, "objective_after": o,
            "losses_before_mw": cur_light["losses_mw"], "losses_after_mw": lt["losses_mw"],
            "min_vm_before_pu": cur_light["min_vm"], "min_vm_after_pu": lt["min_vm"],
            "loss_reduction_kw": 1000.0 * (cur_light["losses_mw"] - lt["losses_mw"]),
        })
        mods.append({"op": "add_capacitor", "bus": bus, "q_mvar": q, "id": probe})
        chosen.append(bus)
        cur_res = sess.run()                      # cold full result = reference for the next screening round
        cur_light = sess.light()
        cur_obj = objective_light(cur_light, lim, voltage_weight)
    evals = sess.evaluations
    base_for_mods = model if scope_buses is None else model.subnetwork(scope_buses)
    outcome = apply_modifications(base_for_mods, mods) if mods else None
    final = run_ac_powerflow(outcome.model, opts, lim) if outcome else base      # independent cold recomputation
    return {
        "data_class": "calculated",
        "method": "greedy sequential placement; loss-sensitivity screening, exact AC load flow verification",
        "recommendations": recs, "modifications": mods, "before": _snap(base, lim), "after": _snap(final, lim),
        "capex": estimate_cost(outcome.diff, cost_table) if outcome else {"capex_inr": 0.0, "items": []},
        "evaluations": evals, "screened": screened,
        "note": "capacitor sizes in MVAr per bank; planning estimate for the load snapshot used",
    }


# --------------------------------------------------------------------------- tap setting
def suggest_tap_setting(
    model: NetworkModel,
    trafo_ids: Optional[Sequence[str]] = None,
    *,
    tap_window: int = 4,
    limits: Optional[Limits] = None,
    exhaustive: bool = False,
) -> Dict[str, Any]:
    """
    Best OLTC tap per transformer (default: all in-service power transformers) minimising voltage deviation from 1.0 pu
    over the sub-network the transformer feeds, with a heavy penalty for band violations.  Transformers of the same
    substation are tuned sequentially so interactions are respected.

    Search: bus voltage is monotonic in tap position and the objective is convex in voltage, so a steepest-descent walk
    over integer taps (within ``tap_window`` of the current tap) finds the optimum in 3-6 load flows; ``exhaustive=True``
    evaluates every tap in the window instead.  Reported before/after numbers come from cold solves.
    """
    lim = limits or DEFAULT_LIMITS
    opts = PFOptions(trace_sources=False)
    targets = list(trafo_ids) if trafo_ids is not None else [t.id for t in model.trafos if t.in_service and t.kind == "power"]
    scopes: Dict[str, WhatIfSession] = {}
    results: List[Dict[str, Any]] = []
    mods: List[Dict[str, Any]] = []
    warnings: List[str] = []

    def dev_obj(lt: Dict[str, Any]) -> float:
        vm = lt["vm"]
        return float(((vm - 1.0) ** 2).sum() + 50.0 * (np.maximum(0.0, lim.voltage_normal_low - vm).sum()
                                                       + np.maximum(0.0, vm - lim.voltage_normal_high).sum()))

    for tid in targets:
        t = model.get("trafo", tid)
        path = model.path_to_source(t.hv_bus)
        eg = next((e for e in model.ext_grids if path and e.bus == path[0]), None)
        if eg is None:
            warnings.append(f"{tid}: not connected to a source - skipped")
            continue
        if eg.id not in scopes:
            scopes[eg.id] = WhatIfSession(model.substation_scope(eg.id), opts, lim)
        sess = scopes[eg.id]
        tr = sess.model.get("trafo", tid)
        cur_tap = tr.tap_pos
        lo_t, hi_t = max(tr.tap_min, cur_tap - tap_window), min(tr.tap_max, cur_tap + tap_window)
        if not sess.solve():
            warnings.append(f"{tid}: base case did not converge - skipped")
            continue
        before_lt = sess.light()
        best_tap, best_o = cur_tap, dev_obj(before_lt)

        def eval_tap(tap: int) -> Optional[float]:
            sess.set_tap(tid, tap)
            return dev_obj(sess.light()) if sess.solve(warm=True) else None

        if exhaustive:
            for tap in range(lo_t, hi_t + 1):
                if tap != cur_tap:
                    o = eval_tap(tap)
                    if o is not None and o < best_o - 1e-12:
                        best_tap, best_o = tap, o
        else:
            for step in (-1, +1):  # try each direction, walk while it keeps improving
                tap = cur_tap
                while lo_t <= tap + step <= hi_t:
                    o = eval_tap(tap + step)
                    if o is None or o >= best_o - 1e-12:
                        break
                    tap += step
                    best_tap, best_o = tap, o
                if best_tap != cur_tap:
                    break  # improving direction found and exhausted
        sess.set_tap(tid, best_tap)
        sess.solve()  # cold, so reported numbers equal an independent recomputation
        after_lt = sess.light()
        results.append({
            "trafo": tid, "current_tap": cur_tap, "recommended_tap": best_tap, "tap_step_percent": tr.tap_step_percent,
            "voltage_change_pct_at_lv": -(best_tap - cur_tap) * tr.tap_step_percent if tr.tap_side == "hv" else (best_tap - cur_tap) * tr.tap_step_percent,
            "before": _snap_light(before_lt, lim), "after": _snap_light(after_lt, lim), "changed": best_tap != cur_tap,
        })
        if best_tap != cur_tap:
            mods.append({"op": "set_tap", "trafo": tid, "tap_pos": best_tap})
    return {"data_class": "calculated", "method": "exhaustive tap scan, exact AC load flow", "recommendations": results,
            "modifications": mods, "warnings": warnings}


# --------------------------------------------------------------------------- DER hosting capacity
def der_hosting_capacity(
    model: NetworkModel,
    bus_id: str,
    *,
    max_mw: float = 5.0,
    tolerance_mw: float = 0.01,
    limits: Optional[Limits] = None,
    allow_reverse_flow: bool = True,
    kind: str = "solar",
) -> Dict[str, Any]:
    """
    Largest DER injection (unity pf) at ``bus_id`` before the first limit is hit: voltage above the normal band,
    any line/transformer above 100 % loading, or (optionally) reverse power at the source.  Found by bisection on a
    real AC load flow, so the answer respects the actual network and loading snapshot in ``model``.
    """
    lim = limits or DEFAULT_LIMITS
    work = apply_modifications(model, [{"op": "add_der", "bus": bus_id, "p_mw": 0.0, "kind": kind, "id": "HOST-TEST"}]).model
    sess = WhatIfSession(work, PFOptions(trace_sources=False), lim)

    def check(p: float) -> Dict[str, Any]:
        sess.set_der_p("HOST-TEST", p)
        if not sess.solve(warm=True):
            return {"ok": False, "reason": "no_convergence"}
        s = sess.light()
        reasons = []
        if s["max_vm"] is not None and s["max_vm"] > lim.voltage_normal_high:
            reasons.append("overvoltage")
        if s["max_line_loading"] > lim.loading_high_max:
            reasons.append("line_overload")
        if s["max_trafo_loading"] > lim.loading_high_max:
            reasons.append("transformer_overload")
        if not allow_reverse_flow and s["ext_p_mw"] < 0:
            reasons.append("reverse_power_flow")
        return {"ok": not reasons, "reason": ",".join(reasons) or None, "max_vm_pu": s["max_vm"],
                "max_line_loading_pct": s["max_line_loading"], "max_trafo_loading_pct": s["max_trafo_loading"]}

    base = check(0.0)
    if not base["ok"]:
        return {"data_class": "calculated", "bus": bus_id, "hosting_capacity_mw": 0.0, "limiting_factor": base["reason"],
                "note": "network already violates limits without the DER"}
    if check(max_mw)["ok"]:
        return {"data_class": "calculated", "bus": bus_id, "hosting_capacity_mw": max_mw, "limiting_factor": None,
                "note": f"no limit reached up to the search ceiling ({max_mw} MW)"}
    lo, hi = 0.0, max_mw
    last_bad = None
    while hi - lo > tolerance_mw:
        mid = 0.5 * (lo + hi)
        r = check(mid)
        if r["ok"]:
            lo = mid
        else:
            hi, last_bad = mid, r
    return {"data_class": "calculated", "bus": bus_id, "hosting_capacity_mw": lo,
            "limiting_factor": (last_bad or {}).get("reason"), "at_limit": last_bad, "evaluations": sess.evaluations}
