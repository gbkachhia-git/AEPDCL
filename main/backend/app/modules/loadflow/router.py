"""Load-flow REST API (GRID-LF). All numbers are ``data_class: calculated`` (real AC power flow) — see docs/05 §7 for the table."""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Optional

import orjson
from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import require, require_any, scope_unit_ids
from app.core.errors import bad_request, forbidden, not_found, unprocessable
from app.core.principal import Principal
from app.models.assets import Asset
from app.modules.assets.service import scoped_filter
from app.modules.telemetry import repository as trepo

from . import exports as ex
from . import service as svc
from . import timeseries as tsm
from . import validation as val
from .model_builder import BuildOptions, build_model, limits_from_settings
from .models import LfResult, LfStudy

router = APIRouter(prefix="/loadflow", tags=["loadflow"])
_read = require("loadflow:read")
_run = require("loadflow:run")


class FastJSON(Response):
    """orjson response (NaN→null, datetimes RFC 3339) — whole-network results are ~0.5 MB."""
    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return orjson.dumps(content, default=str, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY)


# ------------------------------------------------------------------------------------------------ schemas
class RunIn(BaseModel):
    scope: Literal["network", "substation", "feeder"] = "network"
    scope_id: Optional[str] = None
    ts: Optional[str] = Field(None, description="ISO timestamp (UTC) of a historical snapshot; omit for the latest telemetry")
    name: Optional[str] = None
    description: Optional[str] = None
    save: bool = False
    baseline: bool = False
    options: Optional[dict[str, Any]] = Field(None, description="PFOptions overrides: algorithm, max_iteration, tolerance_mva, enforce_q_lims…")
    limits: Optional[dict[str, Any]] = Field(None, description="Operating-limit overrides (Limits fields) for this run only")
    build_options: Optional[dict[str, Any]] = Field(None, description="load_scale, fallback_dt_loading, fallback_pf, tolerance_min, use_measured_*, include_der, ptr_tap_side")
    include_tracing: bool = False


class StudyPatch(BaseModel):
    name: Optional[str] = Field(None, max_length=160)
    description: Optional[str] = None
    is_baseline: Optional[bool] = None
    saved: Optional[bool] = None


class CompareIn(BaseModel):
    study_ids: list[str] = Field(min_length=2, max_length=8)
    labels: Optional[list[str]] = None


class TimeseriesIn(BaseModel):
    scope: Literal["network", "substation", "feeder"] = "network"
    scope_id: Optional[str] = None
    frm: str = Field(alias="from")
    to: str
    step_min: float = Field(60.0, ge=1, le=1440)
    mode: Literal["measured", "fast"] = "measured"
    name: Optional[str] = None
    save: bool = True
    options: Optional[dict[str, Any]] = None
    limits: Optional[dict[str, Any]] = None
    build_options: Optional[dict[str, Any]] = None

    model_config = {"populate_by_name": True}


# ------------------------------------------------------------------------------------------------ helpers
def scope_cond(db: Session, user: Principal):
    """Org-scope SQL condition for Asset queries — ``true()`` for unrestricted users (``scoped_filter`` returns None then,
    and ``.where(None)`` would silently match nothing)."""
    from sqlalchemy import true

    c = scoped_filter(db, user)
    return true() if c is None else c


def _check_scope(db: Session, user: Principal, scope: str, scope_id: Optional[str]) -> None:
    """Org-unit scoped users may only analyse assets inside their scope (and never the whole network)."""
    if scope_unit_ids(db, user) is None:
        return
    if scope == "network":
        raise forbidden("Network-wide analysis is not available to org-scoped users — pick a substation or feeder in your scope", "scope_restricted")
    ok = db.scalar(select(Asset.asset_id).where(Asset.asset_id == scope_id, scope_cond(db, user), Asset.deleted_at.is_(None)))
    if not ok:
        raise not_found(f"Asset '{scope_id}' not found", "asset_not_found")


