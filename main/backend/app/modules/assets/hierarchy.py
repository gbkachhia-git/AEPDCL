"""Hierarchy tree: DISCOM → Region → Zone → Circle → Division → Subdivision → Substation → (PTR/Bus/CB/ISO/Feeder/Cap-bank)
→ Feeder → (DT/Switch/DER) → DT → (Meters/LT/Consumers), with rolled-up counts. Lazy: expand by depth/root."""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.deps import descendant_unit_ids, scope_unit_ids
from app.core.errors import not_found
from app.core.principal import Principal
from app.models.assets import Asset, Consumer, OrgUnit
from app.modules.assets.constants import DER_TYPES, TYPE_RANK
from app.modules.assets.service import scoped_filter

_COUNT_KEYS = {
    "substation": "substations", "feeder": "feeders", "power_transformer": "power_transformers",
    "distribution_transformer": "distribution_transformers", "smart_meter": "smart_meters",
}


def _bucket(asset_type: str) -> str | None:
    if asset_type in _COUNT_KEYS:
        return _COUNT_KEYS[asset_type]
    return "der" if asset_type in DER_TYPES else None


def _empty_counts() -> dict[str, int]:
    return {"substations": 0, "feeders": 0, "power_transformers": 0, "distribution_transformers": 0, "smart_meters": 0, "der": 0, "consumers": 0}


def _unit_counts(db: Session) -> dict[int, dict[str, int]]:
    """Per org unit (own assets only, via asset.org_unit_id or its substation's unit)."""
    rows = db.execute(text(
        "SELECT COALESCE(a.org_unit_id, s.org_unit_id) AS ou, a.asset_type, count(*) "
        "FROM assets a LEFT JOIN assets s ON s.asset_id = a.substation_id AND s.deleted_at IS NULL "
        "WHERE a.deleted_at IS NULL GROUP BY 1,2")).all()
    own: dict[int, dict[str, int]] = {}
    for ou, atype, n in rows:
        if ou is None:
            continue
        b = _bucket(atype)
        if b:
            own.setdefault(ou, _empty_counts())[b] += n
    crow = db.execute(text(
        "SELECT COALESCE(s.org_unit_id, ds.org_unit_id) AS ou, count(*) FROM consumers c "
        "LEFT JOIN assets s ON s.asset_id = c.substation_id AND s.deleted_at IS NULL "
        "LEFT JOIN assets d ON d.asset_id = c.dt_id AND d.deleted_at IS NULL "
        "LEFT JOIN assets ds ON ds.asset_id = d.substation_id AND ds.deleted_at IS NULL GROUP BY 1")).all()
    for ou, n in crow:
        if ou is not None:
            own.setdefault(ou, _empty_counts())["consumers"] += n
    return own


def _rollup(units: dict[int, OrgUnit], own: dict[int, dict[str, int]]) -> dict[int, dict[str, int]]:
    children: dict[int | None, list[int]] = {}
    for u in units.values():  # a scoped user's subtree root has its parent outside `units` -> treat it as a root (else its counts stay 0)
        children.setdefault(u.parent_id if u.parent_id in units else None, []).append(u.id)
    total: dict[int, dict[str, int]] = {}

    def visit(uid: int) -> dict[str, int]:
        c = dict(own.get(uid, _empty_counts()))
        for ch in children.get(uid, []):
            for k, v in visit(ch).items():
                c[k] += v
        total[uid] = c
        return c

    for r in children.get(None, []):
        visit(r)
    for uid in units:
        total.setdefault(uid, own.get(uid, _empty_counts()))
    return total


def _asset_counts(db: Session, a: Asset) -> dict[str, int]:
    col = Asset.substation_id if a.asset_type == "substation" else Asset.feeder_id if a.asset_type == "feeder" else Asset.container_id
    key = a.asset_id
    rows = db.execute(select(Asset.asset_type, func.count()).where(col == key, Asset.deleted_at.is_(None), Asset.asset_id != key).group_by(Asset.asset_type)).all()
    c = _empty_counts()
    for t, n in rows:
        b = _bucket(t)
        if b:
            c[b] += n
    ccol = Consumer.substation_id if a.asset_type == "substation" else Consumer.feeder_id if a.asset_type == "feeder" else Consumer.dt_id
    c["consumers"] = db.scalar(select(func.count()).select_from(Consumer).where(ccol == key)) or 0
    return c


