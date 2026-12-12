from __future__ import annotations

from datetime import datetime, timezone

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
from app.modules.telemetry import repository as repo

router = APIRouter(prefix="/telemetry", tags=["telemetry"])
_read = require_any("telemetry:read", "dashboard:read")


def _csv(v: str | None) -> list[str]:
    return [x.strip() for x in v.split(",") if x.strip()] if v else []


def _enforce_scope(db: Session, user: Principal, ids: list[str]) -> None:
    """Scoped users may only read assets inside their org unit."""
    if scope_unit_ids(db, user) is None:
        return
    ok = set(db.scalars(select(Asset.asset_id).where(Asset.asset_id.in_(ids), scoped_filter(db, user), Asset.deleted_at.is_(None))))
    missing = [i for i in ids if i not in ok]
    if missing:
        raise not_found(f"Asset(s) not found: {', '.join(missing)}", "asset_not_found")


@router.get("/latest")
def latest(
    asset_ids: str | None = Query(None, description="comma separated"), asset_type: str | None = None,
    substation_id: str | None = None, feeder_id: str | None = None, limit: int = Query(500, ge=1, le=5000),
    user: Principal = Depends(_read), db: Session = Depends(get_db),
):
    items = repo.latest(db, asset_ids=_csv(asset_ids) or None, asset_type=asset_type, substation_id=substation_id, feeder_id=feeder_id,
                        scope_cond=scoped_filter(db, user), limit=limit)
    return {"items": items, "total": len(items), "as_of": datetime.now(timezone.utc), "data_class": "measured", "source": "telemetry_latest",
            "stale_after_s": ss.get_setting("telemetry.stale_after_s")}


@router.get("/series")
def series(
    asset_id: str, fields: str = Query(..., description="comma separated, e.g. p_kw,v_pu"),
    range: str | None = Query(None), frm: datetime | None = Query(None, alias="from"), to: datetime | None = None,
    bucket: str = "auto", agg: str = "avg", minmax: bool = False,
    user: Principal = Depends(_read), db: Session = Depends(get_db),
):
    _enforce_scope(db, user, [asset_id])
    f, t = repo.resolve_range(db, range, frm, to)
    return repo.series(db, asset_id, _csv(fields), f, t, bucket, agg, minmax)


@router.get("/compare")
def compare(
    field: str = "p_kw", asset_ids: str | None = None, asset_type: str | None = None, substation_id: str | None = None,
    feeder_id: str | None = None, limit: int = Query(20, ge=1, le=100),
    range: str | None = Query(None), frm: datetime | None = Query(None, alias="from"), to: datetime | None = None, bucket: str = "auto",
    user: Principal = Depends(_read), db: Session = Depends(get_db),
):
    """Asset-wise / feeder-wise / substation-wise comparison of one measurement over time."""
    ids = _csv(asset_ids)
    if not ids:
        if not asset_type:
            raise unprocessable("Provide asset_ids or asset_type (+ optional substation_id / feeder_id)", "missing_selector")
        conds = asset_filters(db, user, types=asset_type, substation_id=substation_id, feeder_id=feeder_id)
        ids = list(db.scalars(select(Asset.asset_id).where(*conds).order_by(Asset.asset_id).limit(limit)))
    else:
        _enforce_scope(db, user, ids)
    if not ids:
        raise not_found("No matching assets", "asset_not_found")
    f, t = repo.resolve_range(db, range, frm, to)
    return repo.compare(db, ids[:limit], field, f, t, bucket)


@router.get("/coverage")
def coverage(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return {**repo.coverage(db), "data_class": "measured"}


@router.get("/fields")
def fields(user: Principal = Depends(_read)):
    from app.models.telemetry import CUMULATIVE_COLUMNS, VALUE_COLUMNS

    return {"fields": list(VALUE_COLUMNS), "cumulative": sorted(CUMULATIVE_COLUMNS), "buckets": sorted(repo.BUCKETS), "ranges": sorted(repo.RANGES)}
