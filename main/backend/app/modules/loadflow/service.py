"""Load-flow service layer (GRID-LF) — the stable Python API used by the REST routers *and* by the AI agents.

Everything returned here is ``data_class = "calculated"``: results of a real AC power flow (pandapower, via
``app.engines.loadflow``) on a network model built from the asset registry + a telemetry snapshot. It is never measured
telemetry; :func:`app.modules.loadflow.validation.validate_vs_measured` compares the two honestly.

Public functions (agents):
    run_load_flow(db, scope=, scope_id=, ts=, mods=, options=, limits=, build_options=)  -> LfRun
    save_run(db, run, name=, ...)                                                          -> LfStudy
    load_study(db, study_id)                                                               -> LfRun (re-hydrated, no DB re-read of the network)
    overlay_for(run)                                                                       -> {asset_id: {level, color, loading_pct, vm_pu, ...}}
    compare_studies(db, study_ids)                                                         -> consolidated comparison
    feeder_profile(run, feeder_id)                                                         -> voltage profile along a feeder
    restoration_options(db, feeder_id, ts=)       overload_relief_options(db, trafo_id, ts=)
    voltage_improvement_options(db, scope=, scope_id=, ts=)
"""
from __future__ import annotations

import copy
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.engines import whatif as wi
from app.engines.limits import Limits
from app.engines.loadflow import PFOptions, compare_cases, feeder_path, run_ac_powerflow, voltage_profile
from app.engines.network_model import NetworkModel

from .model_builder import BuildOptions, BuildResult, build_model, limits_from_settings
from .models import LfResult, LfStudy

DATA_CLASS = "calculated"
PF_SETTING_KEYS = ("loadflow.default_algorithm", "loadflow.max_iter", "loadflow.tolerance_mva")


class LfError(ValueError):
    """Bad request for the load-flow service (unknown scope, bad modification, ...)."""


# =============================================================================================== run object
@dataclass
class LfRun:
    """One solved case. ``result`` is the engine result; ``model`` the NetworkModel that was solved."""
    model: NetworkModel
    result: dict[str, Any]
    limits: Limits
    options: PFOptions
    scope: dict[str, Any]
    snapshot: dict[str, Any]
    fallbacks: list[dict[str, str]]
    assumptions: list[str]
    warnings: list[str]
    elements: dict[str, dict[str, Any]]
    focus: dict[str, list[str]]
    mods: list[dict[str, Any]] = field(default_factory=list)
    diff: list[dict[str, Any]] = field(default_factory=list)
    proposed: dict[str, list[str]] = field(default_factory=dict)
    timings_ms: dict[str, float] = field(default_factory=dict)
    study_id: Optional[str] = None

    @property
    def converged(self) -> bool:
        return bool(self.result.get("converged"))

    def build_info(self) -> dict[str, Any]:
        return {"scope": self.scope, "snapshot": self.snapshot, "fallbacks": self.fallbacks, "assumptions": self.assumptions,
                "warnings": self.warnings, "timings_ms": self.timings_ms, "mods": self.mods, "diff": self.diff, "proposed": self.proposed}


def parse_ts(v: Any) -> Optional[datetime]:
    if v in (None, "", "latest"):
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def pf_options_from_settings(override: Optional[dict[str, Any]] = None) -> PFOptions:
    from app.core import settings_service as ss

    o = PFOptions.from_settings({k: ss.get_setting(k) for k in PF_SETTING_KEYS})
    for k, v in (override or {}).items():
        if hasattr(o, k) and v is not None:
            setattr(o, k, v)
    return o


def limits_with_override(override: Optional[dict[str, Any]] = None) -> Limits:
    lim = limits_from_settings()
    for k, v in (override or {}).items():
        if hasattr(lim, k) and v is not None and k != "colours":
            setattr(lim, k, float(v))
    return lim


