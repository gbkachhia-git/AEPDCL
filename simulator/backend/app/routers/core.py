"""Health, auth, simulator control, network configuration & master data."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import models as m
from ..config import get_settings
from ..db import get_db
from ..network.catalog import default_network_config
from ..network.naming import load_names
from ..runtime import runtime as rt
from ..security import Principal, create_token, get_principal, require, verify_password
from ..seed import regenerate_network

router = APIRouter()


# ---------------------------------------------------------------------------------------- health & auth
@router.get("/health", tags=["health"])
def health():
    return {"status": "ok", "version": get_settings().version, "time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "network_loaded": rt.loaded, "sim_state": rt.state}


class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/auth/login", tags=["auth"])
def login(body: LoginIn, db: Session = Depends(get_db)):
    u = db.execute(select(m.User).where(m.User.username == body.username, m.User.active.is_(True))).scalar_one_or_none()
    if not u or not verify_password(body.password, u.password_hash):
        raise HTTPException(401, "invalid username or password")
    tok, exp = create_token(u)
    return {"access_token": tok, "token_type": "bearer", "expires_in": exp, "user": {"id": u.id, "username": u.username, "role": u.role}}


@router.get("/auth/me", tags=["auth"])
def me(p: Principal = Depends(get_principal)):
    return {"kind": p.kind, "name": p.name, "role": p.role, "scopes": sorted(p.scopes)}


# ---------------------------------------------------------------------------------------- sim control
class SpeedIn(BaseModel):
    factor: float = Field(ge=0.1, le=3600)


@router.get("/sim/status", tags=["sim"])
def sim_status(_: Principal = Depends(require("read"))):
    return rt.status()


@router.post("/sim/start", tags=["sim"])
def sim_start(_: Principal = Depends(require("control"))):
    try:
        return rt.start()
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@router.post("/sim/pause", tags=["sim"])
def sim_pause(_: Principal = Depends(require("control"))):
    return rt.pause()


@router.post("/sim/resume", tags=["sim"])
def sim_resume(_: Principal = Depends(require("control"))):
    try:
        return rt.resume()
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@router.post("/sim/stop", tags=["sim"])
def sim_stop(_: Principal = Depends(require("control"))):
    return rt.stop()


@router.post("/sim/speed", tags=["sim"])
def sim_speed(body: SpeedIn, _: Principal = Depends(require("control"))):
    return rt.set_speed(body.factor)


@router.get("/sim/config", tags=["sim"])
def sim_config(_: Principal = Depends(require("read"))):
    return rt.cfg


@router.put("/sim/config", tags=["sim"])
def sim_config_put(body: dict, _: Principal = Depends(require("control"))):
    return rt.update_config(body)


# ---------------------------------------------------------------------------------------- network
@router.get("/network/config", tags=["network"])
def network_config(_: Principal = Depends(require("read"))):
    names = load_names()
    # a config stored by an older version may lack newer keys (e.g. `regions`): show the effective config
    return {"config": {**default_network_config(), **(rt.net_cfg or {})}, "defaults": default_network_config(), "counts": rt.counts(),
            "level_labels": names.level_labels, "names_source": names.source}


@router.put("/network/config", tags=["network"])
def network_config_put(body: dict, db: Session = Depends(get_db), _: Principal = Depends(require("control"))):
    base = {**default_network_config(), **(rt.net_cfg or {})}
    for k, v in body.items():
        if k not in base:
            raise HTTPException(422, f"unknown network config key '{k}'")
        if isinstance(base[k], (int, float)) and not isinstance(v, (int, float)):
            raise HTTPException(422, f"'{k}' must be numeric")
        base[k] = v
    for k in ("regions", "zones", "circles", "divisions", "substations", "feeders", "distribution_transformers", "meters"):
        if int(base[k]) < 1:
            raise HTTPException(422, f"'{k}' must be >= 1")
    if int(base["regions"]) > int(base["zones"]):
        raise HTTPException(422, "regions must be <= zones (at least one zone per region)")
    if int(base["feeders"]) < int(base["substations"]):
        raise HTTPException(422, "feeders must be >= substations")
    if int(base["distribution_transformers"]) < int(base["feeders"]):
        raise HTTPException(422, "distribution_transformers must be >= feeders")
    if int(base["meters"]) < int(base["distribution_transformers"]):
        raise HTTPException(422, "meters must be >= distribution_transformers")
    base["consumers"] = base["meters"]
    row = db.get(m.SimConfig, "network_config")
    if row:
        row.value = base
    else:
        db.add(m.SimConfig(key="network_config", value=base))
    db.commit()
    rt.net_cfg = base
    return {"config": base, "note": "saved; call POST /network/generate to apply"}


class GenerateIn(BaseModel):
    config: dict | None = None
    confirm: bool = False
    history_days: int | None = None


@router.post("/network/generate", tags=["network"])
def network_generate(body: GenerateIn, _: Principal = Depends(require("control"))):
    if not body.confirm:
        raise HTTPException(422, "destructive operation: resend with confirm=true (history/events/alarms/outages are cleared)")
    cfg = {**(rt.net_cfg or {}), **(body.config or {})}
    if "meters" in cfg:
        cfg["consumers"] = cfg["meters"]
    try:
        return regenerate_network(rt, cfg, body.history_days)
    except Exception as e:  # generator constraint violations
        raise HTTPException(422, f"generation failed: {e}")


def asset_public(a: m.Asset, geometry: bool = False) -> dict:
    d = {"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "org_unit_id": a.org_unit_id, "substation_id": a.substation_id,
         "feeder_id": a.feeder_id, "parent_id": a.parent_id, "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva, "rated_a": a.rated_a, "lat": a.lat,
         "lon": a.lon, "status": a.status, "synthetic": True, "attrs": a.attrs or {}}
    if geometry:
        d["geojson"] = a.geojson
    return d


def _clamp(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(int(limit), 1000)), max(0, int(offset))


def _list_assets(db: Session, types: list[str] | None, parent_id=None, substation_id=None, feeder_id=None, q=None, limit=100, offset=0,
                 geometry=False, extra=None) -> dict:
    limit, offset = _clamp(limit, offset)
    stmt = select(m.Asset)
    if types:
        stmt = stmt.where(m.Asset.asset_type.in_(types))
    if parent_id:
        stmt = stmt.where(m.Asset.parent_id == parent_id)
    if substation_id:
        stmt = stmt.where(m.Asset.substation_id == substation_id)
    if feeder_id:
        stmt = stmt.where(m.Asset.feeder_id == feeder_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(m.Asset.asset_id.ilike(like), m.Asset.name.ilike(like)))
    if extra is not None:
        stmt = extra(stmt)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.Asset.asset_id).limit(limit).offset(offset)).scalars().all()
    return {"items": [asset_public(a, geometry) for a in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/network/assets", tags=["network"])
def network_assets(type: str | None = None, parent_id: str | None = None, substation_id: str | None = None, feeder_id: str | None = None,
                   q: str | None = None, limit: int = 100, offset: int = 0, geometry: bool = False, db: Session = Depends(get_db),
                   _: Principal = Depends(require("read"))):
    return _list_assets(db, [t.strip() for t in type.split(",")] if type else None, parent_id, substation_id, feeder_id, q, limit, offset, geometry)


@router.get("/network/assets/{asset_id}", tags=["network"])
def network_asset(asset_id: str, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    a = db.get(m.Asset, asset_id)
    if not a:
        raise HTTPException(404, f"asset {asset_id} not found")
    up = db.get(m.Asset, a.parent_id) if a.parent_id else None
    down = db.execute(select(m.Asset).where(m.Asset.parent_id == asset_id).order_by(m.Asset.asset_id).limit(200)).scalars().all()
    n_down = db.execute(select(func.count()).select_from(m.Asset).where(m.Asset.parent_id == asset_id)).scalar_one()
    conns = db.execute(select(m.Connection).where(or_(m.Connection.from_id == asset_id, m.Connection.to_id == asset_id))).scalars().all()
    d = asset_public(a, True)
    ref = lambda x: {"asset_id": x.asset_id, "asset_type": x.asset_type, "name": x.name}  # noqa: E731
    d["upstream"] = ref(up) if up else None
    d["downstream"] = [ref(x) for x in down]
    d["downstream_count"] = n_down
    d["connections"] = [{"from": c.from_id, "to": c.to_id, "type": c.conn_type, "via_switch_id": c.via_switch_id, "normally_open": c.normally_open,
                         "length_km": c.length_km, "conductor": c.conductor} for c in conns]
    if asset_id in rt.sw:
        d["switch"] = rt.sw[asset_id]
    return d


@router.get("/substations", tags=["network"])
def substations(q: str | None = None, limit: int = 100, offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    return _list_assets(db, ["substation"], q=q, limit=limit, offset=offset)


@router.get("/feeders", tags=["network"])
def feeders(substation_id: str | None = None, q: str | None = None, limit: int = 100, offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    return _list_assets(db, ["feeder"], substation_id=substation_id, q=q, limit=limit, offset=offset)


@router.get("/transformers", tags=["network"])
def transformers(kind: str | None = Query(None, pattern="^(power|distribution)$"), substation_id: str | None = None, feeder_id: str | None = None,
                 q: str | None = None, limit: int = 100, offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    types = {"power": ["power_transformer"], "distribution": ["distribution_transformer"]}.get(kind or "", ["power_transformer", "distribution_transformer"])
    return _list_assets(db, types, substation_id=substation_id, feeder_id=feeder_id, q=q, limit=limit, offset=offset)


@router.get("/meters", tags=["network"])
def meters(feeder_id: str | None = None, substation_id: str | None = None, parent_id: str | None = None, q: str | None = None, limit: int = 100,
           offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    return _list_assets(db, ["smart_meter"], parent_id=parent_id, substation_id=substation_id, feeder_id=feeder_id, q=q, limit=limit, offset=offset)


@router.get("/der", tags=["network"])
def der(db: Session = Depends(get_db), limit: int = 100, offset: int = 0, _: Principal = Depends(require("read"))):
    return _list_assets(db, ["solar_pv", "bess", "wind", "other_der"], limit=limit, offset=offset)


@router.get("/consumers", tags=["network"])
def consumers(feeder_id: str | None = None, dt_id: str | None = None, category: str | None = None, limit: int = 100, offset: int = 0,
              db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    limit, offset = _clamp(limit, offset)
    stmt = select(m.Consumer)
    if feeder_id:
        stmt = stmt.where(m.Consumer.feeder_id == feeder_id)
    if dt_id:
        stmt = stmt.where(m.Consumer.dt_id == dt_id)
    if category:
        stmt = stmt.where(m.Consumer.category == category)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.Consumer.consumer_id).limit(limit).offset(offset)).scalars().all()
    return {"items": [{"consumer_id": c.consumer_id, "name": c.name, "category": c.category, "tariff": c.tariff, "connected_load_kw": c.connected_load_kw,
                       "dt_id": c.dt_id, "feeder_id": c.feeder_id, "substation_id": c.substation_id, "meter_id": c.meter_id, "lat": c.lat, "lon": c.lon,
                       "status": c.status} for c in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/network/topology", tags=["network"])
def topology(include_meters: bool = False, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    skip = () if include_meters else ("smart_meter", "consumer")
    nodes = [{"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "lat": a.lat, "lon": a.lon, "voltage_kv": a.voltage_kv,
              "substation_id": a.substation_id, "feeder_id": a.feeder_id} for a in db.execute(select(m.Asset).where(m.Asset.asset_type.notin_(skip))).scalars()]
    edges = []
    for c in db.execute(select(m.Connection)).scalars():
        if c.conn_type == "lt" and not include_meters:
            continue
        typ = {"switch": "switch", "tie": "tie"}.get(c.conn_type, "feeds")
        state = "closed"
        if c.via_switch_id:
            state = rt.sw.get(c.via_switch_id, {}).get("state", "open" if c.normally_open else "closed")
        edges.append({"from": c.from_id, "to": c.to_id, "type": typ, "via": c.via_switch_id, "state": state, "normally_open": bool(c.normally_open),
                      "length_km": c.length_km})
    return {"nodes": nodes, "edges": edges}


@router.get("/network/hierarchy", tags=["network"])
def hierarchy(db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    """Nested org tree DISCOM > Region > Zone > Circle > Division > Sub-division > Substation. Every org node carries
    `substation_count`, `feeders`, `distribution_transformers` (totals below it) and `level_label` (display label from the names file);
    the root also carries `level_labels`."""
    labels = {"discom": "DISCOM", **load_names().level_labels}
    units = db.execute(select(m.OrgUnit)).scalars().all()
    by_parent: dict[str | None, list] = {}
    for u in units:
        by_parent.setdefault(u.parent_id, []).append(u)
    subs = db.execute(select(m.Asset).where(m.Asset.asset_type == "substation")).scalars().all()
    subs_by_unit: dict[str, list] = {}
    for s in subs:
        subs_by_unit.setdefault(s.org_unit_id or "", []).append(s)
    cnt = dict(db.execute(select(m.Asset.substation_id, func.count()).where(m.Asset.asset_type == "feeder").group_by(m.Asset.substation_id)).all())
    dtc = dict(db.execute(select(m.Asset.substation_id, func.count()).where(m.Asset.asset_type == "distribution_transformer").group_by(m.Asset.substation_id)).all())

    def node(u: m.OrgUnit) -> dict:
        kids = [node(c) for c in sorted(by_parent.get(u.unit_id, []), key=lambda x: x.unit_id)]
        sub_nodes = [{"asset_id": s.asset_id, "name": s.name, "level": "substation", "level_label": labels["substation"], "feeders": cnt.get(s.asset_id, 0),
                      "distribution_transformers": dtc.get(s.asset_id, 0), "rated_kva": s.rated_kva} for s in subs_by_unit.get(u.unit_id, [])]
        return {"unit_id": u.unit_id, "name": u.name, "level": u.level, "level_label": labels.get(u.level, u.level), "children": kids, "substations": sub_nodes,
                "substation_count": len(sub_nodes) + sum(k["substation_count"] for k in kids),
                "feeders": sum(s["feeders"] for s in sub_nodes) + sum(k["feeders"] for k in kids),
                "distribution_transformers": sum(s["distribution_transformers"] for s in sub_nodes) + sum(k["distribution_transformers"] for k in kids)}

    roots = [node(u) for u in by_parent.get(None, [])]
    if len(roots) == 1:
        return {**roots[0], "level_labels": labels}
    return {"children": roots, "level_labels": labels}
