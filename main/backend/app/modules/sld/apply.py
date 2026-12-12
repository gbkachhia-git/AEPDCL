"""Apply an APPROVED SLD change set (engines.sld.topology_changes) to the asset registry / connectivity tables.

Contract
* All-or-nothing: nothing in this module commits. The caller owns the transaction (commit on success, rollback on
  `ApiError`). Every operation is validated against the platform's own rules (`connectivity.validate_connection`:
  type matrix, voltage compatibility, single supply path, no supply loops) *after* the preceding operations were
  flushed, so the validation sees the state the registry will actually have.
* Operational switch-state changes (`switch_state`) are NOT registry edits: they are reported as `deferred`
  (they must go through the control path with human approval).
* Helper nodes of the diagram (junction busbars `JCT:<asset>`, aggregated loads `LOAD:<dt>`) are resolved/ignored.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.errors import ApiError
from app.core.principal import Principal
from app.models.assets import Asset, AssetConnection
from app.modules.assets import connectivity as conn
from app.modules.assets import service as asvc
from app.modules.assets.constants import ALLOWED_CONNECTIONS, SWITCH_TYPES

SLD_TO_ASSET = {
    "grid_source": "grid_source", "busbar": "busbar", "power_transformer": "power_transformer", "circuit_breaker": "circuit_breaker",
    "isolator": "isolator", "switch": "switch", "feeder": "feeder", "distribution_transformer": "distribution_transformer",
    "capacitor_bank": "capacitor_bank", "generator": "other_der", "solar_pv": "solar_pv", "battery": "bess", "load": "consumer", "meter": "smart_meter",
}
_CTYPE_PREF = ("feeds", "switch", "busbar", "lt", "der", "tie")
_SUPPLY_RANK = {"grid_source": 0, "substation": 0, "busbar": 1, "power_transformer": 2, "circuit_breaker": 3, "isolator": 4, "switch": 5, "feeder": 6,
                "capacitor_bank": 7, "distribution_transformer": 7, "lt_feeder": 8, "smart_meter": 9, "consumer": 10}
_APPLY_ORDER = {"add_asset": 0, "modify_asset": 1, "disconnect": 2, "connect": 3, "modify_connection": 4, "remove_asset": 5, "switch_state": 9}


class Conflict(Exception):
    def __init__(self, op: dict, code: str, message: str):
        self.op, self.code, self.message = op, code, message


def _helper_owner(key: str | None, helpers: dict[str, dict]) -> tuple[str | None, bool]:
    """(registry asset id, skip?) for an edge/asset key that may be a diagram helper node."""
    if key is None:
        return None, True
    h = helpers.get(key)
    if key.startswith("LOAD:") or (h and h.get("virtual")):
        return None, True
    if key.startswith(("JCT:", "TAP:")) or (h and h.get("junction")):
        return key.split(":", 1)[1] if ":" in key else None, False
    return key, False


def _rating_fields(rating: Any, unit: str | None) -> dict[str, float]:
    if rating in (None, ""):
        return {}
    try:
        v = float(rating)
    except (TypeError, ValueError):
        return {}
    u = (unit or "").lower()
    if u == "mva":
        return {"rated_kva": v * 1000.0}
    if u == "kva":
        return {"rated_kva": v}
    if u == "a":
        return {"rated_a": v}
    if u == "kw":
        return {"rated_kw": v}
    return {}


def _current_unit(a: Asset) -> str:
    return "kVA" if a.rated_kva is not None else "A" if a.rated_a is not None else "kW" if a.rated_kw is not None else "kVA"


def _by_key(db: Session, key: str) -> Asset | None:
    return db.scalar(select(Asset).where(Asset.asset_id == key, Asset.deleted_at.is_(None)))


def _pick_connection(fa: Asset, ta: Asset, hint: str | None, normally_open: bool) -> tuple[str, str, str] | None:
    """(from_id, to_id, connection_type) honouring the registry's allowed type pairs; tries the given orientation, then flipped."""
    order = [(fa, ta), (ta, fa)]
    # when the pair is valid in BOTH directions the drag direction says nothing about supply: orient by the supply hierarchy
    # (grid source -> busbar -> transformer -> breaker/isolator -> feeder ...), falling back to the drawn direction on a tie
    if ALLOWED_CONNECTIONS.get((fa.asset_type, ta.asset_type)) and ALLOWED_CONNECTIONS.get((ta.asset_type, fa.asset_type)):
        if _SUPPLY_RANK.get(ta.asset_type, 50) < _SUPPLY_RANK.get(fa.asset_type, 50):
            order = [(ta, fa), (fa, ta)]
    for f, t in order:
        allowed = ALLOWED_CONNECTIONS.get((f.asset_type, t.asset_type), set())
        if not allowed:
            continue
        if normally_open and "tie" in allowed:
            return f.asset_id, t.asset_id, "tie"
        if hint in allowed:
            return f.asset_id, t.asset_id, hint
        for c in _CTYPE_PREF:
            if c in allowed and c != "tie":
                return f.asset_id, t.asset_id, c
        return f.asset_id, t.asset_id, sorted(allowed)[0]
    return None