# =============================================================================================== run
def run_load_flow(db: Session, *, scope: str = "network", scope_id: Optional[str] = None, ts: Any = None,
                  mods: Optional[list[dict[str, Any]]] = None, options: Optional[dict[str, Any]] = None,
                  limits: Optional[dict[str, Any]] = None, build_options: Optional[dict[str, Any]] = None,
                  model: Optional[NetworkModel] = None, built: Optional[BuildResult] = None) -> LfRun:
    """Build the model for ``scope`` at ``ts`` (None = latest telemetry), optionally apply what-if ``mods`` to a COPY, solve.

    Pass ``built`` (a :class:`BuildResult`) to reuse an already built base model (what-if baseline + scenario share one build).
    """
    t0 = time.perf_counter()
    bo = BuildOptions(scope=scope, scope_id=scope_id, ts=parse_ts(ts), **{k: v for k, v in (build_options or {}).items() if k in BuildOptions.__dataclass_fields__ and k not in ("scope", "scope_id", "ts")})
    if scope not in ("network", "substation", "feeder"):
        raise LfError("scope must be network | substation | feeder")
    if scope != "network" and not scope_id:
        raise LfError(f"scope_id is required for scope '{scope}'")
    try:
        b = built or build_model(db, bo)
    except ValueError as e:  # unknown substation/feeder
        raise LfError(str(e)) from e
    t1 = time.perf_counter()
    solve_model = model or b.model
    diff: list[dict[str, Any]] = []
    proposed: dict[str, list[str]] = {}
    warns = list(b.warnings)
    if mods:
        try:
            out = wi.apply_modifications(solve_model, mods)
        except wi.WhatIfError as e:
            raise LfError(f"invalid modification: {e}") from e
        solve_model, diff, proposed = out.model, out.diff, out.proposed
        warns += out.warnings
    lim = limits_with_override(limits)
    opts = pf_options_from_settings(options)
    res = run_ac_powerflow(solve_model, opts, lim)
    t2 = time.perf_counter()
    res["data_class"] = DATA_CLASS
    run = LfRun(model=solve_model, result=res, limits=lim, options=opts, scope=b.scope, snapshot=b.snapshot, fallbacks=b.fallbacks,
                assumptions=b.assumptions, warnings=warns, elements=b.elements, focus=b.focus, mods=list(mods or []), diff=diff,
                proposed=proposed, timings_ms={"build": round((t1 - t0) * 1000, 1), "solve": round((t2 - t1) * 1000, 1),
                                               "total": round((t2 - t0) * 1000, 1)})
    return run


# =============================================================================================== persistence
def _json_safe(o: Any) -> Any:
    import json

    return json.loads(json.dumps(o, default=str))


def save_run(db: Session, run: LfRun, *, name: str, description: Optional[str] = None, kind: str = "snapshot",
             created_by: Optional[str] = None, baseline: bool = False, parent_study_id: Optional[str] = None,
             saved: bool = True) -> LfStudy:
    """Persist a run (result + exact model) as a study. ``saved=False`` keeps a transient run for overlays only."""
    sid = uuid.uuid4().hex[:12]
    res = run.result
    summary = dict(res.get("summary") or {})
    summary.update({"losses_pct": (res.get("power_balance") or {}).get("loss_pct_of_generation"),
                    "mismatch_mw": (res.get("power_balance") or {}).get("mismatch_mw"),
                    "n_fallbacks": len(run.fallbacks), "n_mods": len(run.mods)})
    st = LfStudy(study_id=sid, name=name[:160], description=description, kind=kind, scope=run.scope.get("scope", "network"),
                 scope_id=run.scope.get("scope_id"), snapshot_ts=parse_ts(run.snapshot.get("requested_ts")),
                 status="ok" if run.converged else "failed", converged=run.converged, is_baseline=baseline, saved=saved,
                 parent_study_id=parent_study_id, options=run.options.to_dict(), limits=run.limits.to_dict(), summary=_json_safe(summary),
                 mods=_json_safe(run.mods) if run.mods else None, runtime_ms=run.timings_ms.get("total"), created_by=created_by)
    db.add(st)
    db.flush()
    payload = _json_safe(res)
    db.add(LfResult(study_pk=st.id, result=payload, model=_json_safe(run.model.to_dict()), elements=_json_safe(run.elements),
                    focus=_json_safe(run.focus), build_info=_json_safe(run.build_info()), n_bytes=len(str(payload))))
    if baseline:  # one baseline per scope
        db.execute(LfStudy.__table__.update().where(LfStudy.scope == st.scope, LfStudy.scope_id == st.scope_id,
                                                    LfStudy.id != st.id, LfStudy.kind == kind).values(is_baseline=False))
    db.commit()
    run.study_id = sid
    return st


