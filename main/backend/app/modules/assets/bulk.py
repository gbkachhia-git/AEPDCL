"""Idempotent bulk upsert used by the Integration Hub (GIS / asset-system synchronisation).

Order: org_units → assets → connections → consumers. Re-sending identical data yields `skipped`, never duplicates.
Assets are matched by `asset_id`; if absent, by (source_system, external_id)."""
from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.principal import Principal
from app.models.assets import Asset, AssetConnection, Consumer, OrgUnit
from app.modules.assets import service as asvc
from app.modules.assets.constants import ALLOWED_CONNECTIONS, ASSET_TYPES, SWITCH_TYPES
from app.modules.assets.schemas import AssetCreate, ConnectionIn, ConsumerIn, OrgUnitIn

_CHUNK = 500


def _norm(v: Any) -> str:
    return json.dumps(v, sort_keys=True, default=str)


def _new_stats() -> dict[str, Any]:
    return {"inserted": 0, "updated": 0, "skipped": 0, "errors": []}


def bulk_upsert(db: Session, actor: Principal, payload: dict[str, Any], *, validate_matrix: bool = True) -> dict[str, Any]:
    source = payload.get("source_system")
    dry = bool(payload.get("dry_run"))
    out = {"org_units": _new_stats(), "assets": _new_stats(), "connections": _new_stats(), "consumers": _new_stats()}

    # ---------------- org units (parents first)
    units = payload.get("org_units") or []
    existing_units = {o.unit_id: o for o in db.scalars(select(OrgUnit))}
    pending = list(units)
    guard = 0
    while pending and guard < 10:
        guard += 1
        rest = []
        for raw in pending:
            try:
                u = raw if isinstance(raw, OrgUnitIn) else OrgUnitIn(**raw)
            except ValidationError as e:
                out["org_units"]["errors"].append({"unit_id": (raw or {}).get("unit_id") if isinstance(raw, dict) else None, "error": e.errors()[0]["msg"]})
                continue
            if u.parent_unit_id and u.parent_unit_id not in existing_units:
                rest.append(raw)
                continue
            parent_id = existing_units[u.parent_unit_id].id if u.parent_unit_id else None
            cur = existing_units.get(u.unit_id)
            if cur is None:
                o = OrgUnit(unit_id=u.unit_id, name=u.name, level=u.level, parent_id=parent_id, attrs=u.attrs)
                db.add(o)
                db.flush()
                existing_units[u.unit_id] = o
                out["org_units"]["inserted"] += 1
            elif (cur.name, cur.level, cur.parent_id, _norm(cur.attrs)) != (u.name, u.level, parent_id, _norm(u.attrs)):
                cur.name, cur.level, cur.parent_id, cur.attrs = u.name, u.level, parent_id, u.attrs
                out["org_units"]["updated"] += 1
            else:
                out["org_units"]["skipped"] += 1
        if rest and len(rest) == len(pending):  # no progress this round → the remaining parents do not exist
            for raw in rest:
                out["org_units"]["errors"].append({"unit_id": raw.get("unit_id") if isinstance(raw, dict) else raw.unit_id, "error": "unknown parent_unit_id"})
            break
        pending = rest
    unit_ids = {u: o.id for u, o in existing_units.items()}

    # ---------------- assets
    raw_assets = payload.get("assets") or []
    parsed: list[tuple[int, dict]] = []
    for i, raw in enumerate(raw_assets):
        raw = dict(raw)
        if not raw.get("asset_id") and raw.get("external_id"):
            raw["asset_id"] = str(raw["external_id"])
        if source and not raw.get("source_system"):
            raw["source_system"] = source
        try:
            m = AssetCreate(**raw)
            asvc.validate_geojson(m.geojson)
            if m.switch_state and m.asset_type not in SWITCH_TYPES:
                raise ValueError("switch_state only valid for switching devices")
            parsed.append((i, m.model_dump(exclude_unset=True) | {"asset_id": m.asset_id, "asset_type": m.asset_type, "name": m.name}))
        except Exception as e:  # noqa: BLE001 — per-record error reporting
            msg = e.errors()[0]["msg"] if isinstance(e, ValidationError) else getattr(e, "message", str(e))
            out["assets"]["errors"].append({"index": i, "asset_id": raw.get("asset_id"), "error": msg})
    type_by_id: dict[str, str] = dict(db.execute(select(Asset.asset_id, Asset.asset_type).where(Asset.deleted_at.is_(None))).all())
    for _, d in parsed:
        type_by_id[d["asset_id"]] = d["asset_type"]
    ptype = lambda aid: type_by_id.get(aid)  # noqa: E731
    seen_in_batch: set[str] = set()
    for start in range(0, len(parsed), _CHUNK):
        chunk = parsed[start:start + _CHUNK]
        ids = [d["asset_id"] for _, d in chunk]
        existing = {a.asset_id: a for a in db.scalars(select(Asset).where(Asset.asset_id.in_(ids)))}
        for i, d in chunk:
            aid = d["asset_id"]
            if aid in seen_in_batch:
                out["assets"]["errors"].append({"index": i, "asset_id": aid, "error": "duplicate asset_id within request"})
                continue
            seen_in_batch.add(aid)
            if "org_unit" in d:  # absent key = leave unchanged (merge semantics)
                org = d.pop("org_unit")
                if org and org not in unit_ids:
                    out["assets"]["errors"].append({"index": i, "asset_id": aid, "error": f"unknown org unit '{org}'"})
                    continue
                d["org_unit_id"] = unit_ids.get(org) if org else None
            cur = existing.get(aid)
            if cur is None:
                a = Asset(asset_id=aid, asset_type=d["asset_type"], name=d["name"])
                for k, v in d.items():
                    if k in asvc.EDITABLE:
                        setattr(a, k, v)
                a.status = a.status or "in_service"
                if a.asset_type in SWITCH_TYPES and not a.switch_state:
                    a.switch_state = "closed"
                a.container_id = asvc.compute_container(a.asset_type, a.substation_id, a.feeder_id, a.parent_asset_id, ptype)
                asvc.apply_geometry(a)
                if not dry:
                    db.add(a)
                    asvc.add_history(db, actor, aid, "bulk_create", None, None, note=f"source={source}")
                out["assets"]["inserted"] += 1
                continue
            if cur.deleted_at is not None:
                cur.deleted_at = None
            before = asvc.snapshot(cur)
            changed: dict[str, Any] = {}
            for k, v in d.items():
                if k in asvc.EDITABLE and getattr(cur, k) != v and not (k == "attrs" and _norm(getattr(cur, k)) == _norm(v)):
                    changed[k] = v
            if "asset_type" in d and d["asset_type"] != cur.asset_type:
                out["assets"]["errors"].append({"index": i, "asset_id": aid, "error": "asset_type cannot change"})
                continue
            if not changed:
                out["assets"]["skipped"] += 1
                continue
            if not dry:
                for k, v in changed.items():
                    setattr(cur, k, v)
                cur.container_id = asvc.compute_container(cur.asset_type, cur.substation_id, cur.feeder_id, cur.parent_asset_id, ptype)
                asvc.apply_geometry(cur)
                asvc.add_history(db, actor, aid, "bulk_update", {k: before.get(k) for k in changed}, changed, note=f"source={source}")
            out["assets"]["updated"] += 1
        db.flush()

    # ---------------- connections
    active = set(type_by_id)
    for i, raw in enumerate(payload.get("connections") or []):
        try:
            c = ConnectionIn(**raw)
        except ValidationError as e:
            out["connections"]["errors"].append({"index": i, "error": e.errors()[0]["msg"]})
            continue
        if c.from_asset_id not in active or c.to_asset_id not in active:
            out["connections"]["errors"].append({"index": i, "error": f"unknown endpoint(s) {c.from_asset_id}→{c.to_asset_id}"})
            continue
        if validate_matrix and c.connection_type not in ALLOWED_CONNECTIONS.get((type_by_id[c.from_asset_id], type_by_id[c.to_asset_id]), set()):
            out["connections"]["errors"].append({"index": i, "error": f"{type_by_id[c.from_asset_id]}→{type_by_id[c.to_asset_id]} via '{c.connection_type}' not allowed"})
            continue
        cur = db.scalar(select(AssetConnection).where(AssetConnection.from_asset_id == c.from_asset_id, AssetConnection.to_asset_id == c.to_asset_id,
                                                      AssetConnection.connection_type == c.connection_type))
        no = c.normally_open or c.connection_type == "tie"
        data = c.model_dump(exclude={"state", "normally_open"}) | {"normally_open": no, "state": c.state or ("open" if no else "closed")}
        if cur is None:
            if not dry:
                db.add(AssetConnection(**data))
            out["connections"]["inserted"] += 1
        else:
            diff = {k: v for k, v in data.items() if k not in ("from_asset_id", "to_asset_id", "connection_type") and getattr(cur, k) != v
                    and not (k == "attrs" and _norm(getattr(cur, k)) == _norm(v))}
            if diff:
                if not dry:
                    for k, v in diff.items():
                        setattr(cur, k, v)
                out["connections"]["updated"] += 1
            else:
                out["connections"]["skipped"] += 1
    db.flush()

    # ---------------- consumers
    rows = payload.get("consumers") or []
    cons: list[ConsumerIn] = []
    for i, raw in enumerate(rows):
        try:
            cons.append(ConsumerIn(**raw))
        except ValidationError as e:
            out["consumers"]["errors"].append({"index": i, "consumer_id": raw.get("consumer_id"), "error": e.errors()[0]["msg"]})
    for start in range(0, len(cons), _CHUNK):
        chunk = cons[start:start + _CHUNK]
        existing = {c.consumer_id: c for c in db.scalars(select(Consumer).where(Consumer.consumer_id.in_([c.consumer_id for c in chunk])))}
        for c in chunk:
            data = c.model_dump()
            cur = existing.get(c.consumer_id)
            if cur is None:
                if not dry:
                    db.add(Consumer(**data))
                out["consumers"]["inserted"] += 1
            else:
                diff = {k: v for k, v in data.items() if getattr(cur, k) != v and not (k == "attrs" and _norm(getattr(cur, k)) == _norm(v))}
                if diff:
                    if not dry:
                        for k, v in diff.items():
                            setattr(cur, k, v)
                    out["consumers"]["updated"] += 1
                else:
                    out["consumers"]["skipped"] += 1
        db.flush()

    summary = {k: {kk: (vv if kk != "errors" else len(vv)) for kk, vv in v.items()} for k, v in out.items()}
    audit.record(db, actor, "assets.bulk_upsert", "assets", source, detail={"dry_run": dry, **summary})
    if dry:
        db.rollback()
    else:
        db.commit()
    out["dry_run"] = dry
    out["source_system"] = source
    for v in list(out.values()):
        if isinstance(v, dict) and len(v.get("errors", [])) > 200:
            v["errors_truncated"] = len(v["errors"])
            v["errors"] = v["errors"][:200]
    return out