def _run_or_400(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except svc.LfError as e:
        raise unprocessable(str(e), "loadflow_error") from e
    except LookupError as e:
        raise not_found(str(e), "study_not_found") from e


def _study_or_404(db: Session, study_id: str) -> LfStudy:
    try:
        return svc.get_study_row(db, study_id)
    except LookupError as e:
        raise not_found(str(e), "study_not_found") from e


def _attach(content: bytes, filename: str, media: str) -> Response:
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ------------------------------------------------------------------------------------------------ pickers / limits
@router.get("/scopes")
def scopes(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Substations (with their feeders) for the scope pickers + the telemetry time extent for the historical-timestamp picker."""
    q = select(Asset.asset_id, Asset.name, Asset.asset_type, Asset.substation_id, Asset.rated_kva, Asset.rated_a).where(
        Asset.asset_type.in_(("substation", "feeder")), Asset.deleted_at.is_(None), scope_cond(db, user)).order_by(Asset.asset_id)
    subs: dict[str, dict[str, Any]] = {}
    feeders: list[dict[str, Any]] = []
    for aid, name, atype, sub, kva, amps in db.execute(q).all():
        if atype == "substation":
            subs[aid] = {"asset_id": aid, "name": name, "rated_kva": kva, "feeders": []}
        else:
            feeders.append({"asset_id": aid, "name": name, "substation_id": sub, "rated_a": amps})
    for f in feeders:
        (subs.get(f["substation_id"]) or {}).get("feeders", []).append(f)
    cov = trepo.coverage(db)
    lim = limits_from_settings()
    full = scope_unit_ids(db, user) is None
    return {"substations": list(subs.values()), "feeders": feeders, "network_scope_allowed": full, "telemetry_coverage": cov,
            "limits": lim.to_dict(), "snapshot_tolerance_min": 30.0, "data_class": "calculated"}


@router.get("/limits")
def limits(user: Principal = Depends(_read)):
    return {"limits": limits_from_settings().to_dict(), "source": "app_settings (editable in Admin → Configuration)", "data_class": "calculated"}


# ------------------------------------------------------------------------------------------------ run
@router.post("/run")
def run(body: RunIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    """Run an AC load flow. Always stored (transient unless ``save``) so overlays / exports / profiles can address it by ``study_id``."""
    _check_scope(db, user, body.scope, body.scope_id)
    r = _run_or_400(svc.run_load_flow, db, scope=body.scope, scope_id=body.scope_id, ts=body.ts, options=body.options, limits=body.limits,
                    build_options=body.build_options)
    nm = body.name or f"{body.scope} {body.scope_id or 'all'} @ {r.snapshot.get('requested_ts') or 'latest'}"
    st = svc.save_run(db, r, name=nm, description=body.description, kind="snapshot", created_by=user.username, baseline=body.baseline and body.save,
                      saved=body.save)
    if body.save:
        audit.record(db, user, "loadflow.study.saved", "lf_study", st.study_id, after={"name": nm, "scope": body.scope, "scope_id": body.scope_id, "converged": r.converged})
        db.commit()
    svc.purge_transient(db)
    return FastJSON(svc.result_view(r, include_tracing=body.include_tracing) | {"study": svc.study_out(st)})


# ------------------------------------------------------------------------------------------------ studies
@router.get("/studies")
def list_studies(kind: Optional[str] = None, scope: Optional[str] = None, scope_id: Optional[str] = None, limit: int = Query(100, ge=1, le=500),
                 offset: int = Query(0, ge=0), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    items, total = svc.list_studies(db, kind=kind, scope=scope, scope_id=scope_id, limit=limit, offset=offset)
    return {"items": items, "total": total, "page": offset // limit + 1, "page_size": limit}


@router.get("/studies/{study_id}")
def get_study(study_id: str, include_tracing: bool = False, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    st = _study_or_404(db, study_id)
    if st.kind == "timeseries":
        res = db.scalar(select(LfResult).where(LfResult.study_pk == st.id))
        return FastJSON({"study": svc.study_out(st), "timeseries": res.result if res else None, "data_class": "calculated"})
    run_ = _run_or_400(svc.load_study, db, study_id)
    return FastJSON(svc.result_view(run_, include_tracing=include_tracing) | {"study": svc.study_out(st)})


@router.patch("/studies/{study_id}")
def patch_study(study_id: str, body: StudyPatch, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    st = _study_or_404(db, study_id)
    before = svc.study_out(st)
    if body.name is not None:
        st.name = body.name
    if body.description is not None:
        st.description = body.description
    if body.saved is not None:
        st.saved = body.saved
    if body.is_baseline is not None:
        if body.is_baseline:
            db.execute(LfStudy.__table__.update().where(LfStudy.scope == st.scope, LfStudy.scope_id == st.scope_id, LfStudy.id != st.id,
                                                        LfStudy.kind == st.kind).values(is_baseline=False))
            st.saved = True
        st.is_baseline = body.is_baseline
    audit.record(db, user, "loadflow.study.updated", "lf_study", study_id, before={k: before[k] for k in ("name", "is_baseline")},
                 after=body.model_dump(exclude_none=True))
    db.commit()
    return svc.study_out(st)


@router.delete("/studies/{study_id}", status_code=204)
def delete_study(study_id: str, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    st = _study_or_404(db, study_id)
    info = {"name": st.name, "scope": st.scope, "scope_id": st.scope_id}
    svc.delete_study(db, study_id)
    audit.record(db, user, "loadflow.study.deleted", "lf_study", study_id, before=info)
    db.commit()
    return Response(status_code=204)


@router.post("/studies/{study_id}/rerun")
def rerun_study(study_id: str, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    """Re-run a study's scope/options against the *current* registry and telemetry (same snapshot timestamp if it was historical)."""
    st = _study_or_404(db, study_id)
    _check_scope(db, user, st.scope, st.scope_id)
    r = _run_or_400(svc.run_load_flow, db, scope=st.scope, scope_id=st.scope_id, ts=st.snapshot_ts, options=st.options, mods=st.mods)
    new = svc.save_run(db, r, name=f"{st.name} (re-run)", kind=st.kind, created_by=user.username, saved=False)
    return FastJSON(svc.result_view(r) | {"study": svc.study_out(new)})


@router.get("/studies/{study_id}/overlay")
def study_overlay(study_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Per-asset calculated state (colour/level/loading/voltage) for GIS & SLD overlays."""
    r = _run_or_400(svc.load_study, db, study_id)
    return FastJSON({"study_id": study_id, "data_class": "calculated", "snapshot": r.snapshot, "overlay": svc.overlay_for(r)})


@router.get("/studies/{study_id}/profile")
def study_profile(study_id: str, feeder_id: str, end_bus: Optional[str] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    r = _run_or_400(svc.load_study, db, study_id)
    return _run_or_400(svc.feeder_profile, r, feeder_id, end_bus)


@router.get("/studies/{study_id}/validation")
def study_validation(study_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Calculated vs measured: how far the model is from the RMS telemetry at the same snapshot."""
    r = _run_or_400(svc.load_study, db, study_id)
    return FastJSON(_run_or_400(val.validate_vs_measured, db, r))


@router.get("/studies/{study_id}/export")
def export_study(study_id: str, format: Literal["pdf", "xlsx", "csv", "zip"] = "pdf", only_focus: bool = True,
                 user: Principal = Depends(_read), db: Session = Depends(get_db)):
    st = _study_or_404(db, study_id)
    if st.kind == "timeseries":
        res = db.scalar(select(LfResult).where(LfResult.study_pk == st.id))
        spec = ex.timeseries_spec(res.result, title=st.name, generated_by=user.username)
    else:
        r = _run_or_400(svc.load_study, db, study_id)
        spec = ex.study_spec(r, title=st.name, generated_by=user.username, only_focus=only_focus)
    out = ex.render_spec(spec, format)
    audit.record(db, user, "loadflow.export", "lf_study", study_id, detail={"format": format})
    db.commit()
    return _attach(out.content, out.filename, out.media_type)


# ------------------------------------------------------------------------------------------------ compare
@router.post("/compare")
def compare(body: CompareIn, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return FastJSON(_run_or_400(svc.compare_studies, db, body.study_ids, body.labels))


@router.get("/compare/export")
def compare_export(study_ids: str, format: Literal["pdf", "xlsx", "csv", "zip"] = "xlsx", user: Principal = Depends(_read), db: Session = Depends(get_db)):
    ids = [s for s in study_ids.split(",") if s]
    cmp_ = _run_or_400(svc.compare_studies, db, ids)
    out = ex.render_spec(ex.comparison_spec(cmp_, generated_by=user.username), format)
    return _attach(out.content, out.filename, out.media_type)


# ------------------------------------------------------------------------------------------------ time series
@router.post("/timeseries")
def timeseries(body: TimeseriesIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    _check_scope(db, user, body.scope, body.scope_id)
    res = _run_or_400(tsm.run_range, db, scope=body.scope, scope_id=body.scope_id, frm=body.frm, to=body.to, step_min=body.step_min, mode=body.mode,
                      options=body.options, limits=body.limits, build_options=body.build_options)
    sid = None
    if body.save:
        nm = body.name or f"time series {body.scope} {body.scope_id or 'all'} {res['timestamps'][0][:16]} → {res['timestamps'][-1][:16]}"
        st = LfStudy(study_id=uuid.uuid4().hex[:12], name=nm[:160], kind="timeseries", scope=body.scope, scope_id=body.scope_id,
                     snapshot_ts=None, status="ok", converged=all(res["converged"]), saved=True, options={"mode": body.mode, "step_min": body.step_min},
                     summary={"steps": len(res["timestamps"]), "converged_steps": sum(1 for c in res["converged"] if c), "from": res["timestamps"][0],
                              "to": res["timestamps"][-1], "max_load_mw": max((v for v in res["series"]["load_mw"] if v is not None), default=None),
                              "min_vm_pu": min((v for v in res["series"]["min_vm_pu"] if v is not None), default=None)},
                     runtime_ms=res["runtime_ms"], created_by=user.username)
        db.add(st)
        db.flush()
        db.add(LfResult(study_pk=st.id, result=orjson.loads(orjson.dumps(res, default=str)), n_bytes=0))
        audit.record(db, user, "loadflow.timeseries.saved", "lf_study", st.study_id, after={"name": nm})
        db.commit()
        sid = st.study_id
    return FastJSON({**res, "study_id": sid})


# ------------------------------------------------------------------------------------------------ live overlay (cached)
_OV_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}
_OV_LOCKS: dict[tuple, threading.Lock] = {}
_OV_GUARD = threading.Lock()


@router.get("/overlay")
def overlay(scope: Literal["network", "substation", "feeder"] = "network", scope_id: Optional[str] = None, ts: Optional[str] = None,
            refresh: bool = False, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Calculated state of every asset (loading / voltage class) from the LATEST (or a historical) snapshot — used by the GIS and SLD
    overlays. Cached for a short TTL so many viewers do not each trigger a load flow. ``data_class: calculated`` (not telemetry)."""
    from app.core import settings_service as ss

    _check_scope(db, user, scope, scope_id)
    ttl = float(ss.get_setting("loadflow.overlay_ttl_s", 20) or 20)
    key = (scope, scope_id, ts)
    with _OV_GUARD:
        lock = _OV_LOCKS.setdefault(key, threading.Lock())
    with lock:
        hit = _OV_CACHE.get(key)
        if hit and not refresh and time.monotonic() - hit[0] < ttl:
            return FastJSON({**hit[1], "cached": True})
        r = _run_or_400(svc.run_load_flow, db, scope=scope, scope_id=scope_id, ts=ts, options={"trace_sources": False})
        payload = {"data_class": "calculated", "computed_at": datetime.now(timezone.utc), "scope": r.scope, "snapshot": r.snapshot,
                   "converged": r.converged, "summary": (r.result.get("summary") or {}), "overlay": svc.overlay_for(r),
                   "n_fallbacks": len(r.fallbacks), "runtime_ms": r.timings_ms.get("total"), "limits": r.limits.to_dict()}
        _OV_CACHE[key] = (time.monotonic(), payload)
        if len(_OV_CACHE) > 40:
            for k in sorted(_OV_CACHE, key=lambda k: _OV_CACHE[k][0])[:20]:
                _OV_CACHE.pop(k, None)
    return FastJSON({**payload, "cached": False})


# ------------------------------------------------------------------------------------------------ per-asset source-wise supply
_SRC_CACHE: dict[tuple, tuple[float, Any]] = {}
_SRC_LOCK = threading.Lock()


@router.get("/asset-sources")
def asset_sources(asset_id: str = Query(..., min_length=1), ts: Optional[str] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Source-wise supply of ONE asset (which source supplies how much of it) — flow tracing on a substation-scope AC load flow
    (closed ties pull neighbouring substations in, so alternate feeding is part of the solution). ``data_class: calculated``."""
    from sqlalchemy import select as _sel

    from app.core import settings_service as ss

    from . import asset_sources as srcv

    a = db.scalar(_sel(Asset).where(Asset.asset_id == asset_id, scope_cond(db, user), Asset.deleted_at.is_(None)))
    if a is None:
        raise not_found(f"Asset '{asset_id}' not found", "asset_not_found")
    # meters / consumers / LT feeders are supplied through their distribution transformer
    dt = None
    if a.asset_type in ("smart_meter", "consumer", "lt_feeder"):
        cur, hops = a, 0
        while cur is not None and cur.asset_type != "distribution_transformer" and cur.parent_asset_id and hops < 4:
            cur = db.scalar(_sel(Asset).where(Asset.asset_id == cur.parent_asset_id))
            hops += 1
        dt = cur.asset_id if cur is not None and cur.asset_type == "distribution_transformer" else None
    sub = a.asset_id if a.asset_type == "substation" else a.substation_id
    if dt and not sub:
        sub = db.scalar(_sel(Asset.substation_id).where(Asset.asset_id == dt))
    if not sub:
        raise unprocessable(f"Asset '{asset_id}' is not attached to a substation, so no load-flow scope can be derived", "no_scope")
    _check_scope(db, user, "substation", sub)
    ttl = float(ss.get_setting("loadflow.overlay_ttl_s", 20) or 20)
    key = (sub, ts)
    with _SRC_LOCK:
        hit = _SRC_CACHE.get(key)
        fresh = hit is not None and time.monotonic() - hit[0] < ttl
    if not fresh:
        run = _run_or_400(svc.run_load_flow, db, scope="substation", scope_id=sub, ts=ts, options={"trace_sources": True})
        with _SRC_LOCK:
            _SRC_CACHE[key] = (time.monotonic(), run)
            if len(_SRC_CACHE) > 8:
                for k in sorted(_SRC_CACHE, key=lambda k: _SRC_CACHE[k][0])[:4]:
                    _SRC_CACHE.pop(k, None)
    else:
        run = hit[1]
    if not run.converged:
        raise unprocessable("The load flow for this substation did not converge, so no source split can be shown", "not_converged")
    tie = (a.attrs or {}) if (a.attrs or {}).get("role") == "tie" else None
    view = srcv.asset_sources_view(run.result, asset_id=a.asset_id, asset_type=a.asset_type, resolved_dt=dt, tie_attrs=tie, elements=run.elements)
    if a.asset_type == "feeder":  # alternate feeding: the tie points of this feeder and who supplies the feeder on the other side
        alts = []
        for sw in db.scalars(_sel(Asset).where(Asset.asset_type == "switch", Asset.deleted_at.is_(None))).all():
            at = sw.attrs or {}
            if at.get("role") != "tie" or a.asset_id not in (at.get("feeder_a"), at.get("feeder_b")):
                continue
            other = at.get("feeder_b") if at.get("feeder_a") == a.asset_id else at.get("feeder_a")
            hb = srcv.feeder_head_branch(run.result, other) if other else None
            kinds = {x["source"]: x.get("kind") or "other" for x in run.result.get("source_contribution", [])}
            alts.append({"tie_id": sw.asset_id, "state": sw.switch_state or ("open" if at.get("normally_open") else "closed"), "other_feeder": other,
                         "other_feeder_p_mw": None if hb is None else hb.get("p_mw"),
                         "other_feeder_sources": [] if hb is None else srcv._with_kind(srcv._shares(hb.get("sources"), hb.get("p_mw")), kinds)})
        view["alternates"] = sorted(alts, key=lambda d: d["tie_id"])
    return FastJSON({**view, "scope": run.scope, "snapshot": run.snapshot, "method": "proportional flow sharing on an AC load flow (calculated, not measured)",
                     "cached": fresh})


# ------------------------------------------------------------------------------------------------ fault levels
@router.get("/faults")
def faults(scope: Literal["network", "substation", "feeder"] = "network", scope_id: Optional[str] = None,
           case: Literal["max", "min"] = "max", fault_types: str = "3ph,2ph,1ph", limit: int = Query(500, ge=1, le=2000),
           user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """IEC 60909 short-circuit levels per bus (I''k, S''k) + breaker-duty violations. Calculated, positive-sequence model."""
    from app.engines.faults import fault_duty_violations, short_circuit

    _check_scope(db, user, scope, scope_id)
    try:
        b = build_model(db, BuildOptions(scope=scope, scope_id=scope_id))
    except ValueError as e:
        raise unprocessable(str(e), "loadflow_error") from e
    res = short_circuit(b.model, fault_types=tuple(x for x in fault_types.split(",") if x), case=case)
    out = dict(res)
    out["duty_violations"] = fault_duty_violations(res)
    for k, v in list(out.items()):
        if isinstance(v, list) and len(v) > limit:
            out[k] = v[:limit]
    return FastJSON({"data_class": "calculated", "scope": b.scope, "case": case, "snapshot": b.snapshot, "result": out,
                     "note": "balanced positive-sequence IEC 60909 model; inverter DER ignored; zero-sequence data defaulted"})


# ------------------------------------------------------------------------------------------------ agent-facing (also usable from the UI)
@router.get("/options/restoration")
def api_restoration(feeder_id: str, ts: Optional[str] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Load-flow-verified restoration options for a (faulted) feeder. Proposals only — switching needs human approval."""
    return FastJSON(_run_or_400(svc.restoration_options, db, feeder_id, ts=ts))


@router.get("/options/overload-relief")
def api_relief(trafo_id: str, ts: Optional[str] = None, target_loading_pct: float = 100.0, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return FastJSON(_run_or_400(svc.overload_relief_options, db, trafo_id, ts=ts, target_loading_pct=target_loading_pct))


@router.get("/options/voltage")
def api_voltage(scope: Literal["network", "substation", "feeder"] = "network", scope_id: Optional[str] = None, ts: Optional[str] = None,
                max_banks: int = Query(3, ge=1, le=8), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return FastJSON(_run_or_400(svc.voltage_improvement_options, db, scope=scope, scope_id=scope_id, ts=ts, max_banks=max_banks))
