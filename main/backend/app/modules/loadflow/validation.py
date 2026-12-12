"""Calculated vs measured validation (GRID-LF).

Compares a load-flow run (``data_class: calculated``) with the telemetry that existed at the same snapshot
(``data_class: measured`` — here simulator-generated RMS values). The two are never merged: this module only *reports* how
far the model is from the measurements, per metric, so operators can judge how much to trust a calculated number.

Honesty notes returned with every report:
* DT loads are the **input** of the model (taken from the measurements) so DT active/reactive power agree by construction;
  they are NOT scored. The independent checks are the quantities the network physics has to *produce*: voltages at every
  level, feeder-head and transformer flows, currents, feeder losses.
* Transformer loading is current-based in the engine (pandapower) while the simulator reports S / rating, so a small
  systematic difference is expected and is reported as bias.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session

from .model_builder import snapshot
from .service import DATA_CLASS, LfError, LfRun, parse_ts


def _agg(name: str, unit: str, pairs: list[tuple[str, Optional[float], Optional[float]]], *, independent: bool = True,
         note: str = "", top: int = 5, keep_points: int = 400) -> dict[str, Any]:
    rows = [(a, c, m) for a, c, m in pairs if c is not None and m is not None and not (isinstance(c, float) and math.isnan(c))]
    if not rows:
        return {"metric": name, "unit": unit, "n": 0, "independent": independent, "note": note or "no comparable measurements"}
    errs = [c - m for _, c, m in rows]
    n = len(errs)
    mean_meas = sum(abs(m) for _, _, m in rows) / n
    mae = sum(abs(e) for e in errs) / n
    rmse = math.sqrt(sum(e * e for e in errs) / n)
    worst = sorted(rows, key=lambda r: -abs(r[1] - r[2]))[:top]
    return {
        "metric": name, "unit": unit, "n": n, "independent": independent, "bias": sum(errs) / n, "mae": mae, "rmse": rmse,
        "max_abs_error": max(abs(e) for e in errs), "mean_abs_measured": mean_meas,
        "mae_pct_of_measured": (100.0 * mae / mean_meas) if mean_meas > 1e-9 else None, "note": note,
        "worst": [{"asset_id": a, "calculated": c, "measured": m, "error": c - m} for a, c, m in worst],
        "points": [{"asset_id": a, "calculated": c, "measured": m} for a, c, m in rows[:keep_points]],
    }


def validate_vs_measured(db: Session, run: LfRun) -> dict[str, Any]:
    if not run.converged:
        raise LfError("load flow did not converge — nothing to validate")
    if run.mods:
        raise LfError("what-if scenarios (with modifications) have no measurements to compare against; validate the baseline instead")
    ref_ts: Optional[datetime] = parse_ts(run.snapshot.get("requested_ts")) or parse_ts(run.snapshot.get("newest_sample"))
    tol = float(run.snapshot.get("tolerance_min") or 30.0)
    if run.snapshot.get("mode") == "latest":
        snap = snapshot(db, None)
    else:
        snap = snapshot(db, ref_ts, tol)
    res, m = run.result, run.model
    bus = {b["bus"]: b for b in res["bus_results"]}
    tr = {t["trafo"]: t for t in res["trafo_results"]}
    ln = {l["line"]: l for l in res["line_results"]}
    meas = lambda aid, k: (snap.get(aid) or {}).get(k)  # noqa: E731

    ptrs = [t for t in m.trafos if t.kind == "power"]
    dts = [t for t in m.trafos if t.kind == "distribution"]
    head_lines = {l.to_bus[:-5]: l for l in m.lines if l.to_bus.endswith(".HEAD")}
    metrics: list[dict[str, Any]] = []

    metrics.append(_agg("PTR 11 kV bus voltage", "kV", [(t.id, bus[t.lv_bus]["vm_kv"], meas(t.id, "v_ll_kv")) for t in ptrs if bus[t.lv_bus]["status"] == "energized" and (meas(t.id, "v_ll_kv") or 0) > 1]))
    metrics.append(_agg("PTR LV-side active power", "MW", [(t.id, -tr[t.id]["p_lv_mw"] if tr[t.id]["p_lv_mw"] is not None else None,
                                                           (meas(t.id, "p_kw") / 1000.0) if meas(t.id, "p_kw") is not None else None) for t in ptrs]))
    metrics.append(_agg("Feeder head voltage", "kV", [(f, bus[f + ".HEAD"]["vm_kv"], meas(f, "v_ll_kv")) for f in head_lines
                                                       if f + ".HEAD" in bus and (meas(f, "v_ll_kv") or 0) > 1 and bus[f + ".HEAD"]["status"] == "energized"]))
    metrics.append(_agg("Feeder head active power", "MW", [(f, l_["p_from_mw"], (meas(f, "p_kw") / 1000.0) if meas(f, "p_kw") is not None else None)
                                                           for f, l in head_lines.items() for l_ in [ln[l.id]] if l_["status"] == "energized"]))
    metrics.append(_agg("Feeder head reactive power", "MVAr", [(f, l_["q_from_mvar"], (meas(f, "q_kvar") / 1000.0) if meas(f, "q_kvar") is not None else None)
                                                               for f, l in head_lines.items() for l_ in [ln[l.id]] if l_["status"] == "energized"]))
    metrics.append(_agg("Feeder head current", "A", [(f, (l_["i_from_ka"] or 0) * 1000.0, meas(f, "i_avg_a")) for f, l in head_lines.items()
                                                       for l_ in [ln[l.id]] if l_["status"] == "energized" and l_["i_from_ka"] is not None]))
    metrics.append(_agg("DT secondary (LV) voltage", "kV", [(t.id, bus[t.lv_bus]["vm_kv"], meas(t.id, "v_ll_kv")) for t in dts
                                                            if bus[t.lv_bus]["status"] == "energized" and (meas(t.id, "v_ll_kv") or 0) > 0.1]))
    metrics.append(_agg("DT primary (11 kV tap) voltage", "kV", [(t.id, bus[t.hv_bus]["vm_kv"], meas(t.id, "v_hv_kv")) for t in dts
                                                                  if bus[t.hv_bus]["status"] == "energized" and (meas(t.id, "v_hv_kv") or 0) > 1]))
    metrics.append(_agg("DT loading", "%", [(t.id, tr[t.id]["loading_percent"], meas(t.id, "loading_pct")) for t in dts if tr[t.id]["status"] == "energized"],
                        note="engine loading is current-based; the simulator reports S/rating — a small systematic bias is expected"))
    sim_loss = {f: ((snap.get(f) or {}).get("extra") or {}).get("loss_kw") for f in head_lines}
    bf = {x["feeder_id"]: x for x in res["losses"]["by_feeder"]}
    metrics.append(_agg("Feeder technical losses (lines + DTs)", "kW", [(f, (bf.get(f) or {}).get("p_mw", 0.0) * 1000.0, v) for f, v in sim_loss.items() if v is not None],
                        note="measured = the simulator's own loss accounting for the feeder"))
    # substation level: sum of PTR HV-side P vs substation P
    sub_pairs = []
    by_sub: dict[str, float] = {}
    for t in ptrs:
        sid = (run.elements.get(f"trafo:{t.id}") or {}).get("substation_id")
        if sid and tr[t.id]["p_hv_mw"] is not None:
            by_sub[sid] = by_sub.get(sid, 0.0) + tr[t.id]["p_hv_mw"]
    for sid, p in by_sub.items():
        mp = meas(sid, "p_kw")
        if mp is not None:
            sub_pairs.append((sid, p, mp / 1000.0))
    metrics.append(_agg("Substation 33 kV import (sum of PTR HV P)", "MW", sub_pairs))
    # DT active power is the model INPUT -> shown for transparency, not scored as an independent check
    lres = {x["load"]: x for x in res["load_results"]}
    metrics.append(_agg("DT active power (model input)", "MW",
                        [(l.asset_id or l.id, (lres.get(l.id) or {}).get("p_mw"), (meas(l.asset_id or "", "p_kw") / 1000.0) if meas(l.asset_id or "", "p_kw") is not None else None) for l in m.loads],
                        independent=False, note="DT loads are built from these measurements (plus rooftop PV where present) — agreement is by construction, not a validation"))

    scored = [x for x in metrics if x.get("independent") and x.get("n")]
    return {
        "data_class": DATA_CLASS, "compared_with": "measured", "study_id": run.study_id, "snapshot": run.snapshot,
        "reference_ts": ref_ts.isoformat() if ref_ts else None, "telemetry_assets": len(snap), "metrics": metrics,
        "summary": {"n_metrics": len(scored), "worst_relative_mae_pct": max((x["mae_pct_of_measured"] for x in scored if x.get("mae_pct_of_measured") is not None), default=None)},
        "notes": ["Calculated values come from an AC load flow on the registry model; measured values are RMS telemetry (simulator-generated).",
                  "DT loads are model inputs (not scored). Voltages, feeder-head flows, PTR flows and losses are independent checks.",
                  "Transformer loading: engine is current-based, simulator is S/rating."],
    }
