"""Post-processing of load-flow results: case comparison, voltage profiles, unbalance indicators."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..limits import DEFAULT_LIMITS, Limits, classify_voltage
from ..network_model import NetworkModel


def _delta(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return None if a is None or b is None else b - a


def compare_cases(base: Dict[str, Any], scenario: Dict[str, Any], labels: Tuple[str, str] = ("base", "scenario"),
                  top_n: int = 15) -> Dict[str, Any]:
    """
    Delta between two ``run_ac_powerflow`` results (base -> scenario).
    Matches elements by id; elements present on one side only are listed under ``only_in_base/only_in_scenario``.
    """
    if not base.get("converged") or not scenario.get("converged"):
        return {"data_class": "calculated", "labels": list(labels), "comparable": False,
                "reason": "one of the cases did not converge",
                "converged": {labels[0]: bool(base.get("converged")), labels[1]: bool(scenario.get("converged"))}}

    def idx(rows, key):
        return {r[key]: r for r in rows}

    bb, sb = idx(base["bus_results"], "bus"), idx(scenario["bus_results"], "bus")
    bl, sl = idx(base["line_results"], "line"), idx(scenario["line_results"], "line")
    bt, st = idx(base["trafo_results"], "trafo"), idx(scenario["trafo_results"], "trafo")

    bus_deltas = [{"bus": k, "name": sb[k].get("name"), "base_vm_pu": bb[k]["vm_pu"], "scenario_vm_pu": sb[k]["vm_pu"],
                   "delta_pu": _delta(bb[k]["vm_pu"], sb[k]["vm_pu"]), "base_level": bb[k]["level"],
                   "scenario_level": sb[k]["level"]} for k in bb if k in sb]
    line_deltas = [{"line": k, "base_loading_pct": bl[k]["loading_percent"], "scenario_loading_pct": sl[k]["loading_percent"],
                    "delta_pct": _delta(bl[k]["loading_percent"], sl[k]["loading_percent"]),
                    "base_p_mw": bl[k]["p_from_mw"], "scenario_p_mw": sl[k]["p_from_mw"],
                    "delta_p_mw": _delta(bl[k]["p_from_mw"], sl[k]["p_from_mw"]),
                    "base_loss_mw": bl[k]["pl_mw"], "scenario_loss_mw": sl[k]["pl_mw"]} for k in bl if k in sl]
    trafo_deltas = [{"trafo": k, "base_loading_pct": bt[k]["loading_percent"], "scenario_loading_pct": st[k]["loading_percent"],
                     "delta_pct": _delta(bt[k]["loading_percent"], st[k]["loading_percent"]),
                     "base_p_mw": bt[k]["p_hv_mw"], "scenario_p_mw": st[k]["p_hv_mw"]} for k in bt if k in st]

    def key(v):
        return (v["element"], v["type"])

    bv = {key(v): v for v in base["violations"]}
    sv = {key(v): v for v in scenario["violations"]}
    new = [sv[k] for k in sv if k not in bv]
    resolved = [bv[k] for k in bv if k not in sv]
    persisting = [{"element": k[0], "type": k[1], "base_value": bv[k]["value"], "scenario_value": sv[k]["value"],
                   "base_level": bv[k]["level"], "scenario_level": sv[k]["level"]} for k in bv if k in sv]

    s0, s1 = base["summary"], scenario["summary"]
    summary_delta = {k: _delta(s0.get(k), s1.get(k)) for k in s0 if isinstance(s0.get(k), (int, float)) or s0.get(k) is None}
    pb0, pb1 = base["power_balance"], scenario["power_balance"]

    def top(rows, field):
        rs = [r for r in rows if r.get(field) is not None]
        return sorted(rs, key=lambda r: -abs(r[field]))[:top_n]

    return {
        "data_class": "calculated", "labels": list(labels), "comparable": True,
        "summary": {labels[0]: s0, labels[1]: s1, "delta": summary_delta},
        "losses": {"base_mw": pb0["losses_mw"], "scenario_mw": pb1["losses_mw"], "delta_mw": pb1["losses_mw"] - pb0["losses_mw"],
                   "delta_pct": (100.0 * (pb1["losses_mw"] - pb0["losses_mw"]) / pb0["losses_mw"]) if pb0["losses_mw"] > 1e-12 else None,
                   "base_mvar": pb0["losses_mvar"], "scenario_mvar": pb1["losses_mvar"]},
        "bus_deltas": bus_deltas, "line_deltas": line_deltas, "trafo_deltas": trafo_deltas,
        "top_voltage_changes": top(bus_deltas, "delta_pu"), "top_line_loading_changes": top(line_deltas, "delta_pct"),
        "top_trafo_loading_changes": top(trafo_deltas, "delta_pct"),
        "violations": {"new": new, "resolved": resolved, "persisting": persisting,
                       "n_base": len(bv), "n_scenario": len(sv)},
        "only_in_base": sorted(set(bb) - set(sb)), "only_in_scenario": sorted(set(sb) - set(bb)),
    }


def voltage_profile(result: Dict[str, Any], path_buses: Sequence[str], model: Optional[NetworkModel] = None,
                    limits: Optional[Limits] = None) -> List[Dict[str, Any]]:
    """Voltage profile along an ordered list of buses (e.g. head -> tail of a feeder). With ``model`` adds cumulative km."""
    lim = limits or DEFAULT_LIMITS
    by = {b["bus"]: b for b in result["bus_results"]}
    seg: Dict[frozenset, float] = {}
    if model is not None:
        for ln in model.lines:
            seg[frozenset((ln.from_bus, ln.to_bus))] = ln.length_km
    out, cum, prev = [], 0.0, None
    for bid in path_buses:
        r = by.get(bid)
        if r is None:
            continue
        if prev is not None and model is not None:
            cum += seg.get(frozenset((prev, bid)), 0.0)  # transformers count as 0 km
        out.append({"bus": bid, "name": r["name"], "distance_km": cum if model is not None else None, "vm_pu": r["vm_pu"],
                    "vm_kv": r["vm_kv"], "level": classify_voltage(r["vm_pu"], lim) if r["status"] == "energized" else r["status"]})
        prev = bid
    return out


def feeder_path(model: NetworkModel, end_bus: str, hv_only: bool = True) -> List[str]:
    """Bus path from the supplying source to ``end_bus`` (restricted to the bus voltage level of ``end_bus`` when hv_only)."""
    path = model.path_to_source(end_bus)
    if not hv_only or not path:
        return path
    vn = {b.id: b.vn_kv for b in model.buses}
    lvl = vn[end_bus]
    return [b for b in path if abs(vn[b] - lvl) < 1e-6]


# ------------------------------------------------------------------ unbalance (from RMS phase measurements)
def current_unbalance_pct(i_r: float, i_y: float, i_b: float) -> Optional[float]:
    """Max deviation from the mean phase current, in % of the mean (NEMA style)."""
    vals = [i_r, i_y, i_b]
    avg = sum(vals) / 3.0
    if avg <= 1e-9:
        return None
    return 100.0 * max(abs(v - avg) for v in vals) / avg


def voltage_unbalance_pct(v_r: float, v_y: float, v_b: float) -> Optional[float]:
    """NEMA voltage unbalance on phase (or line) voltage magnitudes."""
    return current_unbalance_pct(v_r, v_y, v_b)


def voltage_unbalance_factor_pct(v_ry: float, v_yb: float, v_br: float) -> Optional[float]:
    """IEC/CIGRE negative/positive sequence ratio (%) from the three LINE-line magnitudes only."""
    a2, b2, c2 = v_ry ** 2, v_yb ** 2, v_br ** 2
    s = a2 + b2 + c2
    if s <= 1e-12:
        return None
    beta = (v_ry ** 4 + v_yb ** 4 + v_br ** 4) / (s ** 2)
    inner = 3.0 - 6.0 * beta
    if inner < 0:
        inner = 0.0
    r = math.sqrt(inner)
    return 100.0 * math.sqrt((1.0 - r) / (1.0 + r))
