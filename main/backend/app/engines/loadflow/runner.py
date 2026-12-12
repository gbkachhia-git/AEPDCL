"""AC load flow (pandapower) with results in the schema defined by docs/03_DATA_MODEL.md section 3."""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np
import pandapower as pp

from ..limits import DEFAULT_LIMITS, Limits, classify_loading, classify_voltage, voltage_direction
from ..network_model import NetworkModel
from .builder import BuiltNet, build_pandapower_net
from .tracing import trace_sources

# validation codes that make a calculation meaningless -> do not even call the solver
BLOCKING_CODES = {"duplicate_id", "unknown_bus", "unknown_element", "missing_slack", "self_loop", "bad_switch_type"}


@dataclass
class PFOptions:
    algorithm: str = "nr"
    max_iteration: int = 30
    tolerance_mva: float = 1e-8
    init: str = "auto"
    calculate_voltage_angles: bool = True
    enforce_q_lims: bool = False
    numba: bool = False
    trace_sources: bool = True
    retry_on_failure: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any]) -> "PFOptions":
        """Map app_settings (loadflow.default_algorithm / max_iter / tolerance_mva)."""
        kw: Dict[str, Any] = {}
        if settings.get("loadflow.default_algorithm"):
            kw["algorithm"] = str(settings["loadflow.default_algorithm"])
        if settings.get("loadflow.max_iter") is not None:
            kw["max_iteration"] = int(settings["loadflow.max_iter"])
        if settings.get("loadflow.tolerance_mva") is not None:
            kw["tolerance_mva"] = float(settings["loadflow.tolerance_mva"])
        return cls(**kw)


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else v


def _col(df, name: str) -> List[Optional[float]]:
    return [_f(v) for v in df[name].tolist()] if name in df else [None] * len(df)


def _solve(bt: BuiltNet, opts: PFOptions, init: Optional[str] = None) -> Dict[str, Any]:
    try:
        pp.runpp(bt.net, algorithm=opts.algorithm, max_iteration=opts.max_iteration, tolerance_mva=opts.tolerance_mva,
                 init=init or opts.init, calculate_voltage_angles=opts.calculate_voltage_angles,
                 enforce_q_lims=opts.enforce_q_lims, numba=opts.numba)
        it = None
        try:
            it = int(bt.net["_ppc"]["iterations"])
        except Exception:  # noqa: BLE001
            pass
        return {"converged": True, "iterations": it, "error": None}
    except pp.LoadflowNotConverged as e:
        return {"converged": False, "iterations": None, "error": f"Load flow did not converge: {e}"}
    except Exception as e:  # noqa: BLE001  (pandapower raises many types for ill-posed nets)
        return {"converged": False, "iterations": None, "error": f"{type(e).__name__}: {e}"}


def _failure(model: NetworkModel, opts: PFOptions, t0: float, errors: List[Dict[str, Any]], warnings: List[str],
             diagnostics: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "data_class": "calculated", "model_name": model.name, "converged": False, "iterations": None,
        "runtime_ms": (time.perf_counter() - t0) * 1000.0, "warnings": warnings, "errors": errors,
        "diagnostics": diagnostics, "options": opts.to_dict(),
        "bus_results": [], "line_results": [], "trafo_results": [], "load_results": [], "der_results": [],
        "source_contribution": [], "power_balance": None, "losses": None, "violations": [], "summary": None,
    }


