"""Upstream/downstream tracing and feeder paths, with coordinates, for map highlighting."""
from __future__ import annotations

import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.principal import Principal
from app.models.assets import Asset, AssetConnection
from app.models.telemetry import TelemetryLatest
from app.modules.assets import connectivity
from app.modules.assets import service as asvc
from app.modules.gis import analysis
from app.modules.gis import features as F
from app.modules.gis import status as st


def _nodes_with_coords(db: Session, tr: dict[str, Any], include_root: bool = False) -> tuple[list[dict], dict[str, list[float]]]:
    ids = [n["asset_id"] for n in tr["nodes"]]
    assets = {a.asset_id: a for a in db.scalars(select(Asset).where(Asset.asset_id.in_(ids)))} if ids else {}
    nodes, pos = [], {}
    for n in tr["nodes"]:
        if n["depth"] == 0 and not include_root:
            a0 = assets.get(n["asset_id"])
            if a0 is not None and (p := F.anchor_of(a0)):
                pos[n["asset_id"]] = p
            continue
        a = assets.get(n["asset_id"])
        p = F.anchor_of(a) if a is not None else None
        if p:
            pos[n["asset_id"]] = p
        nodes.append({**n, "lon": p[0] if p else None, "lat": p[1] if p else None,
                      "voltage_kv": a.voltage_kv if a is not None else None, "feeder_id": a.feeder_id if a is not None else None})
    return nodes, pos


def _edges(nodes: list[dict], pos: dict[str, list[float]], root: str) -> list[dict]:
    out = []
    for n in nodes:
        parent = n.get("parent")
        if not parent or parent not in pos or n["asset_id"] not in pos:
            continue
        a, b = pos[parent], pos[n["asset_id"]]
        if abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6:
            continue  # co-located (e.g. DT → its meter): nothing to draw
        out.append({"from": parent, "to": n["asset_id"], "type": n.get("connection_type"), "state": n.get("state"),
                    "coords": [a, b], "depth": n["depth"]})
    return out


