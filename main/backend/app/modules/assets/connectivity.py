"""Connectivity management: validation, traversal (upstream/downstream), connect/disconnect, switch operations.

Edges are directed  from (upstream / supplying side) → to.  An asset whose `switch_state == 'open'` blocks traversal
through it; an edge whose `state == 'open'` is not traversed (unless include_open=True).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.errors import ApiError, conflict, not_found
from app.core.principal import Principal
from app.core.ws_hub import hub
from app.models.assets import Asset, AssetConnection, Consumer
from app.modules.assets import service as asvc
from app.modules.assets.constants import (
    ALLOWED_CONNECTIONS, MULTI_PARENT_EXEMPT, SOURCE_TYPES, SWITCH_TYPES, TRANSFORMER_TYPES, VOLTAGE_TOLERANCE,
)


# ------------------------------------------------------------------ serialisation
def conn_out(c: AssetConnection) -> dict[str, Any]:
    return {
        "id": c.id, "from_asset_id": c.from_asset_id, "to_asset_id": c.to_asset_id, "connection_type": c.connection_type,
        "normally_open": c.normally_open, "state": c.state, "conductor_type": c.conductor_type, "length_km": c.length_km,
        "r_ohm_per_km": c.r_ohm_per_km, "x_ohm_per_km": c.x_ohm_per_km, "c_nf_per_km": c.c_nf_per_km,
        "rated_a": c.rated_a, "attrs": c.attrs or {}, "updated_at": c.updated_at,
    }


def neighbours(db: Session, asset_id: str, direction: str) -> list[dict[str, Any]]:
    """Immediate neighbours. direction 'up' = assets that supply this one; 'down' = assets it supplies."""
    if direction == "down":
        q = (select(AssetConnection, Asset).join(Asset, Asset.asset_id == AssetConnection.to_asset_id)
             .where(AssetConnection.from_asset_id == asset_id, Asset.deleted_at.is_(None)))
    else:
        q = (select(AssetConnection, Asset).join(Asset, Asset.asset_id == AssetConnection.from_asset_id)
             .where(AssetConnection.to_asset_id == asset_id, Asset.deleted_at.is_(None)))
    return [
        {"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "connection_id": c.id,
         "connection_type": c.connection_type, "state": c.state, "normally_open": c.normally_open, "switch_state": a.switch_state}
        for c, a in db.execute(q.order_by(Asset.asset_id)).all()
    ]


# ------------------------------------------------------------------ validation
@dataclass
class Check:
    rule: str
    passed: bool
    message: str
    level: str = "error"  # error | warning

    def as_dict(self) -> dict:
        return {"rule": self.rule, "passed": self.passed, "level": self.level, "message": self.message}


def _report(checks: list[Check]) -> dict[str, Any]:
    errors = [c.as_dict() for c in checks if not c.passed and c.level == "error"]
    warnings = [c.as_dict() for c in checks if not c.passed and c.level == "warning"]
    return {"ok": not errors, "errors": errors, "warnings": warnings, "checks": [c.as_dict() for c in checks]}


def _voltages(a: Asset) -> set[float]:
    vals: set[float] = set()
    attrs = a.attrs or {}
    for v in (a.voltage_kv, attrs.get("hv_kv"), attrs.get("lv_kv"), attrs.get("primary_kv"), attrs.get("secondary_kv")):
        if isinstance(v, (int, float)) and v > 0:
            vals.add(float(v))
    return vals


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= VOLTAGE_TOLERANCE * max(a, b, 0.001)


def _voltage_check(fa: Asset, ta: Asset) -> Check:
    f_tr, t_tr = fa.asset_type in TRANSFORMER_TYPES, ta.asset_type in TRANSFORMER_TYPES
    fv, tv = _voltages(fa), _voltages(ta)
    if not fv or not tv:
        return Check("voltage_compatible", False, "Voltage level unknown on one endpoint — compatibility not verified", "warning")
    if f_tr or t_tr:  # a transformer joins two levels: some winding must match the other side
        ok = any(_close(x, y) for x in fv for y in tv)
    else:
        ok = _close(next(iter(fv)), next(iter(tv)))
    return Check("voltage_compatible", ok, "Voltage levels are compatible" if ok else
                 f"Incompatible voltage levels: {fa.asset_id} {sorted(fv)} kV vs {ta.asset_id} {sorted(tv)} kV (only transformers may join different levels)")


def _downstream_ids(db: Session, start: str, types: tuple[str, ...] | None = None) -> set[str]:
    seen, frontier = {start}, [start]
    while frontier:
        q = select(AssetConnection.to_asset_id).where(AssetConnection.from_asset_id.in_(frontier))
        if types:
            q = q.where(AssetConnection.connection_type.in_(types))
        nxt = [x for x in db.scalars(q) if x not in seen]
        seen.update(nxt)
        frontier = nxt
    return seen


def validate_connection(db: Session, from_id: str, to_id: str, ctype: str, normally_open: bool | None = None,
                        exclude_id: int | None = None) -> dict[str, Any]:
    checks: list[Check] = []
    fa = db.scalar(select(Asset).where(Asset.asset_id == from_id, Asset.deleted_at.is_(None)))
    ta = db.scalar(select(Asset).where(Asset.asset_id == to_id, Asset.deleted_at.is_(None)))
    checks.append(Check("endpoints_exist", fa is not None and ta is not None,
                        "Both assets exist" if fa and ta else f"Unknown asset(s): {', '.join(x for x, a in ((from_id, fa), (to_id, ta)) if a is None)}"))
    if fa is None or ta is None:
        return _report(checks)
    checks.append(Check("not_self", from_id != to_id, "Endpoints differ" if from_id != to_id else "An asset cannot connect to itself"))
    allowed = ALLOWED_CONNECTIONS.get((fa.asset_type, ta.asset_type), set())
    checks.append(Check("type_pair_allowed", ctype in allowed,
                        f"{fa.asset_type} → {ta.asset_type} via '{ctype}' is allowed" if ctype in allowed else
                        f"{fa.asset_type} → {ta.asset_type} via '{ctype}' is not a valid electrical connection"
                        + (f" (allowed: {sorted(allowed)})" if allowed else "")))
    if ctype == "switch":
        ok = fa.asset_type in SWITCH_TYPES or ta.asset_type in SWITCH_TYPES
        checks.append(Check("switch_endpoint", ok, "A switch connection must include a switching device (breaker/isolator/switch)" if not ok else "Switching device present"))
    if ctype == "tie":
        checks.append(Check("tie_normally_open", normally_open is not False, "Tie connections should be normally open", "warning"))
    checks.append(_voltage_check(fa, ta))
    dup = db.scalar(select(AssetConnection.id).where(AssetConnection.from_asset_id == from_id, AssetConnection.to_asset_id == to_id,
                                                      AssetConnection.connection_type == ctype, AssetConnection.id != (exclude_id or -1)))
    checks.append(Check("no_duplicate", dup is None, "No duplicate connection" if dup is None else "This connection already exists"))
    if ctype == "feeds":
        if ta.asset_type not in MULTI_PARENT_EXEMPT:
            others = db.scalars(select(AssetConnection.from_asset_id).where(
                AssetConnection.to_asset_id == to_id, AssetConnection.connection_type == "feeds", AssetConnection.id != (exclude_id or -1))).all()
            checks.append(Check("single_parent", not others,
                                "Radial: single supply path" if not others else f"{to_id} is already supplied by {others} (radial feeds allow one parent)"))
        reach = _downstream_ids(db, to_id, ("feeds",))
        checks.append(Check("no_cycle", from_id not in reach, "No supply loop" if from_id not in reach else
                            f"Connecting {from_id}→{to_id} would create a loop ({from_id} is already downstream of {to_id})"))
    return _report(checks)


def _raise_if_invalid(report: dict) -> None:
    if not report["ok"]:
        raise ApiError(422, "invalid_connection", "; ".join(e["message"] for e in report["errors"]), report)


# ------------------------------------------------------------------ connect / disconnect
def create_connection(db: Session, actor: Principal, data: dict[str, Any]) -> tuple[AssetConnection, dict]:
    ctype = data["connection_type"]
    default_open = ctype == "tie"
    no = data.get("normally_open") or default_open
    report = validate_connection(db, data["from_asset_id"], data["to_asset_id"], ctype, no)
    _raise_if_invalid(report)
    state = data.get("state") or ("open" if no else "closed")
    c = AssetConnection(**{**{k: v for k, v in data.items() if k not in ("state", "normally_open")}, "state": state, "normally_open": no})
    db.add(c)
    db.flush()
    snap = conn_out(c)
    for aid in (c.from_asset_id, c.to_asset_id):
        asvc.add_history(db, actor, aid, "connect", None, snap)
    audit.record(db, actor, "connection.create", "connection", c.id, after=snap)
    db.commit()
    hub.publish("topology", {"type": "asset_changed", "asset_ids": [c.from_asset_id, c.to_asset_id], "change": "connected"})
    return c, report


def _get_conn(db: Session, cid: int) -> AssetConnection:
    c = db.get(AssetConnection, cid)
    if c is None:
        raise not_found("Connection not found", "connection_not_found")
    return c


def delete_connection(db: Session, actor: Principal, cid: int) -> None:
    c = _get_conn(db, cid)
    snap = conn_out(c)
    db.delete(c)
    for aid in (snap["from_asset_id"], snap["to_asset_id"]):
        asvc.add_history(db, actor, aid, "disconnect", snap, None)
    audit.record(db, actor, "connection.delete", "connection", cid, before=snap)
    db.commit()
    hub.publish("topology", {"type": "asset_changed", "asset_ids": [snap["from_asset_id"], snap["to_asset_id"]], "change": "disconnected"})


def list_connections(db: Session, asset_id: str | None, ctype: str | None, offset: int, limit: int) -> tuple[list[dict], int]:
    q = select(AssetConnection)
    if asset_id:
        q = q.where(or_(AssetConnection.from_asset_id == asset_id, AssetConnection.to_asset_id == asset_id))
    if ctype:
        q = q.where(AssetConnection.connection_type == ctype)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    return [conn_out(c) for c in db.scalars(q.order_by(AssetConnection.id).offset(offset).limit(limit))], total


# ------------------------------------------------------------------ traversal
def traverse(db: Session, asset_id: str, direction: str = "down", depth: int = 50, include_open: bool = False) -> dict[str, Any]:
    root = asvc.get_active(db, asset_id)
    nodes: dict[str, dict] = {asset_id: {"asset_id": asset_id, "asset_type": root.asset_type, "name": root.name, "depth": 0,
                                         "parent": None, "connection_id": None, "connection_type": None, "state": None, "blocked": False}}
    has_parent: set[str] = set()
    boundary: list[dict] = []
    frontier = [asset_id]
    for d in range(1, max(1, depth) + 1):
        if not frontier:
            break
        fset = set(frontier)
        along = AssetConnection.from_asset_id.in_(frontier) if direction == "down" else AssetConnection.to_asset_id.in_(frontier)
        # tie connections are bidirectional (an alternate supply can flow either way once closed)
        tie_any = and_(AssetConnection.connection_type == "tie",
                       or_(AssetConnection.from_asset_id.in_(frontier), AssetConnection.to_asset_id.in_(frontier)))
        edges = list(db.scalars(select(AssetConnection).where(or_(along, tie_any))))
        cand: dict[str, list[tuple[AssetConnection, str]]] = {}
        for e in edges:
            here = e.from_asset_id if direction == "down" else e.to_asset_id
            nid = e.to_asset_id if direction == "down" else e.from_asset_id
            if e.connection_type == "tie" and here not in fset:
                here, nid = nid, here
            if e.state == "open" and not include_open:
                boundary.append({"connection_id": e.id, "at": here, "toward": nid, "reason": "open_connection"})
                continue
            cand.setdefault(nid, []).append((e, here))
        nxt: list[str] = []
        if cand:
            assets = {a.asset_id: a for a in db.scalars(select(Asset).where(Asset.asset_id.in_(list(cand)), Asset.deleted_at.is_(None)))}
            for nid, es in cand.items():
                a = assets.get(nid)
                e, here = es[0]
                if a is None:
                    continue
                if direction == "up":
                    has_parent.add(here)
                if nid in nodes:
                    continue
                blocked = a.switch_state == "open"
                nodes[nid] = {"asset_id": nid, "asset_type": a.asset_type, "name": a.name, "depth": d, "parent": here,
                              "connection_id": e.id, "connection_type": e.connection_type, "state": e.state, "blocked": blocked}
                if blocked:
                    boundary.append({"connection_id": e.id, "at": nid, "toward": None, "reason": "open_switch"})
                else:
                    nxt.append(nid)
        frontier = nxt
    count_by_type: dict[str, int] = {}
    for n in nodes.values():
        if n["depth"] > 0:
            count_by_type[n["asset_type"]] = count_by_type.get(n["asset_type"], 0) + 1
    return {"asset_id": asset_id, "direction": direction, "depth_limit": depth, "include_open": include_open,
            "nodes": sorted(nodes.values(), key=lambda n: (n["depth"], n["asset_id"])), "count_by_type": count_by_type,
            "boundary": boundary, "_has_parent": has_parent}


def impact(db: Session, asset_id: str, include_open: bool = False) -> dict[str, Any]:
    """Downstream assets + consumers that depend on this asset (outage impact)."""
    t = traverse(db, asset_id, "down", include_open=include_open)
    ids = [n["asset_id"] for n in t["nodes"] if n["depth"] > 0]
    dts = [n["asset_id"] for n in t["nodes"] if n["asset_type"] == "distribution_transformer"]
    meters = [n["asset_id"] for n in t["nodes"] if n["asset_type"] == "smart_meter"]
    n_cons = 0
    if dts or meters:
        n_cons = db.scalar(select(func.count()).select_from(Consumer).where(or_(Consumer.dt_id.in_(dts or [""]), Consumer.meter_id.in_(meters or [""])))) or 0
    t.pop("_has_parent", None)
    t.update(affected_asset_ids=ids, affected_dts=dts, affected_meters=len(meters), affected_consumers=n_cons)
    return t


def upstream_roots(db: Session, asset_id: str) -> dict[str, Any]:
    t = traverse(db, asset_id, "up")
    hp = t.pop("_has_parent")
    roots = [n for n in t["nodes"] if n["asset_id"] not in hp and not n["blocked"]]
    energised = any(r["asset_type"] in SOURCE_TYPES for r in roots)
    return {"asset_id": asset_id, "roots": [r["asset_id"] for r in roots], "energised": energised, "path_nodes": len(t["nodes"])}


# ------------------------------------------------------------------ state changes
def _loop_check(db: Session, endpoints: list[str], exclude: str | None, allow_parallel: bool) -> list[str]:
    energised = [e for e in endpoints if e != exclude and upstream_roots(db, e)["energised"]]
    if len(energised) >= 2 and not allow_parallel:
        raise conflict(
            f"Closing would parallel two energised sources ({', '.join(energised)}); open the other supply point first "
            "(radial operation) or pass allow_parallel=true", "loop_closure", {"energised_sides": energised})
    return energised


def set_connection_state(db: Session, actor: Principal, cid: int, state: str, allow_parallel: bool = False, reason: str | None = None) -> dict:
    c = _get_conn(db, cid)
    if c.state == state:
        return {"changed": False, "connection": conn_out(c)}
    if state == "closed" and c.connection_type == "tie":
        _loop_check(db, [c.from_asset_id, c.to_asset_id], None, allow_parallel)
    before = conn_out(c)
    c.state = state
    snap = conn_out(c)
    for aid in (c.from_asset_id, c.to_asset_id):
        asvc.add_history(db, actor, aid, f"connection.{state}", before, snap, note=reason)
    audit.record(db, actor, f"connection.{state}", "connection", c.id, before=before, after=snap, detail={"reason": reason})
    db.commit()
    hub.publish("topology", {"type": "switch_state", "connection_id": c.id, "from": c.from_asset_id, "to": c.to_asset_id, "state": state})
    return {"changed": True, "connection": snap}


def switch_asset(db: Session, actor: Principal, asset_id: str, action: str, allow_parallel: bool = False, reason: str | None = None) -> dict:
    a = asvc.get_active(db, asset_id)
    if a.asset_type not in SWITCH_TYPES:
        raise conflict(f"'{asset_id}' is a {a.asset_type}, not a switching device", "not_switchable")
    new = "open" if action == "open" else "closed"
    if a.switch_state == new:
        return {"changed": False, "asset_id": asset_id, "state": new}
    edges = list(db.scalars(select(AssetConnection).where(or_(AssetConnection.from_asset_id == asset_id, AssetConnection.to_asset_id == asset_id))))
    is_tie = a.attrs and a.attrs.get("normally_open") is True or any(e.connection_type == "tie" for e in edges)
    if new == "closed" and is_tie:
        sides = [e.to_asset_id if e.from_asset_id == asset_id else e.from_asset_id for e in edges if e.connection_type in ("tie", "feeds", "switch")]
        _loop_check(db, sides, asset_id, allow_parallel)
    before = {"switch_state": a.switch_state}
    a.switch_state = new
    for e in edges:
        if e.connection_type in ("switch", "tie"):
            e.state = new
    asvc.add_history(db, actor, asset_id, f"switch.{new}", before, {"switch_state": new}, note=reason)
    audit.record(db, actor, f"asset.switch_{new}", "asset", asset_id, before=before, after={"switch_state": new}, detail={"reason": reason})
    db.commit()
    hub.publish("topology", {"type": "switch_state", "asset_id": asset_id, "state": new})
    imp = impact(db, asset_id, include_open=True) if new == "open" else None  # what it WAS supplying
    return {"changed": True, "asset_id": asset_id, "state": new,
            "downstream_assets": len(imp["affected_asset_ids"]) if imp else None,
            "affected_consumers": imp["affected_consumers"] if imp else None}