def apply_changes(db: Session, actor: Principal, changes: list[dict], *, diagram_id: int, version: int, scope_substation: str | None,
                  helpers: dict[str, dict], node_data: dict[str, dict] | None = None) -> dict[str, Any]:
    """Execute `changes` in the caller's transaction. Returns {applied: [...], deferred: [...], skipped: [...], touched_assets: [...]}.
    Raises ApiError(409 'topology_conflict') listing EVERY conflict found (the caller must roll back)."""
    ordered = sorted(changes, key=lambda c: _APPLY_ORDER.get(c["op"], 5))
    applied: list[dict] = []
    deferred: list[dict] = []
    skipped: list[dict] = []
    conflicts: list[dict] = []
    touched: set[str] = set()
    now = datetime.now(timezone.utc)
    ctx = {"sld_diagram_id": diagram_id, "sld_version": version}
    # neighbours implied by connect ops (used to inherit substation/feeder/parent for NEW assets)
    nbrs: dict[str, list[str]] = {}
    for c in changes:
        if c["op"] == "connect":
            a, _ = _helper_owner(c["from_asset_id"], helpers)
            b, _ = _helper_owner(c["to_asset_id"], helpers)
            if a and b and a != b:
                nbrs.setdefault(a, []).append(b)
                nbrs.setdefault(b, []).append(a)

    def fail(op: dict, code: str, msg: str) -> None:
        conflicts.append({"op": op.get("op"), "asset_id": op.get("asset_id") or op.get("from_asset_id"), "to_asset_id": op.get("to_asset_id"), "code": code, "message": msg})

    def note(op: dict, **extra: Any) -> None:
        applied.append({"op": op["op"], **{k: op.get(k) for k in ("asset_id", "from_asset_id", "to_asset_id") if op.get(k)}, **extra})

    for op in ordered:
        kind = op["op"]
        try:
            if kind == "add_asset":
                _add_asset(db, actor, op, nbrs, scope_substation, ctx, now)
                touched.add(op["asset_id"])
                note(op, asset_type=SLD_TO_ASSET.get(op["asset_type"]))
            elif kind == "modify_asset":
                what = _modify_asset(db, actor, op, (node_data or {}).get(op.get("node_id") or "") or {})
                touched.add(op["asset_id"])
                note(op, changed=what)
            elif kind == "remove_asset":
                _remove_asset(db, actor, op)
                touched.add(op["asset_id"])
                note(op)
            elif kind in ("connect", "disconnect", "modify_connection"):
                a, skip_a = _helper_owner(op.get("from_asset_id"), helpers)
                b, skip_b = _helper_owner(op.get("to_asset_id"), helpers)
                if skip_a or skip_b or a == b or a is None or b is None:
                    skipped.append({"op": kind, "from_asset_id": op.get("from_asset_id"), "to_asset_id": op.get("to_asset_id"),
                                    "reason": "diagram helper link (aggregated load / junction) - not a registry connection"})
                    continue
                if kind == "connect":
                    _connect(db, actor, op, a, b)
                elif kind == "disconnect":
                    _disconnect(db, actor, op, a, b)
                else:
                    _modify_connection(db, actor, op, a, b)
                touched.update((a, b))
                note(op, from_asset_id=a, to_asset_id=b)
            elif kind == "switch_state":
                deferred.append({"op": kind, "asset_id": op.get("asset_id"), "from": op.get("from"), "to": op.get("to"),
                                 "reason": "operational state change: execute through the control path with human approval (not a registry edit)"})
            else:
                skipped.append({"op": kind, "reason": "unsupported operation"})
        except Conflict as c:
            fail(c.op, c.code, c.message)
    # an asset removed from the diagram must not leave connections the diagram never showed
    for op in ordered:
        if op["op"] == "remove_asset":
            left = db.scalar(select(func.count()).select_from(AssetConnection).where(
                or_(AssetConnection.from_asset_id == op["asset_id"], AssetConnection.to_asset_id == op["asset_id"])))
            if left:
                fail(op, "asset_still_connected", f"'{op['asset_id']}' still has {left} connection(s) in the registry that the diagram does not show - disconnect them explicitly")
    if conflicts:
        raise ApiError(409, "topology_conflict", f"{len(conflicts)} change(s) cannot be applied; nothing was changed", {"conflicts": conflicts})
    return {"applied": applied, "deferred": deferred, "skipped": skipped, "touched_assets": sorted(touched), "applied_at": now.isoformat()}