def study_out(st: LfStudy) -> dict[str, Any]:
    return {"study_id": st.study_id, "name": st.name, "description": st.description, "kind": st.kind, "scope": st.scope,
            "scope_id": st.scope_id, "snapshot_ts": st.snapshot_ts, "status": st.status, "converged": st.converged,
            "is_baseline": st.is_baseline, "parent_study_id": st.parent_study_id, "summary": st.summary, "mods": st.mods,
            "runtime_ms": st.runtime_ms, "created_by": st.created_by, "created_at": st.created_at, "data_class": DATA_CLASS}


def get_study_row(db: Session, study_id: str) -> LfStudy:
    st = db.scalar(select(LfStudy).where(LfStudy.study_id == study_id))
    if st is None:
        raise LookupError(f"study '{study_id}' not found")
    return st


def load_study(db: Session, study_id: str) -> LfRun:
    """Re-hydrate a stored run (network model + results exactly as solved at the time)."""
    st = get_study_row(db, study_id)
    r = db.scalar(select(LfResult).where(LfResult.study_pk == st.id))
    if r is None:
        raise LookupError(f"study '{study_id}' has no stored result")
    bi = r.build_info or {}
    lim_d = st.limits or {}
    lim = Limits(**{k: v for k, v in lim_d.items() if k in Limits.__dataclass_fields__})
    opts = PFOptions(**{k: v for k, v in (st.options or {}).items() if k in PFOptions.__dataclass_fields__})
    return LfRun(model=NetworkModel.from_dict(r.model) if r.model else NetworkModel(), result=r.result, limits=lim, options=opts,
                 scope=bi.get("scope") or {"scope": st.scope, "scope_id": st.scope_id}, snapshot=bi.get("snapshot") or {},
                 fallbacks=bi.get("fallbacks") or [], assumptions=bi.get("assumptions") or [], warnings=bi.get("warnings") or [],
                 elements=r.elements or {}, focus=r.focus or {}, mods=bi.get("mods") or [], diff=bi.get("diff") or [],
                 proposed=bi.get("proposed") or {}, timings_ms=bi.get("timings_ms") or {}, study_id=st.study_id)


def list_studies(db: Session, *, kind: Optional[str] = None, scope: Optional[str] = None, scope_id: Optional[str] = None,
                 saved_only: bool = True, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    q = select(LfStudy)
    if saved_only:
        q = q.where(LfStudy.saved.is_(True))
    if kind:
        q = q.where(LfStudy.kind.in_(kind.split(",")))
    if scope:
        q = q.where(LfStudy.scope == scope)
    if scope_id:
        q = q.where(LfStudy.scope_id == scope_id)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(LfStudy.created_at.desc()).limit(limit).offset(offset)).all()
    return [study_out(r) for r in rows], total


def delete_study(db: Session, study_id: str) -> None:
    st = get_study_row(db, study_id)
    db.execute(delete(LfResult).where(LfResult.study_pk == st.id))
    db.delete(st)
    db.commit()


def purge_transient(db: Session, older_than_minutes: int = 60) -> int:
    """Drop un-saved (overlay) runs older than N minutes."""
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes)
    ids = db.scalars(select(LfStudy.id).where(LfStudy.saved.is_(False), LfStudy.created_at < cutoff)).all()
    if ids:
        db.execute(delete(LfResult).where(LfResult.study_pk.in_(ids)))
        db.execute(delete(LfStudy).where(LfStudy.id.in_(ids)))
        db.commit()
    return len(ids)


