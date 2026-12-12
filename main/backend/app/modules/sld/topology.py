"""DB -> engine topology records for `engines.sld.autolayout`."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.errors import unprocessable
from app.core.principal import Principal
from app.models.assets import Asset, AssetConnection, Consumer
from app.modules.assets import service as asvc

# asset types that can appear on an SLD (consumers are folded into one aggregated load node per DT)
SLD_ASSET_TYPES = (
    "grid_source", "power_transformer", "busbar", "circuit_breaker", "isolator", "feeder", "lt_feeder", "distribution_transformer",
    "switch", "capacitor_bank", "solar_pv", "wind", "bess", "other_der", "smart_meter",
)


def _asset_rec(a: Asset) -> dict[str, Any]:
    attrs = dict(a.attrs or {})
    return {
        "asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva,
        "rated_a": a.rated_a, "rated_kw": a.rated_kw, "state": a.switch_state, "status": a.status, "parent_asset_id": a.parent_asset_id,
        "substation_id": a.substation_id, "feeder_id": a.feeder_id, "attrs": attrs,
    }


def _conn_rec(c: AssetConnection) -> dict[str, Any]:
    return {"from": c.from_asset_id, "to": c.to_asset_id, "connection_type": c.connection_type, "normally_open": c.normally_open,
            "state": c.state, "conductor_type": c.conductor_type, "length_km": c.length_km}


_TRUNK = ("feeds", "tie", "switch", "busbar")
_DER_TYPES = ("solar_pv", "wind", "bess", "other_der")


def insert_taps(nodes: list[dict], edges: list[dict]) -> tuple[list[dict], list[dict]]:
    """Represent a feeder trunk correctly on a single-line diagram.

    Network models (including the simulator's) often store a trunk as a chain  DT-1 -> sectionaliser -> DT-2 -> ...  i.e. each
    distribution transformer is at once a TAP POINT and a pass-through for the trunk. A transformer can only have ONE HV and ONE
    LV connection, so for every DT that has two or more trunk-type links we insert a small 11 kV tap bus `TAP:<dt>`: the trunk
    links move onto the tap bus and the DT hangs off it (LT/DER links stay on the DT). The tap bus is later flagged as a diagram
    helper (no asset of its own): approval resolves `TAP:<dt>` back to the DT, so registry connectivity is unchanged.
    """
    by_id = {n["asset_id"]: n for n in nodes}
    dts = {a for a, n in by_id.items() if n["asset_type"] == "distribution_transformer"}
    inc: dict[str, int] = defaultdict(int)
    for e in edges:
        if e["connection_type"] in _TRUNK:
            for end in (e["from"], e["to"]):
                if end in dts:
                    inc[end] += 1
    taps = {d for d, n in inc.items() if n >= 2}
    if not taps:
        return nodes, edges
    out_edges = []
    for e in edges:
        f, t_ = e["from"], e["to"]
        if e["connection_type"] in _TRUNK:
            f = f"TAP:{f}" if f in taps else f
            t_ = f"TAP:{t_}" if t_ in taps else t_
        out_edges.append({**e, "from": f, "to": t_})
    out_nodes = []
    for n in nodes:
        # the DT's parent link would re-create the direct DT->DT chain: connectivity comes from the (rewritten) explicit edges
        out_nodes.append({**n, "parent_asset_id": None} if n["asset_id"] in taps else n)
    for d in sorted(taps):
        dn = by_id[d]
        v = dn.get("voltage_kv") or (dn.get("attrs") or {}).get("hv_kv")
        out_nodes.append({"asset_id": f"TAP:{d}", "asset_type": "busbar", "name": f"Tap {d}", "voltage_kv": v, "rated_kva": None, "rated_a": None, "rated_kw": None,
                          "state": None, "status": "in_service", "parent_asset_id": None, "substation_id": dn.get("substation_id"), "feeder_id": dn.get("feeder_id"),
                          "attrs": {"tap_of": d}})
        out_edges.append({"from": f"TAP:{d}", "to": d, "connection_type": "feeds", "normally_open": False, "state": "closed", "conductor_type": None, "length_km": None})
    return out_nodes, out_edges


def resolve_scope(db: Session, user: Principal, scope: dict[str, Any]) -> dict[str, Any]:
    """Validate the requested scope against the registry; returns {type,id,name,substation_id,org_unit_id}."""
    st = scope["type"]
    if st == "network":
        return {"type": "network", "id": None, "name": "Distribution network", "substation_id": None, "org_unit_id": None}
    if not scope.get("id"):
        raise unprocessable(f"scope.id is required for scope type '{st}'", "scope_id_required")
    a = asvc.get_active(db, scope["id"], user)  # 404 when absent / outside the caller's org scope
    if st == "substation":
        if a.asset_type != "substation":
            raise unprocessable(f"'{a.asset_id}' is a {a.asset_type}, not a substation", "invalid_scope")
        return {"type": st, "id": a.asset_id, "name": a.name, "substation_id": a.asset_id, "org_unit_id": a.org_unit_id}
    if a.asset_type not in ("feeder", "lt_feeder"):
        raise unprocessable(f"'{a.asset_id}' is a {a.asset_type}, not a feeder", "invalid_scope")
    return {"type": st, "id": a.asset_id, "name": a.name, "substation_id": a.substation_id, "org_unit_id": a.org_unit_id}


def load_topology(db: Session, user: Principal, scope: dict[str, Any], *, include_meters: bool = False, include_loads: bool = True) -> tuple[list[dict], list[dict], list[str]]:
    """Asset + connection records (and consumer rows folded to DT loads) covering `scope` plus tie neighbours (stubs)."""
    types = list(SLD_ASSET_TYPES) if include_meters else [t for t in SLD_ASSET_TYPES if t != "smart_meter"]
    st = scope["type"]
    stmt = select(Asset).where(Asset.deleted_at.is_(None), Asset.asset_type.in_(types))
    scope_unit = asvc.scoped_filter(db, user)
    if scope_unit is not None:
        stmt = stmt.where(scope_unit)
    if st in ("substation", "feeder"):
        sid = scope["substation_id"]
        stmt = stmt.where(or_(Asset.substation_id == sid, Asset.asset_id == scope.get("id")))
    assets = {a.asset_id: a for a in db.scalars(stmt)}
    inside = set(assets)
    # connections touching the scope (explicit edges are what the layout draws)
    conns: list[AssetConnection] = []
    if inside:
        q = select(AssetConnection).where(or_(AssetConnection.from_asset_id.in_(inside), AssetConnection.to_asset_id.in_(inside)))
        conns = list(db.scalars(q))
    # tie neighbours outside the scope become stubs
    extra = {x for c in conns if c.connection_type == "tie" for x in (c.from_asset_id, c.to_asset_id)} - inside
    if extra:
        for a in db.scalars(select(Asset).where(Asset.asset_id.in_(extra), Asset.deleted_at.is_(None), Asset.asset_type.in_(types))):
            assets[a.asset_id] = a
    keep = set(assets)
    nodes = [_asset_rec(a) for a in assets.values()]
    edges = [_conn_rec(c) for c in conns if c.from_asset_id in keep and c.to_asset_id in keep]
    # the registry stores DER links as DER -> host (see connection rules); the diagram hangs a DER BELOW its host (host -> DER)
    for e in edges:
        if e["connection_type"] == "der" and assets[e["from"]].asset_type in _DER_TYPES and assets[e["to"]].asset_type not in _DER_TYPES:
            e["from"], e["to"] = e["to"], e["from"]
    # a DER hosted on a distribution transformer connects on its LV side: draw it at the attachment voltage (registry untouched)
    notes: list[str] = []
    by = {n["asset_id"]: n for n in nodes}
    for e in edges:
        if e["connection_type"] == "der" and assets[e["from"]].asset_type == "distribution_transformer" and e["to"] in by:
            host = by[e["from"]]
            lv = (host.get("attrs") or {}).get("lv_kv") or 0.433
            cur = by[e["to"]].get("voltage_kv")
            if cur is not None and abs(cur - lv) > 0.05:
                by[e["to"]] = {**by[e["to"]], "voltage_kv": lv}
                notes.append(f"{e['to']}: drawn at the LV side of {e['from']} ({lv:g} kV); the registry lists {cur:g} kV")
    nodes = [by[n["asset_id"]] for n in nodes]
    if include_loads:
        dts = [a.asset_id for a in assets.values() if a.asset_type == "distribution_transformer"]
        if dts:
            for c in db.scalars(select(Consumer).where(Consumer.dt_id.in_(dts), Consumer.status != "deleted")):
                nodes.append({"asset_id": c.consumer_id, "asset_type": "consumer", "name": c.name or c.consumer_id, "dt_id": c.dt_id,
                              "connected_load_kw": c.connected_load_kw, "parent_asset_id": c.dt_id, "substation_id": c.substation_id,
                              "feeder_id": c.feeder_id, "attrs": {}})
    # explicit connectivity rows fully describe the topology: a stale `parent_asset_id` hint on an asset that HAS explicit
    # connections would make the layout re-create a direct (wrong) link, so only use the hint for otherwise unconnected assets
    touched = {x for e in edges for x in (e["from"], e["to"])}
    nodes = [{**n, "parent_asset_id": None} if n["asset_id"] in touched and n["asset_type"] != "consumer" else n for n in nodes]
    nodes, edges = insert_taps(nodes, edges)
    return nodes, edges, notes
