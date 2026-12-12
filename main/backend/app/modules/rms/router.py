"""Real-time RMS monitoring API (GRID-LF, M6). Values are ``measured`` telemetry; classification uses the admin-configurable thresholds."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.db import get_db
from app.core.deps import require_any, scope_unit_ids
from app.core.errors import not_found, unprocessable
from app.core.principal import Principal
from app.models.assets import Asset
from app.modules.assets.service import asset_filters, scoped_filter
from app.modules.loadflow.model_builder import limits_from_settings
from app.modules.loadflow.router import FastJSON, scope_cond
from app.modules.telemetry import repository as repo

from . import service as svc

router = APIRouter(prefix="/rms", tags=["rms"])
_read = require_any("telemetry:read", "dashboard:read")
SUM_FIELDS = {"p_kw", "q_kvar", "s_kva", "demand_kw", "energy_kwh", "energy_kvarh", "i_avg_a"}


def _csv(v: Optional[str]) -> list[str]:
    return [x.strip() for x in v.split(",") if x.strip()] if v else []


def _rating(a: Optional[Asset]) -> Optional[float]:
    return (a.rated_kva or a.rated_kw) if a else None


@router.get("/config")
def config(user: Principal = Depends(_read)):
    """Refresh settings + the active thresholds (so the UI colours match the server's classification)."""
    return {"refresh_interval_s": float(ss.get_setting("dashboard.refresh_s", 5) or 5), "refresh_options_s": [1, 2, 5, 10, 30, 60],
            "stale_after_s": float(ss.get_setting("telemetry.stale_after_s", 120) or 120), "thresholds": svc.thresholds_payload(),
            "fields": [{"key": k, **svc.FIELD_META.get(k, {})} for k in svc.DISPLAY_FIELDS + ["v_unbalance_pct", "i_unbalance_pct"]], "data_class": "measured"}


@router.get("/latest")
def latest(asset_type: Optional[str] = Query(None, description="csv: feeder,distribution_transformer,power_transformer,substation,smart_meter,solar_pv,bess"),
           substation_id: Optional[str] = None, feeder_id: Optional[str] = None, asset_ids: Optional[str] = None, q: Optional[str] = None,
           only_violations: bool = False, limit: int = Query(300, ge=1, le=3000), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Live RMS table: every parameter per asset with a class/colour per field and for the asset as a whole."""
    lim = limits_from_settings()
    items = repo.latest(db, asset_ids=_csv(asset_ids) or None, asset_type=asset_type, substation_id=substation_id, feeder_id=feeder_id,
                        scope_cond=scoped_filter(db, user), limit=limit * 2 if q else limit)
    ratings = {a.asset_id: a for a in db.scalars(select(Asset).where(Asset.asset_id.in_([i["asset_id"] for i in items]))).all()} if items else {}
    rows = []
    for it in items:
        if q and q.lower() not in f"{it['asset_id']} {it.get('name') or ''}".lower():
            continue
        v = svc.row_view(it, lim, _rating(ratings.get(it["asset_id"])))
        v["feeder_id"], v["substation_id"] = (ratings[it["asset_id"]].feeder_id, ratings[it["asset_id"]].substation_id) if it["asset_id"] in ratings else (None, None)
        if only_violations and v["level"] in ("normal", "unknown"):
            continue
        rows.append(v)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["level"]] = counts.get(r["level"], 0) + 1
    return FastJSON({"items": rows[:limit], "total": len(rows), "counts_by_level": counts, "as_of": datetime.now(timezone.utc), "data_class": "measured",
                     "source": "telemetry_latest", "stale_after_s": lim.stale_after_s, "thresholds": svc.thresholds_payload(lim)})


@router.get("/summary")
def summary(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Network-wide counts of RMS violations by parameter (voltage, loading, frequency, PF, temperature, THD, unbalance) from the latest values."""
    lim = limits_from_settings()
    items = repo.latest(db, scope_cond=scoped_filter(db, user), limit=5000)
    out: dict[str, dict[str, int]] = {}
    stale = 0
    for it in items:
        if it.get("stale"):
            stale += 1
        cl = svc.classify_values({k: v for k, v in (it.get("values") or {}).items() if v is not None}, it.get("asset_type"), lim)
        for f, c in cl.items():
            out.setdefault(f, {}).setdefault(c, 0)
            out[f][c] += 1
    return {"assets": len(items), "stale": stale, "by_field": out, "data_class": "measured", "thresholds": svc.thresholds_payload(lim)}


@router.get("/asset/{asset_id}")
def asset(asset_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    a = db.scalar(select(Asset).where(Asset.asset_id == asset_id, Asset.deleted_at.is_(None), scope_cond(db, user)))
    if a is None:
        raise not_found(f"asset '{asset_id}' not found", "asset_not_found")
    it = repo.latest_for_asset(db, asset_id)
    if it is None:
        raise not_found(f"no telemetry for '{asset_id}' yet", "no_telemetry")
    lim = limits_from_settings()
    it = {**it, "name": a.name, "asset_type": it.get("asset_type") or a.asset_type}
    v = svc.row_view(it, lim, _rating(a))
    return FastJSON({**v, "asset": {"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "feeder_id": a.feeder_id, "substation_id": a.substation_id,
                                    "rated_kva": a.rated_kva, "rated_a": a.rated_a, "voltage_kv": a.voltage_kv}, "thresholds": svc.thresholds_payload(lim),
                     "fields": [{"key": k, **svc.FIELD_META.get(k, {})} for k in svc.DISPLAY_FIELDS if k in v["values"] or k in v["derived"]]})


@router.get("/trend")
def trend(asset_id: str, fields: str = Query("v_pu,p_kw,loading_pct"), range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"),
          to: Optional[datetime] = None, bucket: str = "auto", minmax: bool = False, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Historical trend of RMS fields with the limit lines for each field."""
    ok = db.scalar(select(Asset.asset_id).where(Asset.asset_id == asset_id, Asset.deleted_at.is_(None), scope_cond(db, user)))
    if not ok:
        raise not_found(f"asset '{asset_id}' not found", "asset_not_found")
    f, t = repo.resolve_range(db, range, frm, to)
    fl = _csv(fields)
    res = repo.series(db, asset_id, fl, f, t, bucket, "avg", minmax)
    lim = limits_from_settings()
    return FastJSON({**res, "bands": {k: svc.bands_for(k, lim) for k in fl}, "meta": {k: svc.FIELD_META.get(k, {}) for k in fl}, "data_class": "measured"})


@router.get("/compare")
def compare(field: str = "p_kw", asset_ids: Optional[str] = None, asset_type: Optional[str] = None, substation_id: Optional[str] = None,
            feeder_id: Optional[str] = None, limit: int = Query(12, ge=1, le=60), range: Optional[str] = Query("24h"),
            frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, bucket: str = "auto",
            user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Asset-wise / feeder-wise / substation-wise comparison of one parameter over time."""
    ids = _csv(asset_ids)
    if not ids:
        if not asset_type:
            raise unprocessable("Provide asset_ids or asset_type (+ optional substation_id / feeder_id)", "missing_selector")
        conds = asset_filters(db, user, types=asset_type, substation_id=substation_id, feeder_id=feeder_id)
        ids = list(db.scalars(select(Asset.asset_id).where(*conds).order_by(Asset.asset_id).limit(limit)))
    if not ids:
        raise not_found("No matching assets", "asset_not_found")
    f, t = repo.resolve_range(db, range, frm, to)
    res = repo.compare(db, ids[:limit], field, f, t, bucket)
    return FastJSON({**res, "bands": svc.bands_for(field, limits_from_settings()), "meta": svc.FIELD_META.get(field, {}), "data_class": "measured"})


@router.get("/rank")
def rank(field: str = "loading_pct", asset_type: str = "feeder", group_by: str = Query("asset", pattern="^(asset|feeder|substation)$"), order: str = "desc",
         limit: int = Query(15, ge=1, le=200), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Ranking of the latest value of ``field`` by asset, or summed/averaged per feeder or substation (substation-wise comparison)."""
    lim = limits_from_settings()
    items = repo.latest(db, asset_type=asset_type, scope_cond=scoped_filter(db, user), limit=5000)
    ids = [i["asset_id"] for i in items]
    meta = {a.asset_id: a for a in db.scalars(select(Asset).where(Asset.asset_id.in_(ids))).all()} if ids else {}
    agg: dict[str, list[float]] = {}
    for it in items:
        v = (it.get("values") or {}).get(field)
        if v is None or it.get("stale"):
            continue
        a = meta.get(it["asset_id"])
        key = it["asset_id"] if group_by == "asset" else ((a.feeder_id if group_by == "feeder" else a.substation_id) if a else None)
        if key:
            agg.setdefault(key, []).append(float(v))
    rows = []
    for k, vals in agg.items():
        val = sum(vals) if field in SUM_FIELDS and group_by != "asset" else sum(vals) / len(vals)
        cl = svc.classify_values({field: val}, asset_type, lim).get(field, "unknown")
        rows.append({"id": k, "value": val, "n": len(vals), "class": cl, "color": svc.colour_for(cl, lim) if cl != "unknown" else lim.colours["no_comm"]})
    rows.sort(key=lambda r: r["value"], reverse=(order != "asc"))
    return {"field": field, "asset_type": asset_type, "group_by": group_by, "aggregation": "sum" if field in SUM_FIELDS and group_by != "asset" else "mean",
            "items": rows[:limit], "meta": svc.FIELD_META.get(field, {}), "data_class": "measured"}