def run_ac_powerflow(
    model: NetworkModel,
    options: Optional[PFOptions] = None,
    limits: Optional[Limits] = None,
    built: Optional[BuiltNet] = None,
) -> Dict[str, Any]:
    """
    Solve a balanced AC power flow for ``model`` and return a JSON-serialisable result dict.

    ``converged=False`` results carry ``errors`` + ``diagnostics`` (validation issues, un-supplied buses) instead of numbers.
    Passing ``built`` re-uses an already-built pandapower net (caller is responsible for keeping it in sync with ``model``).
    """
    t0 = time.perf_counter()
    opts = options or PFOptions()
    lim = limits or DEFAULT_LIMITS
    warnings: List[str] = []

    issues = model.validate()
    blocking = [i for i in issues if i.code in BLOCKING_CODES and i.level == "error"]
    for i in issues:
        if i not in blocking and i.level in ("error", "warning"):
            warnings.append(f"[{i.code}] {i.message}")
    if blocking:
        return _failure(model, opts, t0, [{"code": i.code, "message": i.message, "element": i.element_id} for i in blocking],
                        warnings, {"validation": [i.to_dict() for i in issues]})

    supplied = model.supplied_buses()
    if not supplied:
        return _failure(model, opts, t0, [{"code": "no_supplied_bus", "message": "no bus is connected to an in-service external grid"}],
                        warnings, {"validation": [i.to_dict() for i in issues]})

    bt = built or build_pandapower_net(model)
    warnings += bt.warnings

    sol = _solve(bt, opts)
    retry_info = None
    if not sol["converged"] and opts.retry_on_failure:
        for alg, init in (("nr", "dc"), ("iwamoto_nr", "flat"), ("bfsw", "flat")):
            o2 = PFOptions(**{**opts.to_dict(), "algorithm": alg, "max_iteration": max(opts.max_iteration, 100)})
            sol2 = _solve(bt, o2, init=init)
            if sol2["converged"]:
                warnings.append(f"converged only after fallback (algorithm={alg}, init={init})")
                retry_info = {"algorithm": alg, "init": init}
                sol = sol2
                break
    if not sol["converged"]:
        total_load = model.total_load_mw()
        cap = sum(t.sn_mva for t in model.trafos if t.in_service and t.kind == "power") or None
        diag = {"validation": [i.to_dict() for i in issues], "unsupplied_buses": sorted(model.unsupplied_buses()),
                "total_load_mw": total_load, "installed_power_trafo_mva": cap,
                "hint": "check for extreme loading / voltage collapse, wrong transformer ratios, or missing slack"}
        return _failure(model, opts, t0, [{"code": "not_converged", "message": sol["error"]}], warnings, diag)

    res = extract_results(bt, lim, opts)
    res["iterations"] = sol["iterations"]
    res["retry"] = retry_info
    res["warnings"] = warnings + res["warnings"]
    res["runtime_ms"] = (time.perf_counter() - t0) * 1000.0
    return res