# ---------------------------------------------------------------------------------------------- operations
def _add_asset(db: Session, actor: Principal, op: dict, nbrs: dict[str, list[str]], scope_substation: str | None, ctx: dict, now: datetime) -> None:
    aid = (op.get("asset_id") or "").strip()
    if not aid:
        raise Conflict(op, "missing_asset_id", f"new {op.get('asset_type')} '{op.get('label')}' has no asset id - set one in the properties panel")
    atype = SLD_TO_ASSET.get(op["asset_type"])
    if atype is None:
        raise Conflict(op, "unsupported_type", f"cannot register a '{op['asset_type']}' node as an asset")
    exists = db.scalar(select(Asset).where(Asset.asset_id == aid))
    if exists is not None and exists.deleted_at is None:
        raise Conflict(op, "asset_exists", f"asset '{aid}' already exists in the registry")
    p = op.get("properties") or {}
    attrs: dict[str, Any] = {"created_via": "sld_editor", **ctx}
    for k in ("hv_kv", "lv_kv"):
        if p.get(k) is not None:
            attrs[k] = p[k]
    if p.get("normally_open"):
        attrs["normally_open"] = True
    vkv = p.get("voltage_kv") if p.get("voltage_kv") is not None else p.get("hv_kv")
    nb_assets = [x for x in (_by_key(db, n) for n in nbrs.get(aid, [])) if x]
    sub = scope_substation or next((x.substation_id for x in nb_assets if x.substation_id), None)
    org = next((x.org_unit_id for x in nb_assets if x.org_unit_id), None)
    feeder = aid if atype == "feeder" else next((x.feeder_id or (x.asset_id if x.asset_type == "feeder" else None) for x in nb_assets if x.feeder_id or x.asset_type == "feeder"), None)
    upstream = next((x.asset_id for x in nb_assets if ALLOWED_CONNECTIONS.get((x.asset_type, atype))), None)
    a = exists or Asset(asset_id=aid, asset_type=atype, name=p.get("label") or aid)
    a.asset_type, a.name = atype, p.get("label") or aid
    a.voltage_kv, a.status = vkv, p.get("status") or "in_service"
    a.substation_id, a.feeder_id, a.parent_asset_id, a.org_unit_id = sub, feeder, upstream, org
    a.attrs, a.deleted_at, a.source_system = attrs, None, "sld_editor"
    for k, v in _rating_fields(p.get("rating"), p.get("rating_unit")).items():
        setattr(a, k, v)
    if atype in SWITCH_TYPES:
        a.switch_state = p.get("state") or ("open" if p.get("normally_open") else "closed")
    a.container_id = asvc.compute_container(atype, sub, feeder, upstream, asvc._ptype_lookup(db))
    asvc.apply_geometry(a)
    if exists is None:
        db.add(a)
    db.flush()
    snap = asvc.snapshot(a)
    asvc.add_history(db, actor, aid, "create", None, snap, note=f"created from SLD {ctx['sld_diagram_id']} v{ctx['sld_version']}")
    audit.record(db, actor, "asset.create", "asset", aid, after=snap, detail={"via": "sld_approval", **ctx})


