"""IEC 60909 short-circuit levels (pandapower.shortcircuit) and breaker-duty checks."""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence

import pandapower.shortcircuit as psc

from ..network_model import NetworkModel
from ..loadflow.builder import build_pandapower_net

FAULT_TYPES = ("3ph", "2ph", "1ph")

# default interrupting ratings [kA] used by fault_duty_violations when nothing else is supplied
DEFAULT_BREAKER_RATING_KA: Dict[float, float] = {33.0: 25.0, 11.0: 16.0, 0.433: 35.0}


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else v


def short_circuit(
    model: NetworkModel,
    fault_types: Sequence[str] = FAULT_TYPES,
    case: str = "max",
    bus_ids: Optional[Sequence[str]] = None,
    r_fault_ohm: float = 0.0,
    x_fault_ohm: float = 0.0,
) -> Dict[str, Any]:
    """
    Initial symmetrical short-circuit current I''k and apparent power S''k at every bus (or ``bus_ids``) for
    3-phase, 2-phase (line-line) and 1-phase (line-earth) faults.

    ``case='max'`` uses the ext-grid maximum short-circuit level, ``'min'`` the minimum (needs ``s_sc_min_mva``).
    Inverter DER are ignored (standard conservative practice for LV/MV studies).
    1-ph results need zero-sequence data: line r0/x0 default to 3x positive sequence; transformers default to the
    model's ``vector_group`` (Dyn) with vk0 = vk.  Warnings list anything that was defaulted or failed.
    """
    t0 = time.perf_counter()
    warnings: List[str] = []
    for et in fault_types:
        if et not in FAULT_TYPES:
            raise ValueError(f"unsupported fault type '{et}' (use one of {FAULT_TYPES})")
    if case not in ("max", "min"):
        raise ValueError("case must be 'max' or 'min'")
    missing = [e.id for e in model.ext_grids if e.in_service and e.s_sc_max_mva is None]
    if missing:
        warnings.append(f"ext_grid(s) {missing} have no s_sc_max_mva: short-circuit level assumed 1000 MVA")
    if case == "min":
        miss_min = [e.id for e in model.ext_grids if e.in_service and e.s_sc_min_mva is None]
        if miss_min:
            raise ValueError(f"minimum case requested but ext_grid(s) {miss_min} have no s_sc_min_mva")

    m = model
    if missing:
        m = model.copy()
        for e in m.ext_grids:
            if e.s_sc_max_mva is None:
                e.s_sc_max_mva, e.rx_max = 1000.0, 0.1
    bt = build_pandapower_net(m, short_circuit=True, include_der=False)
    net = bt.net
    net.line["endtemp_degree"] = 80.0  # needed by the minimum case (conductor end temperature)
    sel_idx = None
    if bus_ids is not None:
        sel_idx = [bt.bus_idx[b] for b in bus_ids]

    per_bus: Dict[str, Dict[str, Any]] = {}
    for b in m.buses:
        per_bus[b.id] = {"bus": b.id, "name": b.name or b.id, "vn_kv": b.vn_kv, "kind": b.kind, "ikss_ka": {}, "skss_mva": {}}
    for ft in fault_types:
        try:
            kw = dict(fault=ft, case=case, ip=False, ith=False, r_fault_ohm=r_fault_ohm, x_fault_ohm=x_fault_ohm)
            if sel_idx is not None:
                kw["bus"] = sel_idx
            psc.calc_sc(net, **kw)
        except Exception as e:  # noqa: BLE001
            warnings.append(f"{ft}: calculation failed ({type(e).__name__}: {str(e)[:160]})")
            continue
        res = net.res_bus_sc
        for b in m.buses:
            i = bt.bus_idx[b.id]
            if i not in res.index:
                continue
            row = res.loc[i]
            ik = _f(row.get("ikss_ka"))
            per_bus[b.id]["ikss_ka"][ft] = ik
            per_bus[b.id]["skss_mva"][ft] = _f(row.get("skss_mw"))
            if ft == "3ph":
                per_bus[b.id]["rk_ohm"] = _f(row.get("rk_ohm"))
                per_bus[b.id]["xk_ohm"] = _f(row.get("xk_ohm"))
    rows = [v for v in per_bus.values() if v["ikss_ka"] and (bus_ids is None or v["bus"] in set(bus_ids))]
    for r in rows:
        vals = [x for x in r["ikss_ka"].values() if x is not None]
        r["max_ikss_ka"] = max(vals) if vals else None
        if r.get("rk_ohm") is not None and r.get("xk_ohm") is not None:
            r["z_ohm"] = math.hypot(r["rk_ohm"], r["xk_ohm"])
    return {
        "data_class": "calculated", "standard": "IEC 60909-0", "case": case, "fault_types": list(fault_types),
        "buses": rows, "warnings": warnings, "runtime_ms": (time.perf_counter() - t0) * 1000.0,
        "assumptions": ["balanced network, pre-fault voltage factor c per IEC 60909 (lv_tol 10 %)",
                        "inverter-based DER and load contribution ignored", "zero-sequence data defaulted where absent"],
    }


def fault_duty_violations(result: Mapping[str, Any], rating_ka_by_vn: Optional[Mapping[float, float]] = None,
                          margin_pct: float = 0.0) -> List[Dict[str, Any]]:
    """Buses whose maximum fault current exceeds the interrupting rating of switchgear at that voltage level."""
    ratings = dict(DEFAULT_BREAKER_RATING_KA)
    if rating_ka_by_vn:
        ratings.update({float(k): float(v) for k, v in rating_ka_by_vn.items()})
    out = []
    for b in result["buses"]:
        rating = next((r for vn, r in ratings.items() if abs(vn - b["vn_kv"]) < 1e-6), None)
        ik = b.get("max_ikss_ka")
        if rating is None or ik is None:
            continue
        limit = rating * (1.0 - margin_pct / 100.0)
        if ik > limit:
            out.append({"bus": b["bus"], "vn_kv": b["vn_kv"], "max_ikss_ka": ik, "rating_ka": rating,
                        "utilisation_pct": 100.0 * ik / rating, "type": "fault_duty_exceeded"})
    return sorted(out, key=lambda d: -d["utilisation_pct"])