def trace(db: Session, user: Principal, asset_id: str, depth: int = 50, include_meters: bool = False) -> dict[str, Any]:
    a = asvc.get_active(db, asset_id, user)
    up = connectivity.traverse(db, asset_id, "up", depth)
    up.pop("_has_parent", None)
    down = connectivity.traverse(db, asset_id, "down", depth)
    down.pop("_has_parent", None)
    if not include_meters:
        down["nodes"] = [n for n in down["nodes"] if n["asset_type"] not in ("smart_meter", "consumer")]
    up_nodes, up_pos = _nodes_with_coords(db, up)
    dn_nodes, dn_pos = _nodes_with_coords(db, down)
    root_pos = F.anchor_of(a)
    for pos in (up_pos, dn_pos):
        if root_pos:
            pos.setdefault(asset_id, root_pos)
    feeders = sorted({n["asset_id"] for n in up_nodes + dn_nodes if n["asset_type"] == "feeder"} | ({asset_id} if a.asset_type == "feeder" else set()))
    return {"asset": {"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "lat": root_pos[1] if root_pos else None, "lon": root_pos[0] if root_pos else None},
            "upstream": {"nodes": up_nodes, "edges": _edges(up_nodes, up_pos, asset_id), "count_by_type": up["count_by_type"], "boundary": up["boundary"]},
            "downstream": {"nodes": dn_nodes, "edges": _edges(dn_nodes, dn_pos, asset_id), "count_by_type": down["count_by_type"], "boundary": down["boundary"]},
            "feeder_ids": feeders, "data_class": "calculated", "basis": "network connectivity (closed switches only)"}


def feeder_path(db: Session, user: Principal, feeder_id: str) -> dict[str, Any]:
    f = asvc.get_active(db, feeder_id, user)
    if f.asset_type != "feeder":
        from app.core.errors import unprocessable
        raise unprocessable(f"{feeder_id} is a {f.asset_type}, not a feeder", "not_a_feeder")
    g = F.geometry_of(f)
    now, stale_after = st.utcnow(), st.stale_after_s()
    dts = db.execute(select(Asset, TelemetryLatest).outerjoin(TelemetryLatest, TelemetryLatest.asset_id == Asset.asset_id)
                     .where(Asset.feeder_id == feeder_id, Asset.asset_type == "distribution_transformer", Asset.deleted_at.is_(None))).all()
    along, total_m = [], 0.0
    coords = g["coordinates"] if g and g["type"] == "LineString" else None
    for a, t in dts:
        pt = F.anchor_of(a)
        s = analysis.project_on_polyline(coords, pt)[0] if (coords and pt) else None
        snap = st.derive(a.asset_type, a.status, a.switch_state, False, t, now, stale_after)
        along.append({"asset_id": a.asset_id, "name": a.name, "lat": pt[1] if pt else None, "lon": pt[0] if pt else None, "distance_km": None if s is None else round(s / 1000, 3),
                      "rated_kva": a.rated_kva, "cls": snap.cls, "color": st.color_for(snap.cls), "loading_pct": snap.loading_pct, "v_pu": snap.v_pu})
    along.sort(key=lambda r: (r["distance_km"] is None, r["distance_km"] or 0))
    if coords:
        _, _, cum = analysis.project_on_polyline(coords, coords[0])
        total_m = cum[-1]
    up = connectivity.traverse(db, feeder_id, "up", 20)
    up.pop("_has_parent", None)
    up_nodes, _ = _nodes_with_coords(db, up)
    ft = db.get(TelemetryLatest, feeder_id)
    fsnap = st.derive("feeder", f.status, f.switch_state, False, ft, now, stale_after)
    ties = _tie_options(db, user, feeder_id, [d["asset_id"] for d in along], now, stale_after)
    return {"feeder": {"asset_id": f.asset_id, "name": f.name, "geometry": g, "rated_a": f.rated_a, "voltage_kv": f.voltage_kv, "length_km": round(total_m / 1000, 3),
                       "cls": fsnap.cls, "loading_pct": fsnap.loading_pct, "v_pu": fsnap.v_pu},
            "transformers": along, "upstream_chain": up_nodes, "alternate_supply": ties, "data_class": "calculated"}


def _tie_options(db: Session, user: Principal, feeder_id: str, dt_ids: list[str], now, stale_after: float) -> list[dict[str, Any]]:
    """Normally-open tie points that could back-feed this feeder (and the feeder on the other side with its current loading)."""
    if not dt_ids:
        return []
    ties = db.scalars(select(AssetConnection).where(AssetConnection.connection_type == "tie")).all()
    mine = set(dt_ids) | {feeder_id}
    out, seen = [], set()
    for c in ties:
        if c.from_asset_id in mine or c.to_asset_id in mine:
            other = c.to_asset_id if c.from_asset_id in mine else c.from_asset_id
            if other in mine or other in seen:
                continue
            seen.add(other)
            oa = db.scalar(select(Asset).where(Asset.asset_id == other))
            if oa is None:
                continue
            fid = oa.feeder_id if oa.asset_type != "feeder" else oa.asset_id
            sw = oa if oa.asset_type == "switch" else None
            far = db.scalar(select(Asset).where(Asset.asset_id == fid)) if fid else None
            ft = db.get(TelemetryLatest, fid) if fid else None
            snap = st.derive("feeder", None, None, False, ft, now, stale_after) if ft is not None else None
            out.append({"via": other, "other_feeder": fid, "other_feeder_name": far.name if far else None, "state": c.state, "normally_open": c.normally_open,
                        "other_feeder_loading_pct": snap.loading_pct if snap else None, "other_feeder_cls": snap.cls if snap else "unknown", "switch": sw.asset_id if sw else None})
    return out