def _modify_asset(db: Session, actor: Principal, op: dict, node: dict) -> list[str]:
    a = _by_key(db, op["asset_id"])
    if a is None:
        raise Conflict(op, "asset_not_found", f"asset '{op['asset_id']}' not found in the registry")
    ch = op.get("changes") or {}
    if "type" in ch:
        raise Conflict(op, "type_change", f"changing the type of '{a.asset_id}' ({ch['type']['before']} -> {ch['type']['after']}) is not supported - remove and re-create it")
    if "asset_id" in ch:
        raise Conflict(op, "rename", "changing an asset id is not supported")
    before = asvc.snapshot(a)
    attrs = dict(a.attrs or {})
    done: list[str] = []
    for k, v in ch.items():
        new = v["after"]
        if k == "voltage_kv":
            a.voltage_kv = new
        elif k in ("hv_kv", "lv_kv"):
            attrs[k] = new
        elif k in ("rating", "rating_unit"):
            r = ch["rating"]["after"] if "rating" in ch else node.get("rating")
            u = ch["rating_unit"]["after"] if "rating_unit" in ch else (node.get("rating_unit") or _current_unit(a))
            fields = _rating_fields(r, u)
            if not fields:
                raise Conflict(op, "rating_unit", f"cannot set the rating of '{a.asset_id}': unit '{u}' is not supported (use kVA, MVA, A or kW)")
            for fk, fv in fields.items():
                setattr(a, fk, fv)
        elif k == "status":
            a.status = new or a.status
        elif k == "normally_open":
            attrs["normally_open"] = bool(new)
        else:
            continue
        done.append(k)
    a.attrs = attrs
    after = asvc.snapshot(a)
    b, af = asvc._diff(before, after)
    if b or af or done:
        asvc.add_history(db, actor, a.asset_id, "update", b, af, note="via SLD approval")
        audit.record(db, actor, "asset.update", "asset", a.asset_id, before=b, after=af, detail={"via": "sld_approval", "properties": done})
        a.updated_at = datetime.now(timezone.utc)
    return done


def _remove_asset(db: Session, actor: Principal, op: dict) -> None:
    a = _by_key(db, op["asset_id"])
    if a is None:
        raise Conflict(op, "asset_not_found", f"asset '{op['asset_id']}' not found in the registry")
    kids = db.scalar(select(func.count()).select_from(Asset).where(Asset.container_id == a.asset_id, Asset.deleted_at.is_(None))) or 0
    if kids:
        raise Conflict(op, "has_dependents", f"'{a.asset_id}' contains {kids} asset(s); re-home or remove them first")
    before = asvc.snapshot(a)
    a.deleted_at, a.status = datetime.now(timezone.utc), "out_of_service"
    asvc.add_history(db, actor, a.asset_id, "delete", before, None, note="removed via SLD approval")
    audit.record(db, actor, "asset.delete", "asset", a.asset_id, before=before, detail={"via": "sld_approval"})