def _asset_node(db: Session, a: Asset, depth: int, limit: int, scope_cond) -> dict[str, Any]:
    n_children = db.scalar(select(func.count()).select_from(Asset).where(Asset.container_id == a.asset_id, Asset.deleted_at.is_(None))) or 0
    n_cons = 0
    if a.asset_type == "distribution_transformer":
        n_cons = db.scalar(select(func.count()).select_from(Consumer).where(Consumer.dt_id == a.asset_id)) or 0
    node = {
        "node_id": a.asset_id, "kind": "asset", "type": a.asset_type, "label": a.name, "status": a.status,
        "health_status": ss.classify_health(a.health_score), "switch_state": a.switch_state,
        "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva, "counts": _asset_counts(db, a) if a.asset_type in ("substation", "feeder", "distribution_transformer") else None,
        "child_count": n_children + n_cons, "children": None,
    }
    if depth > 0:
        kids = db.scalars(select(Asset).where(Asset.container_id == a.asset_id, Asset.deleted_at.is_(None), *( [scope_cond] if scope_cond is not None else [])))
        kid_list = sorted(kids, key=lambda k: (TYPE_RANK.get(k.asset_type, 99), k.asset_id))
        truncated = len(kid_list) > limit
        node["children"] = [_asset_node(db, k, depth - 1, limit, scope_cond) for k in kid_list[:limit]]
        if a.asset_type == "distribution_transformer" and len(node["children"]) < limit:
            for c in db.scalars(select(Consumer).where(Consumer.dt_id == a.asset_id).order_by(Consumer.consumer_id).limit(limit - len(node["children"]))):
                node["children"].append({"node_id": c.consumer_id, "kind": "consumer", "type": "consumer", "label": c.name or c.consumer_id,
                                         "category": c.category, "meter_id": c.meter_id, "connected_load_kw": c.connected_load_kw,
                                         "counts": None, "child_count": 0, "children": []})
        node["truncated"] = truncated
    return node


def build_tree(db: Session, user: Principal, root: str | None, depth: int, limit: int = 500) -> list[dict[str, Any]]:
    units = {u.id: u for u in db.scalars(select(OrgUnit))}
    scope = scope_unit_ids(db, user)
    if scope is not None:
        units = {i: u for i, u in units.items() if i in scope}
    own = _unit_counts(db)
    total = _rollup(units, own)
    scope_cond = scoped_filter(db, user)

    def org_node(u: OrgUnit, d: int) -> dict[str, Any]:
        kids_units = sorted((x for x in units.values() if x.parent_id == u.id), key=lambda x: x.unit_id)
        base = [Asset.org_unit_id == u.id, Asset.container_id.is_(None), Asset.deleted_at.is_(None)]
        direct = list(db.scalars(select(Asset).where(*base)))
        node = {"node_id": u.unit_id, "kind": "org", "type": u.level, "label": u.name, "counts": total.get(u.id, _empty_counts()),
                "child_count": len(kids_units) + len(direct), "children": None}
        if d > 0:
            node["children"] = [org_node(k, d - 1) for k in kids_units] + [
                _asset_node(db, a, d - 1, limit, scope_cond) for a in sorted(direct, key=lambda x: (TYPE_RANK.get(x.asset_type, 99), x.asset_id))[:limit]]
        return node

    if root:
        u = next((x for x in units.values() if x.unit_id == root), None)
        if u is not None:
            return [org_node(u, depth)]
        a = db.scalar(select(Asset).where(Asset.asset_id == root, Asset.deleted_at.is_(None)))
        if a is None or (scope_cond is not None and a.org_unit_id not in (scope or set()) and a.org_unit_id is not None):
            raise not_found(f"Node '{root}' not found", "node_not_found")
        return [_asset_node(db, a, depth, limit, scope_cond)]
    if scope is not None and user.scope_unit_id in units:
        return [org_node(units[user.scope_unit_id], depth)]
    roots = [u for u in units.values() if u.parent_id is None or u.parent_id not in units]
    return [org_node(u, depth) for u in sorted(roots, key=lambda x: x.unit_id)]