# --------------------------------------------------------------------------- extraction
def extract_results(bt: BuiltNet, lim: Limits, opts: PFOptions) -> Dict[str, Any]:
    net, model = bt.net, bt.model
    warnings: List[str] = []

    # ---- buses
    rb = net.res_bus
    vm, va, pbus, qbus = _col(rb, "vm_pu"), _col(rb, "va_degree"), _col(rb, "p_mw"), _col(rb, "q_mvar")
    bus_results: List[Dict[str, Any]] = []
    status_by_bus: Dict[str, str] = {}
    for b in model.buses:
        i = bt.bus_idx[b.id]
        if not b.in_service:
            st = "out_of_service"
        elif vm[i] is None:
            st = "de_energized"
        else:
            st = "energized"
        status_by_bus[b.id] = st
        v = vm[i]
        bus_results.append({
            "bus": b.id, "name": b.name or b.id, "asset_id": b.asset_id, "vn_kv": b.vn_kv, "kind": b.kind,
            "vm_pu": v, "va_deg": va[i], "vm_kv": (v * b.vn_kv) if v is not None else None,
            "p_mw": pbus[i], "q_mvar": qbus[i], "status": st,
            "level": classify_voltage(v, lim) if st == "energized" else st, "proposed": b.proposed,
            "substation_id": b.substation_id,
        })
    n_unsupplied = sum(1 for s in status_by_bus.values() if s == "de_energized")
    if n_unsupplied:
        warnings.append(f"{n_unsupplied} bus(es) de-energised (no path to a source)")

    # ---- lines
    rl = net.res_line
    cols = {c: _col(rl, c) for c in ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar", "pl_mw", "ql_mvar", "i_ka",
                                      "i_from_ka", "i_to_ka", "loading_percent", "vm_from_pu", "vm_to_pu")}
    open_ends = model._open_line_ends()
    line_results: List[Dict[str, Any]] = []
    for ln in model.lines:
        i = bt.line_idx[ln.id]
        loading = cols["loading_percent"][i]
        if not ln.in_service:
            st = "out_of_service"
        elif cols["i_ka"][i] is None:
            st = "de_energized"
        else:
            st = "energized"
        line_results.append({
            "line": ln.id, "asset_id": ln.asset_id, "feeder_id": ln.feeder_id, "from_bus": ln.from_bus, "to_bus": ln.to_bus,
            "p_from_mw": cols["p_from_mw"][i], "q_from_mvar": cols["q_from_mvar"][i],
            "p_to_mw": cols["p_to_mw"][i], "q_to_mvar": cols["q_to_mvar"][i],
            "pl_mw": cols["pl_mw"][i], "ql_mvar": cols["ql_mvar"][i], "i_ka": cols["i_ka"][i],
            "i_from_ka": cols["i_from_ka"][i], "i_to_ka": cols["i_to_ka"][i],
            "loading_percent": loading, "vm_from_pu": cols["vm_from_pu"][i], "vm_to_pu": cols["vm_to_pu"][i],
            "status": st, "level": classify_loading(loading, lim) if st == "energized" else st,
            "open_ends": sorted(open_ends.get(ln.id, [])), "length_km": ln.length_km, "proposed": ln.proposed,
        })

    # ---- transformers
    rt = net.res_trafo
    tc = {c: _col(rt, c) for c in ("p_hv_mw", "q_hv_mvar", "p_lv_mw", "q_lv_mvar", "pl_mw", "ql_mvar", "i_hv_ka", "i_lv_ka",
                                    "loading_percent")}
    trafo_results: List[Dict[str, Any]] = []
    for t in model.trafos:
        i = bt.trafo_idx[t.id]
        loading = tc["loading_percent"][i]
        if not t.in_service:
            st = "out_of_service"
        elif tc["i_hv_ka"][i] is None:
            st = "de_energized"
        else:
            st = "energized"
        trafo_results.append({
            "trafo": t.id, "asset_id": t.asset_id, "kind": t.kind, "feeder_id": t.feeder_id, "hv_bus": t.hv_bus, "lv_bus": t.lv_bus,
            "sn_mva": t.sn_mva, "tap_pos": t.tap_pos,
            "p_hv_mw": tc["p_hv_mw"][i], "q_hv_mvar": tc["q_hv_mvar"][i], "p_lv_mw": tc["p_lv_mw"][i], "q_lv_mvar": tc["q_lv_mvar"][i],
            "pl_mw": tc["pl_mw"][i], "ql_mvar": tc["ql_mvar"][i], "i_hv_ka": tc["i_hv_ka"][i], "i_lv_ka": tc["i_lv_ka"][i],
            "loading_percent": loading, "status": st, "level": classify_loading(loading, lim) if st == "energized" else st,
            "proposed": t.proposed,
        })

    # ---- loads / ders / ext grids / shunts
    rload = net.res_load
    lp, lq = _col(rload, "p_mw"), _col(rload, "q_mvar")
    load_results: List[Dict[str, Any]] = []
    for l in model.loads:
        i = bt.load_idx[l.id]
        served = l.in_service and status_by_bus[l.bus] == "energized" and lp[i] is not None
        load_results.append({"load": l.id, "asset_id": l.asset_id, "bus": l.bus, "feeder_id": l.feeder_id,
                             "p_mw": lp[i] if served else 0.0, "q_mvar": lq[i] if served else 0.0, "served": bool(served),
                             "requested_p_mw": l.p_mw * l.scaling if l.in_service else 0.0, "proposed": l.proposed})
    sp, sq = (_col(net.res_sgen, "p_mw"), _col(net.res_sgen, "q_mvar")) if len(net.sgen) else ([], [])
    der_results = []
    for d in model.ders:
        i = bt.der_idx.get(d.id)
        ok = i is not None and d.in_service and status_by_bus[d.bus] == "energized" and sp[i] is not None
        der_results.append({"der": d.id, "asset_id": d.asset_id, "kind": d.kind, "bus": d.bus, "p_mw": sp[i] if ok else 0.0,
                            "q_mvar": sq[i] if ok else 0.0, "in_service": bool(ok), "proposed": d.proposed})
    ep, eq = _col(net.res_ext_grid, "p_mw"), _col(net.res_ext_grid, "q_mvar")
    ext_results = []
    for e in model.ext_grids:
        i = bt.ext_idx[e.id]
        ext_results.append({"ext_grid": e.id, "bus": e.bus, "asset_id": e.asset_id, "p_mw": ep[i] or 0.0, "q_mvar": eq[i] or 0.0,
                            "energized": e.in_service and status_by_bus.get(e.bus) == "energized"})
    shunt_results = []
    if len(net.shunt):
        shq = _col(net.res_shunt, "q_mvar")
        for s in model.shunts:
            i = bt.shunt_idx[s.id]
            # load convention: negative q = injection; report capacitive injection as positive
            shunt_results.append({"shunt": s.id, "bus": s.bus, "q_inj_mvar": (-shq[i]) if shq[i] is not None else 0.0})

    # ---- balance
    gen_mw = sum(e["p_mw"] for e in ext_results) + sum(d["p_mw"] for d in der_results)
    gen_mvar = sum(e["q_mvar"] for e in ext_results) + sum(d["q_mvar"] for d in der_results) + sum(s["q_inj_mvar"] for s in shunt_results)
    load_mw = sum(l["p_mw"] for l in load_results)
    load_mvar = sum(l["q_mvar"] for l in load_results)
    loss_mw = sum(x["pl_mw"] or 0.0 for x in line_results) + sum(x["pl_mw"] or 0.0 for x in trafo_results)
    loss_mvar = sum(x["ql_mvar"] or 0.0 for x in line_results) + sum(x["ql_mvar"] or 0.0 for x in trafo_results)
    unserved = sum(l["requested_p_mw"] for l in load_results if not l["served"])
    power_balance = {
        "generation_mw": gen_mw, "load_mw": load_mw, "losses_mw": loss_mw, "mismatch_mw": gen_mw - load_mw - loss_mw,
        "generation_mvar": gen_mvar, "load_mvar": load_mvar, "losses_mvar": loss_mvar,
        "mismatch_mvar": gen_mvar - load_mvar - loss_mvar, "unserved_load_mw": unserved,
        "loss_pct_of_generation": (100.0 * loss_mw / gen_mw) if gen_mw > 1e-9 else None,
    }

    # ---- losses by feeder / trafo
    by_f: Dict[str, Dict[str, float]] = {}
    for x in line_results:
        if x["feeder_id"] and x["pl_mw"] is not None:
            d = by_f.setdefault(x["feeder_id"], {"line_p_mw": 0.0, "trafo_p_mw": 0.0, "q_mvar": 0.0, "load_mw": 0.0})
            d["line_p_mw"] += x["pl_mw"]
            d["q_mvar"] += x["ql_mvar"] or 0.0
    for x in trafo_results:
        if x["feeder_id"] and x["pl_mw"] is not None:
            d = by_f.setdefault(x["feeder_id"], {"line_p_mw": 0.0, "trafo_p_mw": 0.0, "q_mvar": 0.0, "load_mw": 0.0})
            d["trafo_p_mw"] += x["pl_mw"]
            d["q_mvar"] += x["ql_mvar"] or 0.0
    for l in load_results:
        if l["feeder_id"] and l["feeder_id"] in by_f:
            by_f[l["feeder_id"]]["load_mw"] += l["p_mw"]
    losses = {
        "total_p_mw": loss_mw, "total_q_mvar": loss_mvar,
        "by_feeder": sorted(({"feeder_id": k, "p_mw": v["line_p_mw"] + v["trafo_p_mw"], "q_mvar": v["q_mvar"],
                              "line_p_mw": v["line_p_mw"], "trafo_p_mw": v["trafo_p_mw"], "load_mw": v["load_mw"],
                              "loss_pct": (100.0 * (v["line_p_mw"] + v["trafo_p_mw"]) / (v["load_mw"] + v["line_p_mw"] + v["trafo_p_mw"]))
                              if (v["load_mw"] + v["line_p_mw"] + v["trafo_p_mw"]) > 1e-9 else None}
                             for k, v in by_f.items()), key=lambda d: -d["p_mw"]),
        "by_trafo": sorted(({"trafo": x["trafo"], "kind": x["kind"], "p_mw": x["pl_mw"] or 0.0, "q_mvar": x["ql_mvar"] or 0.0,
                             "loading_percent": x["loading_percent"]} for x in trafo_results if x["status"] == "energized"),
                           key=lambda d: -d["p_mw"]),
    }

    # ---- source-wise contribution
    sources = [{"id": e["ext_grid"], "kind": "grid", "bus": e["bus"], "p_mw": e["p_mw"]} for e in ext_results if e["energized"]]
    sources += [{"id": d["der"], "kind": d["kind"], "bus": d["bus"], "p_mw": d["p_mw"]} for d in der_results if d["in_service"]]
    tracing: Dict[str, Any] = {"load_attribution": [], "branch_attribution": [], "bus_source_shares": {}, "per_source": []}
    if opts.trace_sources:
        energized = [b["bus"] for b in bus_results if b["status"] == "energized"]
        branches = []
        for x in line_results:
            if x["status"] == "energized" and x["p_from_mw"] is not None:
                branches.append({"id": x["line"], "kind": "line", "from_bus": x["from_bus"], "to_bus": x["to_bus"],
                                 "p_from_mw": x["p_from_mw"], "p_to_mw": x["p_to_mw"], "asset_id": x["asset_id"]})
        for x in trafo_results:
            if x["status"] == "energized" and x["p_hv_mw"] is not None:
                branches.append({"id": x["trafo"], "kind": "trafo", "from_bus": x["hv_bus"], "to_bus": x["lv_bus"],
                                 "p_from_mw": x["p_hv_mw"], "p_to_mw": x["p_lv_mw"], "asset_id": x["asset_id"]})
        traced_loads = [{"id": l["load"], "asset_id": l["asset_id"], "bus": l["bus"], "p_mw": l["p_mw"]}
                        for l in load_results if l["served"]]
        tracing = trace_sources(energized, branches, traced_loads, sources)
    per = {p["source"]: p for p in tracing["per_source"]}
    pos_gen = sum(s["p_mw"] for s in sources if s["p_mw"] > 0)
    source_contribution = []
    for e in ext_results:
        p = per.get(e["ext_grid"], {})
        source_contribution.append({"source": e["ext_grid"], "kind": "grid", "asset_id": e["asset_id"], "p_mw": e["p_mw"],
                                    "q_mvar": e["q_mvar"], "share_pct": (100.0 * e["p_mw"] / pos_gen) if pos_gen > 1e-9 and e["p_mw"] > 0 else 0.0,
                                    "served_load_mw": p.get("served_load_mw"), "loss_mw": p.get("attributed_loss_mw")})
    for d in der_results:
        p = per.get(d["der"], {})
        source_contribution.append({"source": d["der"], "kind": d["kind"], "asset_id": d["asset_id"], "p_mw": d["p_mw"],
                                    "q_mvar": d["q_mvar"], "share_pct": (100.0 * d["p_mw"] / pos_gen) if pos_gen > 1e-9 and d["p_mw"] > 0 else 0.0,
                                    "served_load_mw": p.get("served_load_mw"), "loss_mw": p.get("attributed_loss_mw")})

    # ---- violations
    violations: List[Dict[str, Any]] = []
    for b in bus_results:
        if b["status"] == "energized" and b["level"] != "normal":
            direction = voltage_direction(b["vm_pu"], lim)
            limit = (lim.voltage_normal_low if direction == "low" else lim.voltage_normal_high)
            violations.append({"element": b["bus"], "element_kind": "bus", "asset_id": b["asset_id"],
                               "type": "undervoltage" if direction == "low" else "overvoltage",
                               "value": b["vm_pu"], "limit": limit, "level": b["level"], "unit": "pu"})
    for kind, rows, key in (("line", line_results, "line"), ("trafo", trafo_results, "trafo")):
        for x in rows:
            if x["status"] == "energized" and x["level"] in ("warning", "high", "critical"):
                violations.append({"element": x[key], "element_kind": kind, "asset_id": x["asset_id"],
                                   "type": "overload" if x["level"] == "critical" else "high_loading",
                                   "value": x["loading_percent"],
                                   "limit": lim.loading_high_max if x["level"] == "critical" else (lim.loading_normal_max if x["level"] == "warning" else lim.loading_warning_max),
                                   "level": x["level"], "unit": "%"})
    for l in load_results:
        if not l["served"] and l["requested_p_mw"] > 0:
            violations.append({"element": l["load"], "element_kind": "load", "asset_id": l["asset_id"], "type": "unserved_load",
                               "value": l["requested_p_mw"], "limit": 0.0, "level": "critical", "unit": "MW"})
    violations.sort(key=lambda v: ({"critical": 0, "high": 1, "warning": 2}.get(v["level"], 3)))

    # ---- summary
    ev = [b["vm_pu"] for b in bus_results if b["status"] == "energized" and b["vm_pu"] is not None]
    lv_loading = [x["loading_percent"] for x in line_results if x["status"] == "energized" and x["loading_percent"] is not None]
    tv_loading = [x["loading_percent"] for x in trafo_results if x["status"] == "energized" and x["loading_percent"] is not None]
    summary = {
        "n_buses": len(bus_results), "n_energized_buses": len(ev), "n_de_energized_buses": n_unsupplied,
        "n_lines": len(line_results), "n_trafos": len(trafo_results),
        "total_load_mw": load_mw, "total_load_mvar": load_mvar, "total_generation_mw": gen_mw, "losses_mw": loss_mw,
        "losses_mvar": loss_mvar, "unserved_load_mw": unserved,
        "min_vm_pu": min(ev) if ev else None, "max_vm_pu": max(ev) if ev else None,
        "avg_vm_pu": (sum(ev) / len(ev)) if ev else None,
        "max_line_loading_pct": max(lv_loading) if lv_loading else None,
        "max_trafo_loading_pct": max(tv_loading) if tv_loading else None,
        "n_violations": len(violations), "n_critical": sum(1 for v in violations if v["level"] == "critical"),
    }

    return {
        "data_class": "calculated", "model_name": model.name, "converged": True, "iterations": None, "runtime_ms": None,
        "warnings": warnings, "errors": [], "options": opts.to_dict(), "limits": lim.to_dict(),
        "summary": summary, "bus_results": bus_results, "line_results": line_results, "trafo_results": trafo_results,
        "load_results": load_results, "der_results": der_results, "ext_grid_results": ext_results, "shunt_results": shunt_results,
        "source_contribution": source_contribution, "power_balance": power_balance, "losses": losses, "violations": violations,
        "load_attribution": tracing["load_attribution"], "branch_attribution": tracing["branch_attribution"],
        "bus_source_shares": tracing["bus_source_shares"], "source_tracing": tracing["per_source"],
    }


