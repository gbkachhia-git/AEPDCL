"""Asset registry, connectivity, hierarchy, org units, maintenance, consumers, GeoJSON, bulk upsert."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import PageParams, descendant_unit_ids, page_response, require, require_any, scope_unit_ids
from app.core.errors import conflict, not_found, unprocessable
from app.core.principal import Principal
from app.models.assets import Asset, Consumer, OrgUnit
from app.models.security import User
from app.modules.assets import bulk, connectivity, geo, hierarchy
from app.modules.assets import service as svc
from app.modules.assets.constants import ORG_LEVEL_RANK
from app.modules.assets.schemas import (
    AssetCreate, AssetUpdate, BulkUpsertIn, ConnectionIn, MaintenanceIn, MaintenanceUpdate, OrgUnitIn, OrgUnitUpdate, StateIn, SwitchIn,
)

router = APIRouter(tags=["assets"])
_read = require("assets:read")


# ================================================================== assets
@router.get("/assets")
def list_assets(
    type: str | None = Query(None, description="asset_type, comma separated"), substation_id: str | None = None, feeder_id: str | None = None,
    org_unit: str | None = None, status: str | None = None, q: str | None = None, bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    parent: str | None = None, container: str | None = None, health_below: float | None = None, source_system: str | None = None,
    sort: str = "asset_id", p: PageParams = Depends(), user: Principal = Depends(_read), db: Session = Depends(get_db),
):
    items, total = svc.list_assets(db, user, p.offset, p.page_size, sort, types=type, substation_id=substation_id, feeder_id=feeder_id, org_unit=org_unit,
                                   status=status, q=q, bbox=bbox, parent=parent, container=container, health_below=health_below, source_system=source_system)
    return page_response(items, total, p)


@router.get("/assets/summary")
def assets_summary(user: Principal = Depends(require_any("assets:read", "dashboard:read")), db: Session = Depends(get_db)):
    return svc.summary(db, user)


@router.get("/assets/search")
def search_assets(q: str = Query(..., min_length=1), limit: int = Query(20, ge=1, le=100), type: str | None = None,
                  user: Principal = Depends(require_any("assets:read", "gis:read")), db: Session = Depends(get_db)):
    return {"items": svc.search_assets(db, user, q, limit, type), "query": q}


@router.get("/assets/geojson")
def assets_geojson(
    type: str | None = None, bbox: str | None = None, substation_id: str | None = None, feeder_id: str | None = None,
    include_telemetry: bool = False, limit: int = Query(5000, ge=1, le=20000),
    user: Principal = Depends(require_any("gis:read", "assets:read")), db: Session = Depends(get_db),
):
    return geo.feature_collection(db, user, types=type, bbox=bbox, substation_id=substation_id, feeder_id=feeder_id,
                                  include_telemetry=include_telemetry, limit=limit)


@router.post("/assets/bulk-upsert")
def bulk_upsert(body: BulkUpsertIn, user: Principal = Depends(require("integration:manage")), db: Session = Depends(get_db)):
    """Idempotent sync endpoint for the Integration Hub (GIS / asset-management connectors)."""
    return bulk.bulk_upsert(db, user, body.model_dump())


@router.post("/assets", status_code=201)
def create_asset(body: AssetCreate, user: Principal = Depends(require("assets:write")), db: Session = Depends(get_db)):
    a = svc.create_asset(db, user, body.model_dump(exclude_unset=True) | {"asset_id": body.asset_id, "asset_type": body.asset_type, "name": body.name})
    return svc.asset_out(a, svc.org_map(db))


@router.get("/assets/{asset_id}")
def get_asset(asset_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return svc.asset_detail(db, user, asset_id)


@router.put("/assets/{asset_id}")
def update_asset(asset_id: str, body: AssetUpdate, user: Principal = Depends(require("assets:write")), db: Session = Depends(get_db)):
    a = svc.update_asset(db, user, asset_id, body.model_dump(exclude_unset=True))
    return svc.asset_out(a, svc.org_map(db))


@router.delete("/assets/{asset_id}")
def delete_asset(asset_id: str, force: bool = False, user: Principal = Depends(require("assets:delete")), db: Session = Depends(get_db)):
    return svc.delete_asset(db, user, asset_id, force)


@router.get("/assets/{asset_id}/history")
def asset_history(asset_id: str, p: PageParams = Depends(), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    items, total = svc.history_list(db, user, asset_id, p.offset, p.page_size)
    return page_response(items, total, p)


@router.get("/assets/{asset_id}/upstream")
def upstream(asset_id: str, depth: int = Query(50, ge=1, le=200), include_open: bool = False,
             user: Principal = Depends(_read), db: Session = Depends(get_db)):
    svc.get_active(db, asset_id, user)
    t = connectivity.traverse(db, asset_id, "up", depth, include_open)
    t.pop("_has_parent", None)
    return t


@router.get("/assets/{asset_id}/downstream")
def downstream(asset_id: str, depth: int = Query(50, ge=1, le=200), include_open: bool = False,
               user: Principal = Depends(_read), db: Session = Depends(get_db)):
    svc.get_active(db, asset_id, user)
    t = connectivity.traverse(db, asset_id, "down", depth, include_open)
    t.pop("_has_parent", None)
    return t


@router.get("/assets/{asset_id}/impact")
def impact(asset_id: str, include_open: bool = False, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Everything (assets + consumers) that depends on this asset — used by outage analysis and the agents."""
    svc.get_active(db, asset_id, user)
    return connectivity.impact(db, asset_id, include_open)


