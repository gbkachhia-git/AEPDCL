"""What-if / Analysis-mode REST API (GRID-LF). Sandbox studies: edits are applied to a COPY of the network model, never to the registry."""
from __future__ import annotations

import json
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import require, scope_unit_ids
from app.core.errors import forbidden, not_found, unprocessable
from app.core.principal import Principal
from app.modules.loadflow import exports as lfx
from app.modules.loadflow import service as lf
from app.modules.loadflow.router import FastJSON, _attach, _check_scope

from . import service as svc
from .models import WhatIfStudy

router = APIRouter(prefix="/whatif", tags=["whatif"])
_read = require("loadflow:read")
_run = require("whatif:run")


class ScenarioIn(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    scope: Literal["network", "substation", "feeder"] = "substation"
    scope_id: Optional[str] = None
    ts: Optional[str] = None
    mods: list[dict[str, Any]] = Field(default_factory=list)
    options: Optional[dict[str, Any]] = None
    limits: Optional[dict[str, Any]] = None
    energy_price_inr_per_kwh: float = 7.0
    loss_load_factor: float = 0.35


class OptimiseIn(BaseModel):
    kind: Literal["capacitor", "tap", "hosting", "restoration", "flisr", "relief"]
    scope: Literal["network", "substation", "feeder"] = "substation"
    scope_id: Optional[str] = None
    ts: Optional[str] = None
    params: dict[str, Any] = Field(default_factory=dict)


class GrowthIn(BaseModel):
    scope: Literal["network", "substation", "feeder"] = "substation"
    scope_id: Optional[str] = None
    ts: Optional[str] = None
    growth_rate: float = Field(0.05, ge=-0.5, le=1.0)
    years: int = Field(5, ge=1, le=20)
    discount_rate: float = Field(0.08, ge=0, le=1.0)


class MergeIn(BaseModel):
    study_ids: list[str] = Field(min_length=2, max_length=6)
    name: str
    policy: Literal["first", "last"] = "last"


class DuplicateIn(BaseModel):
    name: str


def _wrap(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except (svc.WhatIfRequestError, lf.LfError) as e:
        raise unprocessable(str(e), "whatif_error") from e
    except ValueError as e:  # model builder: unknown/missing scope id, nothing loaded yet (empty DB before the first master sync)…
        raise unprocessable(str(e), "whatif_error") from e


def _get(db: Session, study_id: str) -> WhatIfStudy:
    st = db.scalar(select(WhatIfStudy).where(WhatIfStudy.study_id == study_id))
    if st is None:
        raise not_found(f"what-if study '{study_id}' not found", "study_not_found")
    return st


def _cmp_kw(b: ScenarioIn) -> dict[str, Any]:
    return {"energy_price_inr_per_kwh": b.energy_price_inr_per_kwh, "loss_load_factor": b.loss_load_factor}


@router.get("/mode")
def mode(user: Principal = Depends(_read)):
    """Analysis vs Actual mode statement for the UI banner."""
    return {"mode": svc.MODE, "actual_data_modifiable_here": False, "data_class": "calculated",
            "statement": "Analysis mode — edits apply to a sandbox copy of the network model. Actual network data (assets, connectivity, switch states) is never changed from this module."}


@router.get("/catalog")
def catalog(scope: Literal["network", "substation", "feeder"] = "substation", scope_id: Optional[str] = None, user: Principal = Depends(_read),
            db: Session = Depends(get_db)):
    if scope in ("substation", "feeder") and not scope_id:
        raise unprocessable(f"scope_id is required when scope='{scope}' (use scope=network for the whole network)", "scope_id_required")
    _check_scope(db, user, scope, scope_id)
    return FastJSON(_wrap(svc.catalog, db, scope, scope_id))


@router.post("/preview")
def preview(body: ScenarioIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    """Run baseline + scenario without storing anything."""
    _check_scope(db, user, body.scope, body.scope_id)
    return FastJSON(_wrap(svc.preview, db, scope=body.scope, scope_id=body.scope_id, ts=body.ts, mods=body.mods, options=body.options, limits=body.limits,
                          cmp_kw=_cmp_kw(body)))


@router.post("/studies")
def create_study(body: ScenarioIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    _check_scope(db, user, body.scope, body.scope_id)
    name = body.name or f"What-if {body.scope} {body.scope_id or 'all'}"
    st, out = _wrap(svc.run_study, db, name=name, scope=body.scope, scope_id=body.scope_id, ts=body.ts, mods=body.mods, description=body.description,
                    options=body.options, limits=body.limits, cmp_kw=_cmp_kw(body), created_by=user.username)
    audit.record(db, user, "whatif.study.created", "whatif_study", st.study_id, after={"name": name, "scope": body.scope, "scope_id": body.scope_id, "n_mods": len(body.mods)})
    db.commit()
    return FastJSON(out)


@router.get("/studies")
def list_studies(limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    total = db.scalar(select(func.count()).select_from(WhatIfStudy)) or 0
    rows = db.scalars(select(WhatIfStudy).order_by(WhatIfStudy.updated_at.desc()).limit(limit).offset(offset)).all()
    return {"items": [svc.study_out(r) for r in rows], "total": total, "page": offset // limit + 1, "page_size": limit, "mode": svc.MODE}


@router.get("/studies/{study_id}")
def get_study(study_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return FastJSON(svc.study_out(_get(db, study_id)))


@router.put("/studies/{study_id}")
def update_study(study_id: str, body: ScenarioIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    """Change the edits (or scope/timestamp) of a study and re-run it."""
    st = _get(db, study_id)
    _check_scope(db, user, body.scope, body.scope_id)
    before = {"name": st.name, "n_mods": len(st.mods or [])}
    st2, out = _wrap(svc.run_study, db, name=body.name or st.name, scope=body.scope, scope_id=body.scope_id, ts=body.ts, mods=body.mods,
                     description=body.description if body.description is not None else st.description, options=body.options, limits=body.limits,
                     cmp_kw=_cmp_kw(body), created_by=user.username, existing=st)
    audit.record(db, user, "whatif.study.updated", "whatif_study", study_id, before=before, after={"n_mods": len(body.mods)})
    db.commit()
    return FastJSON(out)


@router.delete("/studies/{study_id}", status_code=204)
def delete_study(study_id: str, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    st = _get(db, study_id)
    for sid in (st.base_study_id, st.scenario_study_id):
        if sid:
            try:
                lf.delete_study(db, sid)
            except LookupError:
                pass
    audit.record(db, user, "whatif.study.deleted", "whatif_study", study_id, before={"name": st.name})
    db.delete(st)
    db.commit()
    return Response(status_code=204)


@router.post("/studies/{study_id}/rerun")
def rerun(study_id: str, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    st = _get(db, study_id)
    _check_scope(db, user, st.scope, st.scope_id)
    _, out = _wrap(svc.run_study, db, name=st.name, scope=st.scope, scope_id=st.scope_id, ts=st.snapshot_ts, mods=st.mods or [], description=st.description,
                   created_by=user.username, existing=st)
    return FastJSON(out)


@router.post("/studies/{study_id}/duplicate")
def duplicate(study_id: str, body: DuplicateIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    """Export a study to a new, independently editable named copy."""
    st = _get(db, study_id)
    _check_scope(db, user, st.scope, st.scope_id)
    st2, out = _wrap(svc.run_study, db, name=body.name, scope=st.scope, scope_id=st.scope_id, ts=st.snapshot_ts, mods=json.loads(json.dumps(st.mods or [])),
                     description=f"copy of {st.name}", created_by=user.username)
    audit.record(db, user, "whatif.study.duplicated", "whatif_study", st2.study_id, after={"from": study_id, "name": body.name})
    db.commit()
    return FastJSON(out)


@router.post("/studies/merge")
def merge(body: MergeIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    """Merge several studies' edit lists into a new study (distributed work). Same-target edits with different values are reported as conflicts."""
    studies = [_get(db, s) for s in body.study_ids]
    scopes = {(s.scope, s.scope_id) for s in studies}
    if len(scopes) > 1:
        raise unprocessable("studies must share the same scope to be merged", "scope_mismatch", {"scopes": [list(x) for x in scopes]})
    merged, conflicts = svc.merge_mods([s.mods or [] for s in studies], body.policy)
    _check_scope(db, user, studies[0].scope, studies[0].scope_id)
    st, out = _wrap(svc.run_study, db, name=body.name, scope=studies[0].scope, scope_id=studies[0].scope_id, ts=studies[0].snapshot_ts, mods=merged,
                    description=f"merge of {', '.join(body.study_ids)}", created_by=user.username)
    out["merge"] = {"n_input": [len(s.mods or []) for s in studies], "n_merged": len(merged), "conflicts": conflicts, "policy": body.policy}
    audit.record(db, user, "whatif.study.merged", "whatif_study", st.study_id, after={"from": body.study_ids, "conflicts": len(conflicts)})
    db.commit()
    return FastJSON(out)


@router.get("/studies/{study_id}/model")
def export_model(study_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Download the scenario's complete network model (JSON) — the new study can be re-imported elsewhere."""
    st = _get(db, study_id)
    if not st.scenario_study_id:
        raise not_found("study has no scenario run", "no_scenario")
    run = lf.load_study(db, st.scenario_study_id)
    body = json.dumps({"study": svc.study_out(st), "model": run.model.to_dict(), "proposed": run.proposed, "data_class": "calculated"}, default=str).encode()
    return _attach(body, f"whatif_{study_id}_model.json", "application/json")


@router.get("/studies/{study_id}/export")
def export_study(study_id: str, format: Literal["pdf", "xlsx", "csv", "zip"] = "xlsx", user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Comparison report (baseline vs scenario) incl. impact and cost."""
    st = _get(db, study_id)
    if not (st.base_study_id and st.scenario_study_id):
        raise not_found("study has no runs", "no_scenario")
    cmp_ = lf.compare_studies(db, [st.base_study_id, st.scenario_study_id], ["Baseline (actual)", f"Scenario: {st.name}"])
    spec = lfx.comparison_spec(cmp_, generated_by=user.username)
    from app.engines.reports import KVSection, Provenance, TableSection, Column, TextSection

    imp = (st.impact or {}).get("impact") or {}
    cost = (st.impact or {}).get("cost") or {}
    calc = Provenance(data_class="calculated", source="AC load flow; cost = indicative placeholder rates")
    spec.sections.insert(0, KVSection("What-if study (Analysis mode — actual network data unchanged)", {"Study": st.name, "Scope": f"{st.scope} {st.scope_id or ''}",
                                                                                                         "Modifications": len(st.mods or []), **{k: v for k, v in imp.items() if not isinstance(v, dict)}}, calc))
    spec.sections.insert(1, TableSection("Modifications", [Column("op", "Operation"), Column("detail", "Parameters")],
                                         [{"op": m.get("op"), "detail": json.dumps({k: v for k, v in m.items() if k != "op"}, default=str)} for m in (st.mods or [])], calc))
    if cost:
        spec.sections.insert(2, KVSection("Indicative cost", {k: v for k, v in cost.items() if not isinstance(v, (dict, list))}, calc))
    spec.title = f"What-if: {st.name}"
    out = lfx.render_spec(spec, format)
    return _attach(out.content, out.filename, out.media_type)


@router.post("/optimise")
def optimise(body: OptimiseIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    """Optimisers verified with real load flows: capacitor placement, OLTC taps, DER hosting capacity, restoration/FLISR, overload relief.
    Results are *proposals*; switching operations are never executed from here."""
    _check_scope(db, user, body.scope, body.scope_id)
    return FastJSON(_wrap(svc.optimise, db, body.kind, scope=body.scope, scope_id=body.scope_id, ts=body.ts, params=body.params))


@router.post("/growth")
def growth(body: GrowthIn, user: Principal = Depends(_run), db: Session = Depends(get_db)):
    _check_scope(db, user, body.scope, body.scope_id)
    return FastJSON(_wrap(svc.growth_analysis, db, scope=body.scope, scope_id=body.scope_id, ts=body.ts, growth_rate=body.growth_rate, years=body.years,
                          discount_rate=body.discount_rate))
