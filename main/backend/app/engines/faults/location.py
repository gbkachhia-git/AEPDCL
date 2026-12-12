"""Open-phase detection and impedance-based fault-location estimation along a radial feeder."""
from __future__ import annotations

import cmath
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..network_model import NetworkModel
from .shortcircuit import short_circuit


# --------------------------------------------------------------------------- open phase
def open_phase_indicator(
    i_r: float, i_y: float, i_b: float,
    v_r: Optional[float] = None, v_y: Optional[float] = None, v_b: Optional[float] = None,
    *, i_min_a: float = 5.0, ratio_open: float = 0.10, v_nominal_ph: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Rule-based open-phase (broken conductor / blown fuse) indicator from RMS magnitudes.

    Open phase: one phase current collapses (< ``ratio_open`` x the mean of the other two) while the others carry
    load (> ``i_min_a``).  Supporting evidence: the same phase voltage sags/rises or is unbalanced.
    Returns ``{detected, phase, confidence (0-1), reasons[], values}``; ``confidence`` is a rule score (not a statistical probability).
    """
    cur = {"R": i_r, "Y": i_y, "B": i_b}
    reasons: List[str] = []
    best: Optional[str] = None
    for ph, other in (("R", ("Y", "B")), ("Y", ("R", "B")), ("B", ("R", "Y"))):
        mean_o = sum(cur[o] for o in other) / 2.0
        if mean_o >= i_min_a and cur[ph] < ratio_open * mean_o:
            best = ph
            reasons.append(f"phase {ph} current {cur[ph]:.1f} A is < {ratio_open:.0%} of the other phases ({mean_o:.1f} A)")
    if best is None:
        return {"detected": False, "phase": None, "confidence": 0.0, "reasons": [], "values": cur}
    conf = 0.6
    if v_r is not None and v_y is not None and v_b is not None:
        volts = {"R": v_r, "Y": v_y, "B": v_b}
        mean_v = sum(volts.values()) / 3.0
        dev = abs(volts[best] - mean_v) / mean_v if mean_v > 0 else 0.0
        if dev > 0.03:
            conf += 0.25
            reasons.append(f"phase {best} voltage deviates {dev * 100:.1f} % from the mean")
        if v_nominal_ph and volts[best] < 0.5 * v_nominal_ph:
            conf += 0.1
            reasons.append(f"phase {best} voltage below 50 % of nominal")
    return {"detected": True, "phase": best, "confidence": min(conf, 0.98), "reasons": reasons, "values": cur}


# --------------------------------------------------------------------------- fault location
def source_impedance(model: NetworkModel, head_bus: str, case: str = "max") -> complex:
    """Thevenin positive-sequence impedance (ohm, at the head-bus voltage) from the IEC 60909 3-ph calculation."""
    res = short_circuit(model, ("3ph",), case=case, bus_ids=[head_bus])
    row = res["buses"][0]
    return complex(row["rk_ohm"], row["xk_ohm"])


def _paths_from(model: NetworkModel, head_bus: str) -> List[List[Tuple[str, str, str]]]:
    """All root->leaf paths over lines at the head bus's voltage level: lists of (line_id, from_bus, to_bus)."""
    vn = {b.id: b.vn_kv for b in model.buses}
    lvl = vn[head_bus]
    adj: Dict[str, List[Tuple[str, str]]] = {}
    open_ends = model._open_line_ends()
    for ln in model.lines:
        if not ln.in_service or open_ends.get(ln.id):
            continue
        if abs(vn[ln.from_bus] - lvl) > 1e-6:
            continue
        adj.setdefault(ln.from_bus, []).append((ln.to_bus, ln.id))
        adj.setdefault(ln.to_bus, []).append((ln.from_bus, ln.id))
    paths: List[List[Tuple[str, str, str]]] = []

    def dfs(bus: str, visited: set, acc: List[Tuple[str, str, str]]):
        nxt = [(nb, lid) for nb, lid in adj.get(bus, []) if nb not in visited]
        if not nxt:
            if acc:
                paths.append(list(acc))
            return
        for nb, lid in nxt:
            acc.append((lid, bus, nb))
            dfs(nb, visited | {nb}, acc)
            acc.pop()

    dfs(head_bus, {head_bus}, [])
    return paths


def estimate_fault_location(
    model: NetworkModel,
    head_bus: str,
    i_fault_ka: float,
    fault_type: str = "3ph",
    *,
    v_prefault_ll_kv: Optional[float] = None,
    voltage_factor: float = 1.0,
    z_source_ohm: Optional[complex] = None,
    z0_ratio: float = 3.0,
    end_tolerance: float = 0.01,
) -> Dict[str, Any]:
    """
    Single-ended impedance-based fault location.

    From the fault current seen at the feeder head ``head_bus`` (and the pre-fault voltage) the apparent
    positive-sequence loop impedance |Z1| is derived:
        3ph :  |Z1| = V_LL / (sqrt(3) I)       2ph :  |Z1| = V_LL / (2 I)       1ph :  |Z1| = 3 V_LL/sqrt(3) / ((2 + z0_ratio) I)
    The distance is found where |Z_source + Z_line(d)| equals that value along every possible path (the impedance
    method cannot discriminate between laterals, so several ``candidates`` may be returned and ``ambiguous`` is set).
    Neglected: fault resistance, load current, mutual coupling, DER contribution -> treat as an estimate.
    ``voltage_factor`` is the IEC 60909 c-factor when the current comes from a calculation (c=1.1 for max case).
    """
    if fault_type not in ("3ph", "2ph", "1ph"):
        raise ValueError("fault_type must be 3ph, 2ph or 1ph")
    if i_fault_ka <= 0:
        raise ValueError("fault current must be positive")
    bus = model.bus(head_bus)
    v_ll = (v_prefault_ll_kv if v_prefault_ll_kv is not None else bus.vn_kv) * voltage_factor  # kV
    i_a = i_fault_ka * 1000.0
    v_ll_v = v_ll * 1000.0
    if fault_type == "3ph":
        z_target = v_ll_v / (math.sqrt(3) * i_a)
    elif fault_type == "2ph":
        z_target = v_ll_v / (2.0 * i_a)
    else:
        z_target = (v_ll_v / math.sqrt(3) * 3.0) / ((2.0 + z0_ratio) * i_a)

    zs = z_source_ohm if z_source_ohm is not None else source_impedance(model, head_bus)
    lines = {l.id: l for l in model.lines}
    candidates: List[Dict[str, Any]] = []
    seen = set()
    paths = _paths_from(model, head_bus)
    status = "ok"
    for p_i, path in enumerate(paths):
        z_acc = zs
        dist = 0.0
        located = False
        for seg_no, (lid, fb, tb) in enumerate(path):
            ln = lines[lid]
            z_seg = complex(ln.r_ohm_per_km, ln.x_ohm_per_km) * ln.length_km / max(ln.parallel, 1)
            z_end = z_acc + z_seg
            # a target within ``end_tolerance`` beyond the LAST section is snapped to the feeder end (measurement noise)
            slack = (1.0 + end_tolerance) if seg_no == len(path) - 1 else (1.0 + 1e-9)
            if abs(z_end) * slack >= z_target >= abs(z_acc) - 1e-12:
                lo, hi = 0.0, 1.0
                for _ in range(60):
                    mid = 0.5 * (lo + hi)
                    if abs(z_acc + mid * z_seg) < z_target:
                        lo = mid
                    else:
                        hi = mid
                t = 0.5 * (lo + hi)
                key = (lid, round(t, 3))
                if key not in seen:
                    seen.add(key)
                    d_total = dist + t * ln.length_km
                    nearest = fb if t < 0.5 else tb
                    candidates.append({
                        "line": lid, "feeder_id": ln.feeder_id, "from_bus": fb, "to_bus": tb, "fraction_in_section": t,
                        "distance_from_head_km": d_total, "section_length_km": ln.length_km,
                        "nearest_bus": nearest, "path_index": p_i,
                        "path_buses": [head_bus] + [x[2] for x in path[: [x[0] for x in path].index(lid) + 1]],
                    })
                located = True
                break
            z_acc = z_end
            dist += ln.length_km
        if not located:
            continue
    if not candidates:
        if z_target < abs(zs):
            status = "at_or_behind_source"
            candidates = [{"line": None, "from_bus": head_bus, "to_bus": head_bus, "fraction_in_section": 0.0,
                           "distance_from_head_km": 0.0, "nearest_bus": head_bus, "path_buses": [head_bus]}]
        else:
            status = "beyond_feeder_end"
    candidates.sort(key=lambda c: c["distance_from_head_km"])
    return {
        "data_class": "calculated", "method": "single-ended impedance (positive-sequence)", "fault_type": fault_type,
        "apparent_impedance_ohm": z_target, "source_impedance_ohm": {"r": zs.real, "x": zs.imag, "abs": abs(zs)},
        "status": status, "candidates": candidates, "ambiguous": len(candidates) > 1,
        "assumptions": ["zero fault resistance", "load current neglected", "uniform positive-sequence line impedance",
                        "1-ph: zero-sequence = z0_ratio x positive-sequence"],
    }