# =============================================================================================== views
def result_view(run: LfRun, *, include_tracing: bool = False) -> dict[str, Any]:
    """API view of a run: engine result + ``in_focus`` flags + build info. Heavy tracing tables are opt-in."""
    res = dict(run.result)
    foc = {k: set(v) for k, v in (run.focus or {}).items()}

    def mark(rows: list[dict[str, Any]], key: str, kind: str) -> list[dict[str, Any]]:
        f = foc.get(kind)
        return [{**r, "in_focus": (r.get(key) in f) if f else True} for r in rows or []]

    for rows_key, key, kind in (("bus_results", "bus", "bus"), ("line_results", "line", "line"), ("trafo_results", "trafo", "trafo"),
                                ("load_results", "load", "load"), ("der_results", "der", "der")):
        res[rows_key] = mark(res.get(rows_key, []), key, kind)
    if not include_tracing:
        res.pop("branch_attribution", None)
        res.pop("bus_source_shares", None)
    return {"study_id": run.study_id, "data_class": DATA_CLASS, "converged": run.converged, "scope": run.scope,
            "snapshot": run.snapshot, "fallbacks": run.fallbacks, "assumptions": run.assumptions, "warnings": run.warnings,
            "timings_ms": run.timings_ms, "mods": run.mods, "diff": run.diff, "proposed": run.proposed,
            "focus_counts": {k: len(v) for k, v in (run.focus or {}).items()}, "result": res}


def element_name(run: LfRun, kind: str, eid: str) -> str:
    e = run.elements.get(f"{kind}:{eid}")
    return (e or {}).get("name") or eid


# =============================================================================================== overlay (GIS / SLD)
_RANK = {"normal": 0, "warning": 1, "high": 2, "critical": 3}


def _worse(a: str, b: str) -> str:
    return a if _RANK.get(a, -1) >= _RANK.get(b, -1) else b