@router.get("/assets/{asset_id}/source")
def source_path(asset_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Is the asset energised, and from which root(s) (follows closed switches only)."""
    svc.get_active(db, asset_id, user)
    return connectivity.upstream_roots(db, asset_id)


@router.get("/assets/{asset_id}/connections")
def asset_connections(asset_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    svc.get_active(db, asset_id, user)
    items, _ = connectivity.list_connections(db, asset_id, None, 0, 1000)
    return {"items": items}


@router.post("/assets/{asset_id}/switch")
def switch(asset_id: str, body: SwitchIn, user: Principal = Depends(require_any("assets:connectivity", "ops:switch")), db: Session = Depends(get_db)):
    """Operate a breaker/isolator/switch in the network *model* (does not command field equipment)."""
    svc.get_active(db, asset_id, user)
    return connectivity.switch_asset(db, user, asset_id, body.action, body.allow_parallel, body.reason)


# ---- maintenance
@router.get("/assets/{asset_id}/maintenance")
def asset_maintenance(asset_id: str, status: str | None = None, p: PageParams = Depends(), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    items, total = svc.maintenance_list(db, user, asset_id, status, p.offset, p.page_size)
    return page_response(items, total, p)


@router.post("/assets/{asset_id}/maintenance", status_code=201)
def add_maintenance(asset_id: str, body: MaintenanceIn, user: Principal = Depends(require("assets:write")), db: Session = Depends(get_db)):
    return svc.maint_out(svc.add_maintenance(db, user, asset_id, body.model_dump(exclude={"ts"})))


@router.get("/maintenance")
def list_maintenance(status: str | None = None, p: PageParams = Depends(), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    items, total = svc.maintenance_list(db, user, None, status, p.offset, p.page_size)
    return page_response(items, total, p)


@router.put("/maintenance/{mid}")
def update_maintenance(mid: int, body: MaintenanceUpdate, user: Principal = Depends(require("assets:write")), db: Session = Depends(get_db)):
    return svc.maint_out(svc.update_maintenance(db, user, mid, body.model_dump(exclude_unset=True)))


@router.delete("/maintenance/{mid}")
def delete_maintenance(mid: int, user: Principal = Depends(require("assets:write")), db: Session = Depends(get_db)):
    svc.delete_maintenance(db, user, mid)
    return {"ok": True}


# ================================================================== connectivity
@router.get("/connections")
def list_connections(asset_id: str | None = None, connection_type: str | None = None, p: PageParams = Depends(),
                     user: Principal = Depends(_read), db: Session = Depends(get_db)):
    items, total = connectivity.list_connections(db, asset_id, connection_type, p.offset, p.page_size)
    return page_response(items, total, p)


@router.post("/connections/validate")
def validate_connection(body: ConnectionIn, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Dry-run: validates a prospective connection against the grid rules without saving it."""
    return connectivity.validate_connection(db, body.from_asset_id, body.to_asset_id, body.connection_type, body.normally_open)


@router.post("/connections", status_code=201)
def create_connection(body: ConnectionIn, user: Principal = Depends(require("assets:connectivity")), db: Session = Depends(get_db)):
    c, report = connectivity.create_connection(db, user, body.model_dump(exclude_unset=True) | {"connection_type": body.connection_type,
                                                                                                "from_asset_id": body.from_asset_id, "to_asset_id": body.to_asset_id})
    return {**connectivity.conn_out(c), "validation": report}


@router.delete("/connections/{cid}")
def delete_connection(cid: int, user: Principal = Depends(require("assets:connectivity")), db: Session = Depends(get_db)):
    connectivity.delete_connection(db, user, cid)
    return {"ok": True}


@router.post("/connections/{cid}/state")
def connection_state(cid: int, body: StateIn, user: Principal = Depends(require_any("assets:connectivity", "ops:switch")), db: Session = Depends(get_db)):
    return connectivity.set_connection_state(db, user, cid, body.state, body.allow_parallel, body.reason)


# ================================================================== hierarchy & org units
@router.get("/hierarchy/tree")
def hierarchy_tree(root: str | None = Query(None, description="org unit_id or asset_id; default = top level"), depth: int = Query(2, ge=0, le=8),
                   limit: int = Query(500, ge=1, le=5000), user: Principal = Depends(require_any("assets:read", "dashboard:read")), db: Session = Depends(get_db)):
    return {"nodes": hierarchy.build_tree(db, user, root, depth, limit), "depth": depth, "level_labels": svc.level_labels(db),
            "data_class": "measured", "source": "asset registry"}


def _unit_out(u: OrgUnit, parent_unit: str | None) -> dict:
    return {"unit_id": u.unit_id, "name": u.name, "level": u.level, "parent_unit_id": parent_unit, "attrs": u.attrs or {}}


@router.get("/org-units")
def list_org_units(level: str | None = None, parent: str | None = None, user: Principal = Depends(require_any("assets:read", "dashboard:read")),
                   db: Session = Depends(get_db)):
    units = {u.id: u for u in db.scalars(select(OrgUnit))}
    scope = scope_unit_ids(db, user)
    items = [_unit_out(u, units[u.parent_id].unit_id if u.parent_id in units else None) for u in units.values()
             if (scope is None or u.id in scope) and (not level or u.level == level) and
             (not parent or (u.parent_id in units and units[u.parent_id].unit_id == parent))]
    return {"items": sorted(items, key=lambda x: (ORG_LEVEL_RANK.get(x["level"], 99), x["unit_id"])), "level_labels": svc.level_labels(db)}


def _parent_id(db: Session, unit_id: str | None) -> int | None:
    if not unit_id:
        return None
    p = db.scalar(select(OrgUnit).where(OrgUnit.unit_id == unit_id))
    if p is None:
        raise unprocessable(f"Unknown parent unit '{unit_id}'", "unknown_org_unit")
    return p.id


@router.post("/org-units", status_code=201)
def create_org_unit(body: OrgUnitIn, user: Principal = Depends(require("assets:write")), db: Session = Depends(get_db)):
    if db.scalar(select(OrgUnit.id).where(OrgUnit.unit_id == body.unit_id)):
        raise conflict(f"Org unit '{body.unit_id}' already exists", "org_unit_exists")
    u = OrgUnit(unit_id=body.unit_id, name=body.name, level=body.level, parent_id=_parent_id(db, body.parent_unit_id), attrs=body.attrs)
    db.add(u)
    db.flush()
    audit.record(db, user, "org_unit.create", "org_unit", u.unit_id, after=body.model_dump())
    db.commit()
    return _unit_out(u, body.parent_unit_id)


@router.put("/org-units/{unit_id}")
def update_org_unit(unit_id: str, body: OrgUnitUpdate, user: Principal = Depends(require("assets:write")), db: Session = Depends(get_db)):
    u = db.scalar(select(OrgUnit).where(OrgUnit.unit_id == unit_id))
    if u is None:
        raise not_found("Org unit not found", "org_unit_not_found")
    before = {"name": u.name, "parent_id": u.parent_id, "attrs": u.attrs}
    fields = body.model_fields_set
    if "name" in fields and body.name:
        u.name = body.name
    if "attrs" in fields:
        u.attrs = body.attrs
    if "parent_unit_id" in fields:
        new_parent = _parent_id(db, body.parent_unit_id)
        if new_parent is not None and new_parent in descendant_unit_ids(db, u.id):
            raise unprocessable("A unit cannot be moved under itself or its descendants", "invalid_parent")
        u.parent_id = new_parent
    audit.record(db, user, "org_unit.update", "org_unit", unit_id, before=before, after=body.model_dump(exclude_unset=True))
    db.commit()
    return _unit_out(u, body.parent_unit_id if "parent_unit_id" in fields else None)


@router.delete("/org-units/{unit_id}")
def delete_org_unit(unit_id: str, user: Principal = Depends(require("assets:delete")), db: Session = Depends(get_db)):
    u = db.scalar(select(OrgUnit).where(OrgUnit.unit_id == unit_id))
    if u is None:
        raise not_found("Org unit not found", "org_unit_not_found")
    n_kids = db.scalar(select(func.count()).select_from(OrgUnit).where(OrgUnit.parent_id == u.id)) or 0
    n_assets = db.scalar(select(func.count()).select_from(Asset).where(Asset.org_unit_id == u.id, Asset.deleted_at.is_(None))) or 0
    n_users = db.scalar(select(func.count()).select_from(User).where(User.scope_org_unit_id == u.id)) or 0
    if n_kids or n_assets or n_users:
        raise conflict("Org unit is in use", "org_unit_in_use", {"child_units": n_kids, "assets": n_assets, "scoped_users": n_users})
    db.delete(u)
    audit.record(db, user, "org_unit.delete", "org_unit", unit_id)
    db.commit()
    return {"ok": True}


# ================================================================== consumers
def _consumer_out(c: Consumer) -> dict:
    return {"consumer_id": c.consumer_id, "name": c.name, "category": c.category, "tariff": c.tariff, "connected_load_kw": c.connected_load_kw,
            "dt_id": c.dt_id, "feeder_id": c.feeder_id, "substation_id": c.substation_id, "meter_id": c.meter_id, "lat": c.lat, "lon": c.lon,
            "status": c.status, "attrs": c.attrs or {}}


@router.get("/consumers")
def list_consumers(q: str | None = None, category: str | None = None, dt_id: str | None = None, feeder_id: str | None = None,
                   substation_id: str | None = None, p: PageParams = Depends(), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    stmt = select(Consumer)
    if scope_unit_ids(db, user) is not None:
        stmt = stmt.where(Consumer.substation_id.in_(select(Asset.asset_id).where(svc.scoped_filter(db, user), Asset.asset_type == "substation")))
    for col, v in ((Consumer.category, category), (Consumer.dt_id, dt_id), (Consumer.feeder_id, feeder_id), (Consumer.substation_id, substation_id)):
        if v:
            stmt = stmt.where(col == v)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Consumer.consumer_id.ilike(like), Consumer.name.ilike(like), Consumer.meter_id.ilike(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Consumer.consumer_id).offset(p.offset).limit(p.page_size)).all()
    return page_response([_consumer_out(c) for c in rows], total, p)


@router.get("/consumers/{consumer_id}")
def get_consumer(consumer_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    c = db.scalar(select(Consumer).where(Consumer.consumer_id == consumer_id))
    if c is None:
        raise not_found("Consumer not found", "consumer_not_found")
    return _consumer_out(c)
