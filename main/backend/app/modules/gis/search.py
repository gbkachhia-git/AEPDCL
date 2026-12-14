"""Map search: asset id / name / feeder / substation / locality (org units) / consumers → ranked results with coordinates."""
from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import descendant_unit_ids
from app.core.principal import Principal
from app.models.assets import Asset, Consumer, OrgUnit
from app.modules.assets.service import asset_filters
from app.modules.gis import features as F

# zoom to use when flying to a single point of a given type
FOCUS_ZOOM = {"substation": 15, "power_transformer": 17, "busbar": 17, "grid_source": 16, "capacitor_bank": 17, "feeder": 14, "distribution_transformer": 17,
              "switch": 17, "circuit_breaker": 17, "isolator": 17, "smart_meter": 18, "consumer": 18, "solar_pv": 16, "bess": 16, "wind": 16, "other_der": 16}


def _rank(a: Asset, q: str) -> int:
    ql, aid, name = q.lower(), a.asset_id.lower(), (a.name or "").lower()
    if aid == ql:
        return 0
    if aid.startswith(ql):
        return 1
    if name.startswith(ql):
        return 2
    if ql in aid:
        return 3
    if ql in name:
        return 4
    return 5   # matched through feeder / substation / locality text


def _asset_result(a: Asset, rank: int) -> dict[str, Any]:
    g = F.geometry_of(a)
    bbox = None
    if a.min_lon is not None and a.max_lon is not None and (a.min_lon != a.max_lon or a.min_lat != a.max_lat):
        bbox = [a.min_lon, a.min_lat, a.max_lon, a.max_lat]
    pt = F.anchor_of(a)
    return {"kind": "asset", "id": a.asset_id, "asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name,
            "feeder_id": a.feeder_id, "substation_id": a.substation_id, "lat": pt[1] if pt else a.lat, "lon": pt[0] if pt else a.lon,
            "bbox": bbox, "geometry_type": g["type"] if g else None, "zoom": FOCUS_ZOOM.get(a.asset_type, 16), "rank": rank,
            "label": f"{a.asset_id} · {a.name}"}


def search(db: Session, user: Principal, q: str, limit: int = 20, types: str | None = None) -> dict[str, Any]:
    q = (q or "").strip()
    if not q:
        return {"query": q, "items": []}
    conds = asset_filters(db, user, q=q, types=types)
    ql = q.lower()
    rank_sql = case((func.lower(Asset.asset_id) == ql, 0), (Asset.asset_id.ilike(f"{q}%"), 1), (Asset.name.ilike(f"{q}%"), 2),
                    (Asset.asset_id.ilike(f"%{q}%"), 3), (Asset.name.ilike(f"%{q}%"), 4), else_=5)
    # keep the search map-relevant: points/lines with a location; type priority breaks ties (substations/feeders first)
    prio = case((Asset.asset_type == "substation", 0), (Asset.asset_type == "feeder", 1), (Asset.asset_type == "distribution_transformer", 2), else_=3)
    rows = db.scalars(select(Asset).where(*conds).order_by(rank_sql, prio, Asset.asset_id).limit(limit)).all()
    items = [_asset_result(a, _rank(a, q)) for a in rows]
    # localities: org units by name → bbox of the assets underneath
    if len(items) < limit and not types:
        from app.modules.assets.constants import ORG_LEVELS
        from app.modules.assets.orgref import load_index

        lvl_rank = case(*[(OrgUnit.level == lv, i) for i, lv in enumerate(ORG_LEVELS)], else_=99)
        found_units = list(db.scalars(select(OrgUnit).where(OrgUnit.name.ilike(f"%{q}%") | OrgUnit.unit_id.ilike(f"%{q}%")).order_by(lvl_rank, OrgUnit.unit_id).limit(5)))
        idx = load_index(db)
        ref = idx.resolve(q)  # ordinal alias ("Zone 1", "Region 1") or a name without the level word
        if ref.status == "found" and all(u.unit_id != ref.unit["unit_id"] for u in found_units):
            extra = db.scalar(select(OrgUnit).where(OrgUnit.unit_id == ref.unit["unit_id"]))
            if extra is not None:
                found_units.insert(0, extra)
        for ou in found_units[:6]:
            ids = descendant_unit_ids(db, ou.id)
            agg = db.execute(select(func.min(Asset.min_lon), func.min(Asset.min_lat), func.max(Asset.max_lon), func.max(Asset.max_lat), func.count())
                             .where(Asset.org_unit_id.in_(ids), Asset.deleted_at.is_(None), Asset.min_lon.isnot(None))).one()
            if agg[4]:
                items.append({"kind": "org_unit", "id": ou.unit_id, "asset_id": None, "asset_type": ou.level, "name": ou.name, "feeder_id": None,
                              "substation_id": None, "lat": (agg[1] + agg[3]) / 2, "lon": (agg[0] + agg[2]) / 2, "bbox": [agg[0], agg[1], agg[2], agg[3]],
                              "geometry_type": "area", "zoom": None, "rank": 6, "label": f"{ou.name} ({idx.labels.get(ou.level, ou.level)}) · {agg[4]} assets"})
    # consumers (by id / name / meter) → fly to the consumer, select its meter/consumer asset
    if len(items) < limit and (not types or "consumer" in types):
        like = f"%{q}%"
        for c in db.scalars(select(Consumer).where(or_(Consumer.consumer_id.ilike(like), Consumer.name.ilike(like), Consumer.meter_id.ilike(like)))
                            .order_by(Consumer.consumer_id).limit(max(0, limit - len(items)))):
            if c.lat is None or c.lon is None:
                continue
            items.append({"kind": "consumer", "id": c.consumer_id, "asset_id": c.consumer_id, "asset_type": "consumer", "name": c.name or c.consumer_id,
                          "feeder_id": c.feeder_id, "substation_id": c.substation_id, "lat": c.lat, "lon": c.lon, "bbox": None, "geometry_type": "Point",
                          "zoom": 18, "rank": 7, "label": f"{c.consumer_id} · {c.name or ''} ({c.category or 'consumer'})"})
    items.sort(key=lambda r: (r["rank"], r["asset_type"] != "substation", r["id"]))
    return {"query": q, "items": items[:limit]}


def extent(db: Session, user: Principal) -> dict[str, Any]:
    conds = asset_filters(db, user)
    agg = db.execute(select(func.min(Asset.min_lon), func.min(Asset.min_lat), func.max(Asset.max_lon), func.max(Asset.max_lat), func.count())
                     .where(*conds, Asset.min_lon.isnot(None))).one()
    by_type = dict(db.execute(select(Asset.asset_type, func.count()).where(*conds).group_by(Asset.asset_type)).all())
    if not agg[4]:
        return {"bbox": None, "center": None, "count": 0, "by_type": by_type}
    return {"bbox": [agg[0], agg[1], agg[2], agg[3]], "center": [(agg[0] + agg[2]) / 2, (agg[1] + agg[3]) / 2], "count": agg[4], "by_type": by_type}