def overlay_for(run: LfRun, asset_types: Optional[dict[str, str]] = None) -> dict[str, dict[str, Any]]:
    """Per-asset calculated state for colouring GIS/SLD: ``{asset_id: {level, color, loading_pct, vm_pu, vm_kv, p_kw, ...}}``.

    * power transformers / DTs: transformer loading (+ LV/HV bus voltage for DTs)
    * feeders: worst line loading and lowest bus voltage along the feeder
    * breakers / isolators / switches: loading of the line they sit on, state from the model
    * busbars: bus voltage
    Everything is ``data_class: "calculated"``.
    """
    res = run.result
    if not run.converged:
        return {}
    lim = run.limits
    col = lambda lvl: lim.colours.get(lvl, "#8b95a1")  # noqa: E731
    out: dict[str, dict[str, Any]] = {}

    def merge_level(cur: Optional[str], new: Optional[str]) -> Optional[str]:
        if new is None:
            return cur
        if "de_energized" in (cur, new):
            return "de_energized"
        if cur is None:
            return new
        if cur in _RANK and new in _RANK:
            return cur if _RANK[cur] >= _RANK[new] else new
        return new

    def put(asset_id: Optional[str], atype: Optional[str], **kw: Any) -> dict[str, Any]:
        if not asset_id:
            return {}
        cur = out.setdefault(asset_id, {"asset_id": asset_id, "asset_type": atype, "level": None, "data_class": DATA_CLASS})
        if atype and not cur.get("asset_type"):
            cur["asset_type"] = atype
        cur["level"] = merge_level(cur["level"], kw.pop("level", None))
        cur.update({k: v for k, v in kw.items() if v is not None})
        cur["color"] = col(cur["level"] or "normal")
        return cur

    bus = {b["bus"]: b for b in res["bus_results"]}
    for b in res["bus_results"]:
        ref = run.elements.get(f"bus:{b['bus']}") or {}
        aid, at = ref.get("asset_id"), ref.get("asset_type")
        if not aid:
            continue
        lvl = b["level"] if b["status"] == "energized" else "de_energized"
        if b["bus"].endswith(".HV"):
            put(aid, at, vm_hv_pu=b["vm_pu"], vm_hv_kv=b["vm_kv"])
            if lvl == "de_energized":
                put(aid, at, level="de_energized", status="de_energized")
            continue
        if b["bus"].endswith(".HEAD"):
            put(aid, at, vm_pu=b["vm_pu"], vm_kv=b["vm_kv"], level=lvl, status=b["status"])
            continue
        put(aid, at, vm_pu=b["vm_pu"], vm_kv=b["vm_kv"], level=lvl, status=b["status"], va_deg=b["va_deg"])
    for t in res["trafo_results"]:
        ref = run.elements.get(f"trafo:{t['trafo']}") or {}
        aid = t.get("asset_id") or ref.get("asset_id")
        lvl = t["level"] if t["status"] == "energized" else "de_energized"
        c = put(aid, ref.get("asset_type"), loading_pct=t["loading_percent"], level=lvl, status=t["status"],
                p_kw=(t["p_hv_mw"] * 1000.0 if t["p_hv_mw"] is not None else None), q_kvar=(t["q_hv_mvar"] * 1000.0 if t["q_hv_mvar"] is not None else None),
                loss_kw=(t["pl_mw"] * 1000.0 if t["pl_mw"] is not None else None), rating_kva=t["sn_mva"] * 1000.0)
        if t["kind"] == "distribution":  # DT colour = worst of transformer loading and LV-bus voltage class
            lvb = bus.get(t["lv_bus"])
            if lvb and lvb["status"] == "energized":
                put(aid, None, vm_pu=lvb["vm_pu"], vm_kv=lvb["vm_kv"], level=lvb["level"])
    fdr_worst: dict[str, dict[str, Any]] = {}
    for ln in res["line_results"]:
        lvl = ln["level"] if ln["status"] == "energized" else "de_energized"
        aid = ln.get("asset_id")
        ref = run.elements.get(f"line:{ln['line']}") or {}
        if aid:
            put(aid, ref.get("asset_type"), loading_pct=ln["loading_percent"], level=lvl, status=ln["status"],
                p_kw=(ln["p_from_mw"] * 1000.0 if ln["p_from_mw"] is not None else None), i_a=(ln["i_ka"] * 1000.0 if ln["i_ka"] is not None else None))
        fid = ln.get("feeder_id")
        if fid:
            w = fdr_worst.setdefault(fid, {"level": "normal", "loading_pct": 0.0, "p_kw": None, "i_a": None, "n_energized": 0, "n": 0, "min_vm": None})
            w["n"] += 1
            if ln["status"] == "energized":
                w["n_energized"] += 1
                w["level"] = _worse(w["level"], ln["level"]) if ln["level"] in _RANK else w["level"]
                if (ln["loading_percent"] or 0) >= w["loading_pct"]:
                    w["loading_pct"] = ln["loading_percent"] or 0.0
                    w["i_a"] = ln["i_ka"] * 1000.0 if ln["i_ka"] is not None else None
    for b in res["bus_results"]:
        ref = run.elements.get(f"bus:{b['bus']}") or {}
        fid = ref.get("feeder_id")
        if fid in fdr_worst and b["status"] == "energized" and b["vm_pu"] is not None and not b["bus"].endswith(".LV"):
            w = fdr_worst[fid]
            if w["min_vm"] is None or b["vm_pu"] < w["min_vm"]:
                w["min_vm"] = b["vm_pu"]
            w["level"] = _worse(w["level"], b["level"]) if b["level"] in _RANK else w["level"]
    for fid, w in fdr_worst.items():
        lvl = "de_energized" if w["n_energized"] == 0 and w["n"] > 0 else w["level"]
        put(fid, "feeder", loading_pct=w["loading_pct"], i_a=w["i_a"], min_vm_pu=w["min_vm"], level=lvl,
            status="de_energized" if lvl == "de_energized" else "energized")
    for e in out.values():
        e["level"] = e["level"] or "normal"
        e["color"] = col(e["level"])
    return out


