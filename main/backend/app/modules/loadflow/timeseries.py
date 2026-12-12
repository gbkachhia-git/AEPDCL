"""Time-series load flow (GRID-LF): a real AC power flow at every step of a time range.

mode="measured" (default): for each step the model is rebuilt from that step's telemetry bucket (loads, rooftop/ground PV,
    BESS, measured 33 kV slack voltage, measured OLTC taps) and solved with ``run_ac_powerflow`` — every point is exactly what a
    single-snapshot run at that timestamp would give (a test asserts this).
mode="fast": one pandapower net is re-used and only load/DER vectors change (ENGINES-A ``run_timeseries``); slack voltage and taps
    stay at their values at the *last* step. ~10x quicker, intended for what-if horizons / long ranges.

Output is ``data_class: "calculated"`` and carries the matching *measured* aggregates (sum of PTR LV-side power, sum of DT load)
as separate series so the UI can plot calculated vs measured without mixing them.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.engines.loadflow import PFOptions, run_ac_powerflow, run_timeseries as engine_timeseries

from .model_builder import BuildOptions, build_model, load_registry, snapshot_series
from .service import DATA_CLASS, LfError, limits_with_override, parse_ts, pf_options_from_settings

MAX_STEPS = 200


def _floor(t: datetime, step_s: int) -> datetime:
    return datetime.fromtimestamp((t.timestamp() // step_s) * step_s, tz=timezone.utc)


def run_range(db: Session, *, scope: str = "network", scope_id: Optional[str] = None, frm: Any, to: Any, step_min: float = 60.0,
              mode: str = "measured", options: Optional[dict[str, Any]] = None, limits: Optional[dict[str, Any]] = None,
              build_options: Optional[dict[str, Any]] = None, max_elements: int = 40) -> dict[str, Any]:
    t0 = time.perf_counter()
    f, t = parse_ts(frm), parse_ts(to)
    if f is None or t is None or t <= f:
        raise LfError("from/to must be valid timestamps with from < to")
    step_s = max(int(step_min * 60), 60)
    first = _floor(f, step_s)
    stamps: list[datetime] = []
    cur = first
    while cur < t:
        stamps.append(cur)
        cur += timedelta(seconds=step_s)
    if not stamps:
        raise LfError("range contains no step")
    if len(stamps) > MAX_STEPS:
        raise LfError(f"too many steps ({len(stamps)} > {MAX_STEPS}); increase step_min or shorten the range")
    if mode not in ("measured", "fast"):
        raise LfError("mode must be measured | fast")

    ser = snapshot_series(db, first, stamps[-1] + timedelta(seconds=step_s), step_s)
    registry = load_registry(db)
    lim = limits_with_override(limits)
    opts = pf_options_from_settings(options)
    bo_kw = {k: v for k, v in (build_options or {}).items() if k in BuildOptions.__dataclass_fields__ and k not in ("scope", "scope_id", "ts")}

    def snap_at(ts: datetime) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for aid, by_b in ser.items():
            v = by_b.get(ts)
            if v is not None:
                out[aid] = {**v, "ts": ts, "stale": False}
        return out

    series: dict[str, Any] = {k: [] for k in ("load_mw", "generation_mw", "losses_mw", "min_vm_pu", "max_vm_pu", "max_line_loading_pct",
                                              "max_trafo_loading_pct", "n_violations", "unserved_load_mw", "grid_import_mw", "der_mw")}
    bus_vm: dict[str, list] = {}
    trafo_ld: dict[str, list] = {}
    line_ld: dict[str, list] = {}
    src_p: dict[str, list] = {}
    converged: list[bool] = []
    errors: list[Optional[str]] = []
    fb_steps: list[int] = []
    meas_ptr: list[Optional[float]] = []
    calc_ptr: list[Optional[float]] = []
    meas_dt: list[Optional[float]] = []
    build_ref = None

    def blank(k: int) -> None:
        for key in series:
            series[key].append(None)
        for d in (bus_vm, trafo_ld, line_ld, src_p):
            for lst in d.values():
                if len(lst) < k + 1:
                    lst.append(None)

    def push(name_map: dict[str, list], key: str, val: Optional[float], k: int) -> None:
        lst = name_map.setdefault(key, [None] * k)
        while len(lst) < k:
            lst.append(None)
        lst.append(val)

    if mode == "measured":
        for k, ts in enumerate(stamps):
            snap = snap_at(ts)
            b = build_model(db, BuildOptions(scope=scope, scope_id=scope_id, ts=ts, **bo_kw), snap=snap, registry=registry)
            build_ref = build_ref or b
            if b.fallbacks:
                fb_steps.append(k)
            res = run_ac_powerflow(b.model, PFOptions(**{**opts.to_dict(), "trace_sources": False}), lim)
            converged.append(bool(res.get("converged")))
            errors.append(None if res.get("converged") else (res.get("errors") or [{}])[0].get("message"))
            meas_ptr.append(_sum(snap, [t.id for t in b.model.trafos if t.kind == "power"], "p_kw"))
            meas_dt.append(_sum(snap, [l.asset_id for l in b.model.loads if l.asset_id], "p_kw"))
            if not res.get("converged"):
                blank(k)
                calc_ptr.append(None)
                continue
            _collect(res, series, k)
            for x in res["bus_results"]:
                push(bus_vm, x["bus"], x["vm_pu"], k)
            for x in res["trafo_results"]:
                push(trafo_ld, x["trafo"], x["loading_percent"], k)
            for x in res["line_results"]:
                push(line_ld, x["line"], x["loading_percent"], k)
            for x in res["ext_grid_results"]:
                push(src_p, x["ext_grid"], x["p_mw"], k)
            for x in res["der_results"]:
                push(src_p, x["der"], x["p_mw"], k)
            calc_ptr.append(sum(-x["p_lv_mw"] for x in res["trafo_results"] if x["kind"] == "power" and x["p_lv_mw"] is not None))
        meta_model = build_ref.model if build_ref else None
    else:
        last = stamps[-1]
        b = build_model(db, BuildOptions(scope=scope, scope_id=scope_id, ts=last, **bo_kw), snap=snap_at(last), registry=registry)
        build_ref = b
        m = b.model
        lv: dict[str, list[float]] = {}
        lq: dict[str, list[float]] = {}
        dv: dict[str, list[float]] = {}
        for ld in m.loads:
            vals = [(ser.get(ld.asset_id or "", {}).get(ts) or {}) for ts in stamps]
            lv[ld.id] = [((v.get("p_kw") if v.get("p_kw") is not None else ld.p_mw * 1000.0) / 1000.0) for v in vals]
            lq[ld.id] = [((v.get("q_kvar") if v.get("q_kvar") is not None else ld.q_mvar * 1000.0) / 1000.0) for v in vals]
        for d in m.ders:
            vals = [(ser.get(d.asset_id or "", {}).get(ts) or {}) for ts in stamps]
            dv[d.id] = [((v.get("p_kw") if v.get("p_kw") is not None else d.p_mw * 1000.0) / 1000.0) for v in vals]
        # rooftop PV is added back to its DT load in the builder; mirror that here so fast == measured
        for d in m.ders:
            if d.kind == "solar" and d.bus.endswith(".LV"):
                lid = next((l.id for l in m.loads if l.bus == d.bus), None)
                if lid:
                    lv[lid] = [a + b_ for a, b_ in zip(lv[lid], dv[d.id])]
        ts_res = engine_timeseries(m, [s.isoformat() for s in stamps], load_vectors=lv, load_q_vectors=lq, der_vectors=dv, options=opts, limits=lim,
                                   bus_ids=[x.id for x in m.buses], line_ids=[x.id for x in m.lines], trafo_ids=[x.id for x in m.trafos])
        s = ts_res["series"]
        series.update({"load_mw": s["load_mw"], "generation_mw": s["generation_mw"], "losses_mw": s["losses_mw"], "min_vm_pu": s["min_vm_pu"],
                       "max_vm_pu": s["max_vm_pu"], "max_line_loading_pct": s["max_line_loading_pct"], "max_trafo_loading_pct": s["max_trafo_loading_pct"],
                       "n_violations": s["n_violations"], "unserved_load_mw": s["unserved_load_mw"]})
        series["grid_import_mw"] = [sum(v[i] or 0.0 for k, v in s["source_p_mw"].items() if k in {e.id for e in m.ext_grids}) for i in range(len(stamps))]
        series["der_mw"] = [sum(v[i] or 0.0 for k, v in s["source_p_mw"].items() if k in {d.id for d in m.ders}) for i in range(len(stamps))]
        bus_vm, trafo_ld, line_ld, src_p = s["bus_vm_pu"], s["trafo_loading_pct"], s["line_loading_pct"], s["source_p_mw"]
        converged = list(ts_res.get("converged") or [True] * len(stamps))
        errors = list(ts_res.get("errors") or [None] * len(stamps))
        for k, ts in enumerate(stamps):
            snap = snap_at(ts)
            meas_ptr.append(_sum(snap, [t.id for t in m.trafos if t.kind == "power"], "p_kw"))
            meas_dt.append(_sum(snap, [l.asset_id for l in m.loads if l.asset_id], "p_kw"))
            calc_ptr.append(None)
        meta_model = m

    # ---- choose which element series to ship (bounded payload)
    def pick(d: dict[str, list], ids: list[str]) -> dict[str, list]:
        return {i: d[i] for i in ids if i in d}

    m = meta_model
    ptr_ids = [t.id for t in m.trafos if t.kind == "power"] if m else []
    dt_by_peak = sorted((t for t in (m.trafos if m else []) if t.kind == "distribution"), key=lambda t: -(max((v for v in trafo_ld.get(t.id, []) if v is not None), default=0)))
    trafos_sel = ptr_ids + [t.id for t in dt_by_peak[:max_elements]]
    head = [b.id for b in (m.buses if m else []) if b.id.endswith(".HEAD")]
    sections = [t.lv_bus for t in (m.trafos if m else []) if t.kind == "power"]
    low = sorted((i for i in bus_vm if i not in head and i not in sections), key=lambda i: min((v for v in bus_vm[i] if v is not None), default=9))
    buses_sel = list(dict.fromkeys(sections + head[:max_elements] + low[:max_elements]))
    lines_sel = sorted(line_ld, key=lambda i: -(max((v for v in line_ld[i] if v is not None), default=0)))[:max_elements]
    n = len(stamps)
    for d in (bus_vm, trafo_ld, line_ld, src_p):
        for lst in d.values():
            while len(lst) < n:
                lst.append(None)
    fb = build_ref.fallbacks if build_ref else []
    return {
        "data_class": DATA_CLASS, "mode": mode, "scope": {"scope": scope, "scope_id": scope_id}, "step_min": step_s / 60.0,
        "timestamps": [s.isoformat() for s in stamps], "converged": converged, "errors": errors, "series": series,
        "bus_vm_pu": pick(bus_vm, buses_sel), "trafo_loading_pct": pick(trafo_ld, trafos_sel), "line_loading_pct": pick(line_ld, lines_sel),
        "source_p_mw": src_p if len(src_p) <= 60 else {k: v for k, v in list(src_p.items())[:60]},
        "measured": {"data_class": "measured", "ptr_lv_p_mw": [None if v is None else v / 1000.0 for v in meas_ptr],
                     "dt_p_mw": [None if v is None else v / 1000.0 for v in meas_dt],
                     "calculated_ptr_lv_p_mw": calc_ptr if mode == "measured" else None,
                     "note": "separate series from telemetry — never blended with the calculated values"},
        "element_names": {**{i: (build_ref.elements.get(f"bus:{i}") or {}).get("name", i) for i in buses_sel},
                          **{i: (build_ref.elements.get(f"trafo:{i}") or {}).get("name", i) for i in trafos_sel},
                          **{i: (build_ref.elements.get(f"line:{i}") or {}).get("name", i) for i in lines_sel}} if build_ref else {},
        "fallback_steps": fb_steps, "n_fallbacks_last_step": len(fb), "snapshot": build_ref.snapshot if build_ref else {},
        "limits": lim.to_dict(), "runtime_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def _sum(snap: dict[str, dict[str, Any]], ids: list[str], key: str) -> Optional[float]:
    vals = [snap[i][key] for i in ids if i in snap and snap[i].get(key) is not None]
    return sum(vals) if vals else None


def _collect(res: dict[str, Any], series: dict[str, list], k: int) -> None:
    s = res["summary"]
    pb = res["power_balance"]
    series["load_mw"].append(s["total_load_mw"])
    series["generation_mw"].append(s["total_generation_mw"])
    series["losses_mw"].append(s["losses_mw"])
    series["min_vm_pu"].append(s["min_vm_pu"])
    series["max_vm_pu"].append(s["max_vm_pu"])
    series["max_line_loading_pct"].append(s["max_line_loading_pct"])
    series["max_trafo_loading_pct"].append(s["max_trafo_loading_pct"])
    series["n_violations"].append(s["n_violations"])
    series["unserved_load_mw"].append(s["unserved_load_mw"])
    series["grid_import_mw"].append(sum(e["p_mw"] for e in res["ext_grid_results"]))
    series["der_mw"].append(sum(d["p_mw"] for d in res["der_results"]))