def _connect(db: Session, actor: Principal, op: dict, a: str, b: str) -> None:
    fa, ta = _by_key(db, a), _by_key(db, b)
    if fa is None or ta is None:
        raise Conflict(op, "asset_not_found", f"cannot connect {a} - {b}: unknown asset(s) {[x for x, y in ((a, fa), (b, ta)) if y is None]}")
    no = bool(op.get("normally_open"))
    pick = _pick_connection(fa, ta, op.get("connection_type"), no)
    if pick is None:
        raise Conflict(op, "type_pair_not_allowed", f"{fa.asset_type} {a} and {ta.asset_type} {b} cannot be electrically connected")
    f_id, t_id, ctype = pick
    existing = db.scalar(select(AssetConnection).where(or_(
        (AssetConnection.from_asset_id == a) & (AssetConnection.to_asset_id == b), (AssetConnection.from_asset_id == b) & (AssetConnection.to_asset_id == a))))
    if existing is not None:
        return  # already connected in the registry (idempotent)
    report = conn.validate_connection(db, f_id, t_id, ctype, no or None)
    if not report["ok"]:
        raise Conflict(op, "invalid_connection", "; ".join(e["message"] for e in report["errors"]))
    c = AssetConnection(from_asset_id=f_id, to_asset_id=t_id, connection_type=ctype, normally_open=no or ctype == "tie",
                        state="open" if (no or ctype == "tie") else "closed")
    db.add(c)
    db.flush()
    snap = conn.conn_out(c)
    for aid in (f_id, t_id):
        asvc.add_history(db, actor, aid, "connect", None, snap, note="via SLD approval")
    audit.record(db, actor, "connection.create", "connection", c.id, after=snap, detail={"via": "sld_approval"})


def _find_conn(db: Session, a: str, b: str) -> list[AssetConnection]:
    return list(db.scalars(select(AssetConnection).where(or_(
        (AssetConnection.from_asset_id == a) & (AssetConnection.to_asset_id == b), (AssetConnection.from_asset_id == b) & (AssetConnection.to_asset_id == a)))))


def _disconnect(db: Session, actor: Principal, op: dict, a: str, b: str) -> None:
    rows = _find_conn(db, a, b)
    if not rows:
        raise Conflict(op, "connection_not_found", f"no registry connection between {a} and {b} (the diagram baseline is out of date?)")
    for c in rows:
        snap = conn.conn_out(c)
        db.execute(delete(AssetConnection).where(AssetConnection.id == c.id))
        for aid in (c.from_asset_id, c.to_asset_id):
            asvc.add_history(db, actor, aid, "disconnect", snap, None, note="via SLD approval")
        audit.record(db, actor, "connection.delete", "connection", c.id, before=snap, detail={"via": "sld_approval"})
    db.flush()


def _modify_connection(db: Session, actor: Principal, op: dict, a: str, b: str) -> None:
    rows = _find_conn(db, a, b)
    if not rows:
        raise Conflict(op, "connection_not_found", f"no registry connection between {a} and {b}")
    ch = op.get("changes") or {}
    if "connection_type" in ch:
        raise Conflict(op, "type_change", "changing a connection's type is not supported - disconnect and connect again")
    for c in rows:
        before = conn.conn_out(c)
        if "normally_open" in ch:
            c.normally_open = bool(ch["normally_open"]["after"])
            c.state = "open" if c.normally_open else "closed"
        if "conductor_type" in ch:
            c.conductor_type = ch["conductor_type"]["after"]
        if "length_km" in ch:
            c.length_km = ch["length_km"]["after"]
        snap = conn.conn_out(c)
        for aid in (c.from_asset_id, c.to_asset_id):
            asvc.add_history(db, actor, aid, "connection.update", before, snap, note="via SLD approval")
        audit.record(db, actor, "connection.update", "connection", c.id, before=before, after=snap, detail={"via": "sld_approval"})
    db.flush()