# =============================================================================================== voltage profile
def feeder_profile(run: LfRun, feeder_id: str, end_bus: Optional[str] = None) -> dict[str, Any]:
    """Voltage profile (pu and kV vs cumulative km) from the substation 11 kV bus to the electrically farthest/lowest point
    of ``feeder_id``. Returns the ordered buses plus limit lines for plotting."""
    if not run.converged:
        raise LfError("load flow did not converge")
    m, res = run.model, run.result
    bus = {b["bus"]: b for b in res["bus_results"]}
    cands = [b.id for b in m.buses if b.id.endswith(".HV") and (run.elements.get(f"bus:{b.id}") or {}).get("feeder_id") == feeder_id]
    if not cands:
        raise LfError(f"feeder '{feeder_id}' has no buses in this study")
    if end_bus is None:
        live = [c for c in cands if bus[c]["status"] == "energized" and bus[c]["vm_pu"] is not None]
        end_bus = min(live, key=lambda c: bus[c]["vm_pu"]) if live else cands[-1]
    path = feeder_path(m, end_bus, hv_only=True)
    prof = voltage_profile(res, path, m, run.limits)
    lim = run.limits
    return {"data_class": DATA_CLASS, "feeder_id": feeder_id, "end_bus": end_bus, "points": prof,
            "limits": {"normal_low": lim.voltage_normal_low, "normal_high": lim.voltage_normal_high,
                       "warning_low": lim.voltage_warning_low, "warning_high": lim.voltage_warning_high},
            "min_vm_pu": min((p["vm_pu"] for p in prof if p["vm_pu"] is not None), default=None)}


# =============================================================================================== compare
def compare_studies(db: Session, study_ids: list[str], labels: Optional[list[str]] = None, top_n: int = 15) -> dict[str, Any]:
    """Consolidated comparison of 2..N studies (first = baseline): headline metrics, per-bus / branch / load / source tables
    with the value in every study and the deviation from the baseline, plus the engine's pairwise delta analysis vs baseline."""
    if len(study_ids) < 2:
        raise LfError("select at least two studies to compare")
    runs = [load_study(db, s) for s in study_ids]
    names = labels or [get_study_row(db, s).name for s in study_ids]
    if len(set(names)) != len(names):
        names = [f"{n} ({i + 1})" for i, n in enumerate(names)]
    ok = [r.converged for r in runs]

    def metric(r: LfRun, k: str) -> Any:
        return (r.result.get("summary") or {}).get(k) if r.converged else None

    headline_keys = ["total_load_mw", "total_generation_mw", "losses_mw", "losses_mvar", "min_vm_pu", "max_vm_pu", "avg_vm_pu",
                     "max_line_loading_pct", "max_trafo_loading_pct", "n_violations", "n_critical", "unserved_load_mw"]
    headline = [{"metric": k, "values": [metric(r, k) for r in runs],
                 "delta_vs_base": [None if (metric(r, k) is None or metric(runs[0], k) is None) else metric(r, k) - metric(runs[0], k) for r in runs]}
                for k in headline_keys]

    def table(rows_key: str, key: str, fields: list[str]) -> list[dict[str, Any]]:
        idx = [{x[key]: x for x in (r.result.get(rows_key) or [])} if r.converged else {} for r in runs]
        ids: list[str] = []
        for d in idx:
            for k in d:
                if k not in ids:
                    ids.append(k)
        out = []
        for eid in ids:
            row: dict[str, Any] = {"id": eid, "asset_id": next((d[eid].get("asset_id") for d in idx if eid in d and d[eid].get("asset_id")), None)}
            for f in fields:
                vals = [(d[eid].get(f) if eid in d else None) for d in idx]
                row[f] = vals
                b0 = vals[0]
                row[f + "_delta"] = [None if (v is None or b0 is None or not isinstance(v, (int, float)) or not isinstance(b0, (int, float))) else v - b0 for v in vals]
            row["in_all"] = all(eid in d for d in idx)
            out.append(row)
        return out

    buses = table("bus_results", "bus", ["vm_pu", "vm_kv", "va_deg"])
    lines = table("line_results", "line", ["p_from_mw", "q_from_mvar", "i_ka", "loading_percent", "pl_mw"])
    trafos = table("trafo_results", "trafo", ["p_hv_mw", "loading_percent", "pl_mw"])
    loads = table("load_results", "load", ["p_mw", "q_mvar"])
    sources = table("source_contribution", "source", ["p_mw", "q_mvar", "share_pct"])
    pair = [compare_cases(runs[0].result, r.result, (names[0], names[i]), top_n=top_n) for i, r in enumerate(runs) if i > 0]
    return {"data_class": DATA_CLASS, "labels": names, "study_ids": study_ids, "converged": ok, "baseline": names[0],
            "headline": headline, "buses": buses, "lines": lines, "trafos": trafos, "loads": loads, "sources": sources, "pairwise_vs_baseline": pair}


