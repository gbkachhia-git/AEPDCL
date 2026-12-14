"""Asset registry service: CRUD, history, soft delete, search, summary, maintenance."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.deps import descendant_unit_ids, scope_unit_ids
from app.core.errors import ApiError, conflict, not_found, unprocessable
from app.core.principal import Principal
from app.models.assets import Asset, AssetConnection, AssetHistory, Consumer, MaintenanceRecord, OrgUnit
from app.modules.assets.constants import DER_TYPES, LT_TYPES, SWITCH_TYPES, TYPE_RANK

EDITABLE = (
    "name", "org_unit_id", "substation_id", "feeder_id", "parent_asset_id", "voltage_kv", "rated_kva", "rated_a",
    "rated_kw", "phases", "lat", "lon", "geojson", "status", "health_score", "source_system", "external_id",
    "attrs", "commissioned_on", "switch_state",
)
_GEO_TYPES = {"Point", "LineString", "MultiLineString", "Polygon", "MultiPoint", "MultiPolygon"}


# ------------------------------------------------------------------ geometry / containment helpers
def _flatten_coords(c: Any) -> Iterable[tuple[float, float]]:
    if isinstance(c, (list, tuple)) and len(c) >= 2 and all(isinstance(x, (int, float)) for x in c[:2]):
        yield float(c[0]), float(c[1])
    elif isinstance(c, (list, tuple)):
        for item in c:
            yield from _flatten_coords(item)


def validate_geojson(g: dict | None) -> None:
    if g is None:
        return
    if g.get("type") not in _GEO_TYPES or "coordinates" not in g:
        raise unprocessable("geojson must be a GeoJSON geometry (Point/LineString/Polygon…) with coordinates", "invalid_geojson")
    pts = list(_flatten_coords(g["coordinates"]))
    if not pts:
        raise unprocessable("geojson has no coordinates", "invalid_geojson")
    for lon, lat in pts:
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise unprocessable("geojson coordinates must be [lon, lat] within WGS84 range", "invalid_geojson")


def geom_bbox(lat, lon, geojson) -> tuple[float, float, float, float] | None:
    pts = list(_flatten_coords(geojson["coordinates"])) if geojson and "coordinates" in geojson else []
    if lat is not None and lon is not None:
        pts.append((float(lon), float(lat)))
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def compute_container(asset_type: str, substation_id, feeder_id, parent_asset_id, ptype_of: Callable[[str], str | None]) -> str | None:
    """Containment parent used by the hierarchy tree (DISCOM→…→substation→feeder→DT→meters)."""
    if asset_type == "substation":
        return None
    if asset_type == "feeder":
        return substation_id
    if asset_type in LT_TYPES and parent_asset_id:
        return parent_asset_id
    if asset_type in DER_TYPES and parent_asset_id and ptype_of(parent_asset_id) in ("distribution_transformer", "lt_feeder"):
        return parent_asset_id
    return feeder_id or substation_id or parent_asset_id


def _ptype_lookup(db: Session) -> Callable[[str], str | None]:
    def f(aid: str) -> str | None:
        return db.scalar(select(Asset.asset_type).where(Asset.asset_id == aid))
    return f


def apply_geometry(a: Asset) -> None:
    box = geom_bbox(a.lat, a.lon, a.geojson)
    a.min_lon, a.min_lat, a.max_lon, a.max_lat = box if box else (None, None, None, None)


def org_map(db: Session) -> dict[int, OrgUnit]:
    return {o.id: o for o in db.scalars(select(OrgUnit))}


def resolve_org_unit(db: Session, unit_id: str | None) -> int | None:
    if not unit_id:
        return None
    ou = db.scalar(select(OrgUnit).where(OrgUnit.unit_id == unit_id))
    if ou is None:
        raise unprocessable(f"Unknown org unit '{unit_id}'", "unknown_org_unit")
    return ou.id


def snapshot(a: Asset) -> dict[str, Any]:
    d = {k: getattr(a, k) for k in EDITABLE}
    d.update(asset_id=a.asset_id, asset_type=a.asset_type, container_id=a.container_id)
    return d


def asset_out(a: Asset, orgs: dict[int, OrgUnit] | None = None) -> dict[str, Any]:
    ou = orgs.get(a.org_unit_id) if orgs and a.org_unit_id else None
    return {
        "asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name,
        "org_unit": ou.unit_id if ou else None, "org_unit_name": ou.name if ou else None,
        "substation_id": a.substation_id, "feeder_id": a.feeder_id, "parent_asset_id": a.parent_asset_id,
        "container_id": a.container_id, "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva, "rated_a": a.rated_a,
        "rated_kw": a.rated_kw, "phases": a.phases, "lat": a.lat, "lon": a.lon, "geojson": a.geojson,
        "status": a.status, "switch_state": a.switch_state, "health_score": a.health_score,
        "health_status": ss.classify_health(a.health_score), "source_system": a.source_system,
        "external_id": a.external_id, "attrs": a.attrs or {}, "commissioned_on": a.commissioned_on,
        "created_at": a.created_at, "updated_at": a.updated_at,
    }


def add_history(db: Session, actor: Principal | str | None, asset_id: str, action: str, before=None, after=None, note: str | None = None) -> None:
    aid, aname = (actor.id, actor.username) if isinstance(actor, Principal) else (None, actor)
    db.add(AssetHistory(asset_id=asset_id, actor_id=aid, actor_name=aname, action=action,
                        before=audit.jsonable(before), after=audit.jsonable(after), note=note))


def get_active(db: Session, asset_id: str, user: Principal | None = None) -> Asset:
    a = db.scalar(select(Asset).where(Asset.asset_id == asset_id, Asset.deleted_at.is_(None)))
    if a is None:
        raise not_found(f"Asset '{asset_id}' not found", "asset_not_found")
    if user is not None:
        scope = scope_unit_ids(db, user)
        if scope is not None and a.org_unit_id not in scope:
            raise not_found(f"Asset '{asset_id}' not found", "asset_not_found")
    return a


def _diff(before: dict, after: dict) -> tuple[dict, dict]:
    b, a = {}, {}
    for k in after:
        if before.get(k) != after.get(k):
            b[k], a[k] = before.get(k), after.get(k)
    return b, a


# ------------------------------------------------------------------ create / update / delete
def create_asset(db: Session, actor: Principal, data: dict[str, Any]) -> Asset:
    validate_geojson(data.get("geojson"))
    existing = db.scalar(select(Asset).where(Asset.asset_id == data["asset_id"]))
    if existing is not None and existing.deleted_at is None:
        raise conflict(f"Asset '{data['asset_id']}' already exists", "asset_exists")
    sw = data.get("switch_state")
    if sw and data["asset_type"] not in SWITCH_TYPES:
        raise unprocessable("switch_state is only valid for circuit_breaker, isolator and switch assets", "invalid_switch_state")
    org_id = resolve_org_unit(db, data.pop("org_unit", None))
    fields = {k: v for k, v in data.items() if k in EDITABLE or k in ("asset_id", "asset_type")}
    fields["org_unit_id"] = org_id
    if data["asset_type"] in SWITCH_TYPES and not sw:
        fields["switch_state"] = "closed"
    revived = existing is not None
    a = existing or Asset(asset_id=data["asset_id"], asset_type=data["asset_type"], name=data["name"])
    for k, v in fields.items():
        setattr(a, k, v)
    a.deleted_at = None
    a.status = a.status or "in_service"
    a.container_id = compute_container(a.asset_type, a.substation_id, a.feeder_id, a.parent_asset_id, _ptype_lookup(db))
    apply_geometry(a)
    if not revived:
        db.add(a)
    db.flush()
    add_history(db, actor, a.asset_id, "revive" if revived else "create", None, snapshot(a))
    audit.record(db, actor, "asset.revive" if revived else "asset.create", "asset", a.asset_id, after=snapshot(a))
    db.commit()
    return a


def update_asset(db: Session, actor: Principal, asset_id: str, changes: dict[str, Any]) -> Asset:
    a = get_active(db, asset_id, actor)
    if changes.get("asset_type") not in (None, a.asset_type):
        raise unprocessable("asset_type cannot be changed", "immutable_field")
    changes.pop("asset_type", None)
    if "geojson" in changes:
        validate_geojson(changes["geojson"])
    before = snapshot(a)
    if "org_unit" in changes:
        a.org_unit_id = resolve_org_unit(db, changes.pop("org_unit"))
    for k, v in changes.items():
        if k in EDITABLE and k != "switch_state":
            setattr(a, k, v)
    if "name" in changes and not a.name:
        raise unprocessable("name cannot be empty", "invalid_name")
    a.container_id = compute_container(a.asset_type, a.substation_id, a.feeder_id, a.parent_asset_id, _ptype_lookup(db))
    apply_geometry(a)
    after = snapshot(a)
    b, af = _diff(before, after)
    if b or af:
        add_history(db, actor, a.asset_id, "update", b, af)
        audit.record(db, actor, "asset.update", "asset", a.asset_id, before=b, after=af)
        a.updated_at = datetime.now(timezone.utc)
    db.commit()
    return a


def dependents(db: Session, asset_id: str) -> dict[str, Any]:
    children = list(db.scalars(select(Asset.asset_id).where(Asset.container_id == asset_id, Asset.deleted_at.is_(None)).limit(10)))
    n_children = db.scalar(select(func.count()).select_from(Asset).where(Asset.container_id == asset_id, Asset.deleted_at.is_(None))) or 0
    down = list(db.scalars(
        select(AssetConnection.to_asset_id).join(Asset, Asset.asset_id == AssetConnection.to_asset_id)
        .where(AssetConnection.from_asset_id == asset_id, Asset.deleted_at.is_(None)).limit(10)))
    n_down = db.scalar(
        select(func.count()).select_from(AssetConnection).join(Asset, Asset.asset_id == AssetConnection.to_asset_id)
        .where(AssetConnection.from_asset_id == asset_id, Asset.deleted_at.is_(None))) or 0
    return {"children": n_children, "downstream_connections": n_down, "sample_children": children, "sample_downstream": down}


def delete_asset(db: Session, actor: Principal, asset_id: str, force: bool = False) -> dict[str, Any]:
    a = get_active(db, asset_id, actor)
    dep = dependents(db, asset_id)
    if (dep["children"] or dep["downstream_connections"]) and not force:
        raise conflict(
            f"Asset has {dep['children']} contained asset(s) and {dep['downstream_connections']} downstream connection(s); "
            "re-home/disconnect them first or delete with force=true",
            "asset_has_dependents", dep,
        )
    if force and not actor.has("admin:config"):
        raise ApiError(403, "forbidden", "Forced deletion requires the admin:config permission", {"required": ["admin:config"]})
    before = snapshot(a)
    removed = db.execute(
        delete(AssetConnection).where(or_(AssetConnection.from_asset_id == asset_id, AssetConnection.to_asset_id == asset_id))
    ).rowcount
    db.execute(update(Asset).where(Asset.container_id == asset_id, Asset.deleted_at.is_(None)).values(container_id=None))
    a.deleted_at = datetime.now(timezone.utc)
    a.status = "out_of_service"
    add_history(db, actor, asset_id, "delete", before, None, note=f"force={force}; connections removed={removed}; orphaned children={dep['children']}")
    audit.record(db, actor, "asset.delete", "asset", asset_id, before=before, detail={"force": force, "connections_removed": removed, "orphaned": dep["children"]})
    db.commit()
    return {"ok": True, "asset_id": asset_id, "connections_removed": removed, "orphaned_children": dep["children"]}


# ------------------------------------------------------------------ queries
def parse_bbox(bbox: str | None) -> tuple[float, float, float, float] | None:
    if not bbox:
        return None
    try:
        x0, y0, x1, y1 = [float(v) for v in bbox.split(",")]
    except ValueError as e:
        raise unprocessable("bbox must be 'minLon,minLat,maxLon,maxLat'", "invalid_bbox") from e
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def scoped_filter(db: Session, user: Principal | None):
    scope = scope_unit_ids(db, user) if user else None
    return None if scope is None else Asset.org_unit_id.in_(scope)


def asset_filters(db: Session, user: Principal | None, *, types=None, substation_id=None, feeder_id=None, org_unit=None,
                  status=None, q=None, bbox=None, parent=None, container=None, health_below=None, source_system=None):
    conds = [Asset.deleted_at.is_(None)]
    sc = scoped_filter(db, user)
    if sc is not None:
        conds.append(sc)
    if types:
        conds.append(Asset.asset_type.in_([t.strip() for t in types.split(",") if t.strip()]))
    if substation_id:
        conds.append(Asset.substation_id == substation_id)
    if feeder_id:
        conds.append(Asset.feeder_id == feeder_id)
    if org_unit:
        ou = db.scalar(select(OrgUnit).where(OrgUnit.unit_id == org_unit))
        if ou is None:
            raise unprocessable(f"Unknown org unit '{org_unit}'", "unknown_org_unit")
        conds.append(Asset.org_unit_id.in_(descendant_unit_ids(db, ou.id)))
    if status:
        conds.append(Asset.status.in_([s.strip() for s in status.split(",")]))
    if parent:
        conds.append(Asset.parent_asset_id == parent)
    if container:
        conds.append(Asset.container_id == container)
    if source_system:
        conds.append(Asset.source_system == source_system)
    if health_below is not None:
        conds.append(Asset.health_score < health_below)
    box = parse_bbox(bbox)
    if box:
        x0, y0, x1, y1 = box
        conds.append(and_(Asset.max_lon >= x0, Asset.min_lon <= x1, Asset.max_lat >= y0, Asset.min_lat <= y1))
    if q:
        like = f"%{q.strip()}%"
        conds.append(or_(Asset.asset_id.ilike(like), Asset.name.ilike(like), Asset.feeder_id.ilike(like),
                         Asset.substation_id.ilike(like), Asset.external_id.ilike(like),
                         Asset.attrs["address"].as_string().ilike(like), Asset.attrs["locality"].as_string().ilike(like)))
    return conds


SORTS = {"asset_id": Asset.asset_id, "name": Asset.name, "asset_type": Asset.asset_type, "updated_at": Asset.updated_at,
         "health_score": Asset.health_score, "voltage_kv": Asset.voltage_kv, "rated_kva": Asset.rated_kva}


def list_assets(db: Session, user: Principal, offset: int, limit: int, sort: str = "asset_id", **filters) -> tuple[list[dict], int]:
    conds = asset_filters(db, user, **filters)
    total = db.scalar(select(func.count()).select_from(Asset).where(*conds)) or 0
    desc = sort.startswith("-")
    col = SORTS.get(sort.lstrip("-"), Asset.asset_id)
    rows = db.scalars(select(Asset).where(*conds).order_by(col.desc() if desc else col.asc(), Asset.id).offset(offset).limit(limit)).all()
    orgs = org_map(db)
    return [asset_out(a, orgs) for a in rows], total


def search_assets(db: Session, user: Principal, q: str, limit: int = 20, types: str | None = None) -> list[dict]:
    q = q.strip()
    if not q:
        return []
    conds = asset_filters(db, user, q=q, types=types)
    rank = case((func.lower(Asset.asset_id) == q.lower(), 0), (Asset.asset_id.ilike(f"{q}%"), 1), (Asset.name.ilike(f"{q}%"), 2), else_=3)
    rows = db.scalars(select(Asset).where(*conds).order_by(rank, Asset.asset_id).limit(limit)).all()
    out = [{"kind": "asset", "id": a.asset_id, "asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name,
            "feeder_id": a.feeder_id, "substation_id": a.substation_id, "lat": a.lat, "lon": a.lon} for a in rows]
    if len(out) < limit and (not types or "consumer" in types) and user.has_any("assets:read"):
        like = f"%{q}%"
        crow = db.scalars(select(Consumer).where(or_(Consumer.consumer_id.ilike(like), Consumer.name.ilike(like), Consumer.meter_id.ilike(like)))
                          .order_by(Consumer.consumer_id).limit(limit - len(out))).all()
        out += [{"kind": "consumer", "id": c.consumer_id, "asset_id": c.meter_id or c.dt_id, "asset_type": "consumer", "name": c.name or c.consumer_id,
                 "feeder_id": c.feeder_id, "substation_id": c.substation_id, "lat": c.lat, "lon": c.lon} for c in crow]
    return out


def summary(db: Session, user: Principal) -> dict[str, Any]:
    conds = asset_filters(db, user)
    by_type = dict(db.execute(select(Asset.asset_type, func.count()).where(*conds).group_by(Asset.asset_type)).all())
    by_status = dict(db.execute(select(Asset.status, func.count()).where(*conds).group_by(Asset.status)).all())
    scores = db.execute(select(Asset.health_score).where(*conds, Asset.health_score.isnot(None))).scalars().all()
    health: dict[str, int] = {}
    for s in scores:
        c = ss.classify_health(s)
        health[c] = health.get(c, 0) + 1
    rated = db.execute(
        select(Asset.asset_type, func.coalesce(func.sum(Asset.rated_kva), 0)).where(
            *conds, Asset.asset_type.in_(("power_transformer", "distribution_transformer"))).group_by(Asset.asset_type)).all()
    n_cons = db.scalar(select(func.count()).select_from(Consumer)) or 0
    return {
        "total": sum(by_type.values()), "by_type": by_type, "by_status": by_status, "health": health,
        "capacity_kva": {t: float(v) for t, v in rated}, "consumers": n_cons, "data_class": "measured", "source": "asset registry",
    }


def level_labels(db: Session) -> dict[str, str]:
    """Display name per org level. Defaults, overridden by the `level_labels` the simulator/GIS sync stored on the root unit."""
    from app.modules.assets.constants import ORG_LEVEL_LABELS
    out = dict(ORG_LEVEL_LABELS)
    for (attrs,) in db.execute(select(OrgUnit.attrs).where(OrgUnit.parent_id.is_(None))):
        got = (attrs or {}).get("level_labels")
        if isinstance(got, dict):
            out.update({k: str(v) for k, v in got.items() if k in out and v})
    return out


def org_path(db: Session, org_unit_id: int | None, orgs: dict[int, OrgUnit]) -> list[dict]:
    path, cur, guard = [], orgs.get(org_unit_id) if org_unit_id else None, 0
    while cur is not None and guard < 10:
        path.append({"unit_id": cur.unit_id, "name": cur.name, "level": cur.level})
        cur = orgs.get(cur.parent_id) if cur.parent_id else None
        guard += 1
    return list(reversed(path))


def asset_detail(db: Session, user: Principal, asset_id: str) -> dict[str, Any]:
    from app.modules.assets import connectivity  # local import (avoids cycle)
    from app.modules.telemetry.repository import latest_for_asset

    a = get_active(db, asset_id, user)
    orgs = org_map(db)
    out = asset_out(a, orgs)
    out["org_path"] = org_path(db, a.org_unit_id, orgs)
    out["upstream"] = connectivity.neighbours(db, asset_id, "up")
    out["downstream"] = connectivity.neighbours(db, asset_id, "down")
    out["contained_counts"] = dict(db.execute(
        select(Asset.asset_type, func.count()).where(Asset.container_id == asset_id, Asset.deleted_at.is_(None)).group_by(Asset.asset_type)).all())
    out["consumer_count"] = db.scalar(select(func.count()).select_from(Consumer).where(
        or_(Consumer.dt_id == asset_id, Consumer.feeder_id == asset_id, Consumer.substation_id == asset_id, Consumer.meter_id == asset_id))) or 0
    out["latest_telemetry"] = latest_for_asset(db, asset_id)
    out["open_maintenance"] = db.scalar(select(func.count()).select_from(MaintenanceRecord).where(
        MaintenanceRecord.asset_id == asset_id, MaintenanceRecord.status.in_(("planned", "in_progress")))) or 0
    return out


# ------------------------------------------------------------------ history & maintenance
def history_list(db: Session, user: Principal, asset_id: str, offset: int, limit: int) -> tuple[list[dict], int]:
    get_active(db, asset_id, user)
    q = select(AssetHistory).where(AssetHistory.asset_id == asset_id)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(AssetHistory.id.desc()).offset(offset).limit(limit)).all()
    return [{"id": h.id, "ts": h.ts, "actor": h.actor_name, "action": h.action, "before": h.before, "after": h.after, "note": h.note} for h in rows], total


def maint_out(m: MaintenanceRecord) -> dict:
    return {"id": m.id, "asset_id": m.asset_id, "ts": m.ts, "kind": m.kind, "description": m.description, "status": m.status,
            "cost": m.cost, "performed_by": m.performed_by, "due_date": m.due_date, "completed_at": m.completed_at, "created_by": m.created_by}


def add_maintenance(db: Session, actor: Principal, asset_id: str, data: dict) -> MaintenanceRecord:
    get_active(db, asset_id, actor)
    data = {k: v for k, v in data.items() if k != "ts"}
    m = MaintenanceRecord(asset_id=asset_id, created_by=actor.username, **data)
    if m.status == "completed":
        m.completed_at = datetime.now(timezone.utc)
    db.add(m)
    db.flush()
    add_history(db, actor, asset_id, "maintenance.add", None, maint_out(m))
    audit.record(db, actor, "maintenance.create", "maintenance", m.id, after=maint_out(m))
    db.commit()
    return m


def update_maintenance(db: Session, actor: Principal, mid: int, changes: dict) -> MaintenanceRecord:
    m = db.get(MaintenanceRecord, mid)
    if m is None:
        raise not_found("Maintenance record not found", "maintenance_not_found")
    get_active(db, m.asset_id, actor)
    before = maint_out(m)
    for k, v in changes.items():
        setattr(m, k, v)
    if changes.get("status") == "completed" and not m.completed_at:
        m.completed_at = datetime.now(timezone.utc)
    after = maint_out(m)
    b, a = _diff(before, after)
    add_history(db, actor, m.asset_id, "maintenance.update", b, a)
    audit.record(db, actor, "maintenance.update", "maintenance", m.id, before=b, after=a)
    db.commit()
    return m


def delete_maintenance(db: Session, actor: Principal, mid: int) -> None:
    m = db.get(MaintenanceRecord, mid)
    if m is None:
        raise not_found("Maintenance record not found", "maintenance_not_found")
    get_active(db, m.asset_id, actor)
    snap = maint_out(m)
    db.delete(m)
    add_history(db, actor, m.asset_id, "maintenance.delete", snap, None)
    audit.record(db, actor, "maintenance.delete", "maintenance", mid, before=snap)
    db.commit()


def maintenance_list(db: Session, user: Principal, asset_id: str | None, status: str | None, offset: int, limit: int) -> tuple[list[dict], int]:
    if asset_id:
        get_active(db, asset_id, user)
    q = select(MaintenanceRecord)
    sc = scoped_filter(db, user)
    if sc is not None:
        q = q.where(MaintenanceRecord.asset_id.in_(select(Asset.asset_id).where(sc)))
    if asset_id:
        q = q.where(MaintenanceRecord.asset_id == asset_id)
    statuses = [x.strip() for x in (status or "").split(",") if x.strip()]  # DASH: comma-separated list accepted (additive; a single value behaves as before)
    if statuses:
        q = q.where(MaintenanceRecord.status.in_(statuses))
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    pending_only = bool(statuses) and set(statuses) <= {"planned", "in_progress"}
    order = (MaintenanceRecord.due_date.asc().nulls_last(), MaintenanceRecord.id) if pending_only else (MaintenanceRecord.ts.desc(),)  # pending: soonest due first
    rows = db.scalars(q.order_by(*order).offset(offset).limit(limit)).all()
    return [maint_out(m) for m in rows], total