# --------------------------------------------------------------------------- time series
def run_timeseries(
    model: NetworkModel,
    timestamps: Sequence[Any],
    *,
    load_scale: Optional[Sequence[float]] = None,
    load_vectors: Optional[Mapping[str, Sequence[float]]] = None,
    load_q_vectors: Optional[Mapping[str, Sequence[float]]] = None,
    der_vectors: Optional[Mapping[str, Sequence[float]]] = None,
    der_q_vectors: Optional[Mapping[str, Sequence[float]]] = None,
    options: Optional[PFOptions] = None,
    limits: Optional[Limits] = None,
    bus_ids: Optional[Sequence[str]] = None,
    line_ids: Optional[Sequence[str]] = None,
    trafo_ids: Optional[Sequence[str]] = None,
    warm_start: bool = True,
) -> Dict[str, Any]:
    """
    Run a sequence of snapshots re-using one pandapower net.

    * ``load_scale``   : global multiplier per step applied to every load's model P/Q (len == len(timestamps))
    * ``load_vectors`` : {load_id: [p_mw per step]}; reactive power follows the model's Q/P ratio unless ``load_q_vectors`` given
    * ``der_vectors``  : {der_id: [p_mw per step]} (q unchanged unless ``der_q_vectors``)
    Returns compact series (time-series plots) + per-step summaries and violation counts.
    """
    t0 = time.perf_counter()
    opts = options or PFOptions()
    lim = limits or DEFAULT_LIMITS
    T = len(timestamps)
    for name, vec in list((load_vectors or {}).items()) + list((der_vectors or {}).items()) + list((load_q_vectors or {}).items()) + list((der_q_vectors or {}).items()):
        if len(vec) != T:
            raise ValueError(f"vector for '{name}' has length {len(vec)} but there are {T} timestamps")
    if load_scale is not None and len(load_scale) != T:
        raise ValueError("load_scale length must equal number of timestamps")

    bt = build_pandapower_net(model)
    net = bt.net
    base_p = {l.id: l.p_mw for l in model.loads}
    base_q = {l.id: l.q_mvar for l in model.loads}
    bus_sel = list(bus_ids) if bus_ids is not None else [b.id for b in model.buses]
    line_sel = list(line_ids) if line_ids is not None else [l.id for l in model.lines]
    trafo_sel = list(trafo_ids) if trafo_ids is not None else [t.id for t in model.trafos]

    series: Dict[str, Any] = {
        "losses_mw": [], "load_mw": [], "generation_mw": [], "min_vm_pu": [], "max_vm_pu": [], "max_line_loading_pct": [],
        "max_trafo_loading_pct": [], "n_violations": [], "unserved_load_mw": [],
        "bus_vm_pu": {b: [] for b in bus_sel}, "line_loading_pct": {l: [] for l in line_sel},
        "line_p_from_mw": {l: [] for l in line_sel}, "trafo_loading_pct": {t: [] for t in trafo_sel},
        "source_p_mw": {s: [] for s in [e.id for e in model.ext_grids] + [d.id for d in model.ders]},
    }
    converged: List[bool] = []
    errors: List[Optional[str]] = []
    prev_ok = False
    for k in range(T):
        for l in model.loads:
            i = bt.load_idx[l.id]
            p = base_p[l.id]
            q = base_q[l.id]
            if load_scale is not None:
                p, q = p * load_scale[k], q * load_scale[k]
            if load_vectors and l.id in load_vectors:
                # absolute P vector overrides the global scale; Q follows the model's Q/P ratio
                newp = load_vectors[l.id][k]
                q = base_q[l.id] * (newp / base_p[l.id]) if abs(base_p[l.id]) > 1e-12 else 0.0
                p = newp
            if load_q_vectors and l.id in load_q_vectors:
                q = load_q_vectors[l.id][k]
            net.load.at[i, "p_mw"] = p
            net.load.at[i, "q_mvar"] = q
        for d in model.ders:
            i = bt.der_idx[d.id]
            net.sgen.at[i, "p_mw"] = der_vectors[d.id][k] if der_vectors and d.id in der_vectors else d.p_mw
            net.sgen.at[i, "q_mvar"] = der_q_vectors[d.id][k] if der_q_vectors and d.id in der_q_vectors else d.q_mvar
        init = "results" if (warm_start and prev_ok) else opts.init
        sol = _solve(bt, opts, init=init)
        if not sol["converged"] and init == "results":
            sol = _solve(bt, opts, init="auto")
        converged.append(bool(sol["converged"]))
        errors.append(sol["error"])
        prev_ok = bool(sol["converged"])
        if not sol["converged"]:
            for key in ("losses_mw", "load_mw", "generation_mw", "min_vm_pu", "max_vm_pu", "max_line_loading_pct",
                        "max_trafo_loading_pct", "n_violations", "unserved_load_mw"):
                series[key].append(None)
            for b in bus_sel:
                series["bus_vm_pu"][b].append(None)
            for l in line_sel:
                series["line_loading_pct"][l].append(None)
                series["line_p_from_mw"][l].append(None)
            for t in trafo_sel:
                series["trafo_loading_pct"][t].append(None)
            for s in series["source_p_mw"]:
                series["source_p_mw"][s].append(None)
            continue
        vm = net.res_bus["vm_pu"]
        v_all = vm.dropna()
        ll = net.res_line["loading_percent"].dropna()
        tl = net.res_trafo["loading_percent"].dropna()
        gen = float(net.res_ext_grid["p_mw"].fillna(0).sum()) + (float(net.res_sgen["p_mw"].fillna(0).sum()) if len(net.sgen) else 0.0)
        loadp = float(net.res_load["p_mw"].fillna(0).sum())
        loss = float(net.res_line["pl_mw"].fillna(0).sum()) + float(net.res_trafo["pl_mw"].fillna(0).sum())
        nviol = int(((v_all < lim.voltage_normal_low) | (v_all > lim.voltage_normal_high)).sum() + (ll >= lim.loading_normal_max).sum()
                    + (tl >= lim.loading_normal_max).sum())
        series["losses_mw"].append(loss)
        series["load_mw"].append(loadp)
        series["generation_mw"].append(gen)
        series["min_vm_pu"].append(_f(v_all.min()) if len(v_all) else None)
        series["max_vm_pu"].append(_f(v_all.max()) if len(v_all) else None)
        series["max_line_loading_pct"].append(_f(ll.max()) if len(ll) else None)
        series["max_trafo_loading_pct"].append(_f(tl.max()) if len(tl) else None)
        series["n_violations"].append(nviol)
        series["unserved_load_mw"].append(float(sum(
            (net.load.at[bt.load_idx[l.id], "p_mw"] * net.load.at[bt.load_idx[l.id], "scaling"])
            for l in model.loads if l.in_service and (net.res_load.at[bt.load_idx[l.id], "p_mw"] != net.res_load.at[bt.load_idx[l.id], "p_mw"]))))
        for b in bus_sel:
            series["bus_vm_pu"][b].append(_f(vm.at[bt.bus_idx[b]]))
        for l in line_sel:
            series["line_loading_pct"][l].append(_f(net.res_line.at[bt.line_idx[l], "loading_percent"]))
            series["line_p_from_mw"][l].append(_f(net.res_line.at[bt.line_idx[l], "p_from_mw"]))
        for t in trafo_sel:
            series["trafo_loading_pct"][t].append(_f(net.res_trafo.at[bt.trafo_idx[t], "loading_percent"]))
        for e in model.ext_grids:
            series["source_p_mw"][e.id].append(_f(net.res_ext_grid.at[bt.ext_idx[e.id], "p_mw"]))
        for d in model.ders:
            series["source_p_mw"][d.id].append(_f(net.res_sgen.at[bt.der_idx[d.id], "p_mw"]))

    ts_out = [t.isoformat() if hasattr(t, "isoformat") else t for t in timestamps]
    return {
        "data_class": "calculated", "model_name": model.name, "timestamps": ts_out, "converged": converged,
        "all_converged": all(converged), "errors": errors, "series": series,
        "runtime_ms": (time.perf_counter() - t0) * 1000.0, "steps": T, "options": opts.to_dict(),
    }