# =============================================================================================== agent helpers
def _json(o: Any) -> Any:
    return _json_safe(o)


def restoration_options(db: Session, feeder_id: str, *, ts: Any = None, section: Optional[str] = None) -> dict[str, Any]:
    """Evaluate switching options (tie closures / FLISR) to restore supply to a faulted feeder — every option is a real load flow.
    **Proposals only**: executing a switching operation needs a human approval (``requires_human_approval`` is always true)."""
    # the whole network is used so that alternative sources behind (normally open) ties — also in other substations — exist
    full = build_model(db, BuildOptions(scope="network", ts=parse_ts(ts)))
    lim, opts = limits_from_settings(), pf_options_from_settings()
    if section is None:
        out = wi.flisr_options(full.model, feeder_id, limits=lim, options=opts)
    else:
        out = wi.restoration_options(full.model, section, limits=lim, options=opts)
    return {"data_class": DATA_CLASS, "feeder_id": feeder_id, "snapshot": full.snapshot, "requires_human_approval": True,
            "fallbacks": full.fallbacks, "result": _json(out)}


def overload_relief_options(db: Session, trafo_id: str, *, ts: Any = None, target_loading_pct: float = 100.0) -> dict[str, Any]:
    full = build_model(db, BuildOptions(scope="network", ts=parse_ts(ts)))
    out = wi.overload_relief_options(full.model, trafo_id, limits=limits_from_settings(), options=pf_options_from_settings(),
                                     target_loading_pct=target_loading_pct)
    return {"data_class": DATA_CLASS, "trafo_id": trafo_id, "snapshot": full.snapshot, "requires_human_approval": True, "result": _json(out)}


def voltage_improvement_options(db: Session, *, scope: str = "network", scope_id: Optional[str] = None, ts: Any = None,
                                max_banks: int = 3) -> dict[str, Any]:
    """Capacitor-bank placement + OLTC tap suggestions with the load-flow-verified expected voltage improvement."""
    b = build_model(db, BuildOptions(scope=scope, scope_id=scope_id, ts=parse_ts(ts)))
    lim = limits_from_settings()
    sub_buses = [x.id for x in b.model.buses] if scope == "network" else None
    caps = wi.suggest_capacitor_placement(b.model, max_banks=max_banks, limits=lim, scope_buses=sub_buses)
    taps = wi.suggest_tap_setting(b.model, limits=lim)
    return {"data_class": DATA_CLASS, "scope": b.scope, "snapshot": b.snapshot, "requires_human_approval": True,
            "capacitor_placement": _json(caps), "tap_setting": _json(taps)}
