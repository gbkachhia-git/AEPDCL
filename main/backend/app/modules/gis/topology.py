"""Connectivity graph for the Topology view (M15): nodes + edges for a substation or a feeder, with live status per node and a
deterministic tidy-tree layout (so the same network always draws the same way and the layout is unit-testable)."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.errors import unprocessable
from app.core.principal import Principal
from app.models.assets import Asset, AssetConnection
from app.models.telemetry import TelemetryLatest
from app.modules.assets import connectivity
from app.modules.assets import service as asvc
from app.modules.gis import features as F
from app.modules.gis import status as st

X_STEP, Y_STEP = 250.0, 74.0
MAX_NODES = 900
NETWORK_TYPES = ("grid_source", "busbar", "power_transformer", "circuit_breaker", "isolator", "feeder", "distribution_transformer", "switch",
                 "capacitor_bank", "solar_pv", "bess", "wind", "other_der")


def _collect(db: Session, user: Principal, a: Asset, include_meters: bool) -> list[Asset]:
    types = list(NETWORK_TYPES) + (["smart_meter"] if include_meters else [])
    if a.asset_type == "substation":
        return list(db.scalars(select(Asset).where(Asset.substation_id == a.asset_id, Asset.asset_type.in_(types), Asset.deleted_at.is_(None)).order_by(Asset.asset_id)))
    if a.asset_type == "feeder":
        own = list(db.scalars(select(Asset).where(Asset.feeder_id == a.asset_id, Asset.asset_type.in_(types), Asset.deleted_at.is_(None)).order_by(Asset.asset_id)))
        up = connectivity.traverse(db, a.asset_id, "up", 20)
        up_ids = [n["asset_id"] for n in up["nodes"] if n["depth"] > 0]
        have = {x.asset_id for x in own} | {a.asset_id}
        extra = list(db.scalars(select(Asset).where(Asset.asset_id.in_([i for i in up_ids if i not in have] or [""]), Asset.deleted_at.is_(None))))
        return ([a] if a.asset_id not in {x.asset_id for x in own} else []) + own + extra
    raise unprocessable(f"Topology scope must be a substation or a feeder; {a.asset_id} is a {a.asset_type}", "invalid_scope")


def _layout(node_ids: list[str], edges: list[tuple[str, str]]) -> dict[str, tuple[float, float]]:
    """Tidy tree: x = depth, y = leaf order (parents centred over their children). Ties are not part of the tree."""
    children: dict[str, list[str]] = defaultdict(list)
    has_parent: set[str] = set()
    for s, t in edges:
        if t not in has_parent and s != t:
            children[s].append(t)
            has_parent.add(t)
    roots = [n for n in node_ids if n not in has_parent]
    pos: dict[str, tuple[float, float]] = {}
    counter = [0.0]
    seen: set[str] = set()

    def place(n: str, depth: int) -> float:
        seen.add(n)
        kids = [k for k in children.get(n, []) if k not in seen]
        if not kids:
            y = counter[0]
            counter[0] += 1.0
        else:
            ys = [place(k, depth + 1) for k in kids]
            y = (ys[0] + ys[-1]) / 2.0
        pos[n] = (depth * X_STEP, y * Y_STEP)
        return y

    for r in sorted(roots):
        place(r, 0)
    for n in node_ids:           # cycles / unreachable leftovers
        if n not in pos:
            place(n, 0)
    return pos


def topology(db: Session, user: Principal, scope: str, include_meters: bool = False) -> dict[str, Any]:
    a = asvc.get_active(db, scope, user)
    assets = _collect(db, user, a, include_meters)
    truncated = len(assets) > MAX_NODES
    assets = assets[:MAX_NODES]
    by_id = {x.asset_id: x for x in assets}
    ids = list(by_id)
    conns = list(db.scalars(select(AssetConnection).where(or_(AssetConnection.from_asset_id.in_(ids), AssetConnection.to_asset_id.in_(ids)))))
    tel = {t.asset_id: t for t in db.scalars(select(TelemetryLatest).where(TelemetryLatest.asset_id.in_(ids)))}
    ties = {c.from_asset_id for c in conns if c.connection_type == "tie"} | {c.to_asset_id for c in conns if c.connection_type == "tie"}
    now, stale_after = st.utcnow(), st.stale_after_s()

    # ghosts: tie neighbours outside the scope (shown dashed, so restoration options are visible)
    ghost_ids: dict[str, Asset] = {}
    for c in conns:
        if c.connection_type == "tie":
            for end in (c.from_asset_id, c.to_asset_id):
                if end not in by_id:
                    ghost_ids[end] = None  # type: ignore[assignment]
    if ghost_ids:  # second hop: follow the tie switch to the supply point on the other side (the alternate feeder / transformer)
        have_c = {c.id for c in conns}
        for c in db.scalars(select(AssetConnection).where(AssetConnection.connection_type == "tie",
                                                          or_(AssetConnection.from_asset_id.in_(list(ghost_ids)), AssetConnection.to_asset_id.in_(list(ghost_ids))))):
            if c.id not in have_c:
                conns.append(c)
                have_c.add(c.id)
            for end in (c.from_asset_id, c.to_asset_id):
                if end not in by_id:
                    ghost_ids.setdefault(end, None)  # type: ignore[arg-type]
    if ghost_ids:
        for g in db.scalars(select(Asset).where(Asset.asset_id.in_(list(ghost_ids)), Asset.deleted_at.is_(None))):
            ghost_ids[g.asset_id] = g
        ghost_ids = {k: v for k, v in ghost_ids.items() if v is not None}

    tree_edges = [(c.from_asset_id, c.to_asset_id) for c in conns if c.connection_type != "tie" and c.from_asset_id in by_id and c.to_asset_id in by_id]
    pos = _layout(ids, tree_edges)
    max_x = max((p[0] for p in pos.values()), default=0.0)
    max_y = max((p[1] for p in pos.values()), default=0.0)

    def node(x: Asset, ghost: bool = False, xy: tuple[float, float] | None = None) -> dict[str, Any]:
        snap = st.derive(x.asset_type, x.status, x.switch_state, F.is_normally_open(x, ties), tel.get(x.asset_id), now, stale_after)
        cls, val, unit = st.metric_view(snap, "status")
        px, py = xy if xy else pos.get(x.asset_id, (0.0, 0.0))
        return {"id": x.asset_id, "asset_type": x.asset_type, "name": x.name, "voltage_kv": x.voltage_kv, "rated_kva": x.rated_kva, "feeder_id": x.feeder_id,
                "substation_id": x.substation_id, "cls": cls, "color": st.color_for(cls), "loading_pct": snap.loading_pct, "v_pu": snap.v_pu, "position": snap.position,
                "de": snap.de_energised, "comm": snap.comm, "ghost": ghost, "x": px, "y": py}

    nodes = [node(x) for x in assets]
    ghosts = [node(g, True, (max_x + X_STEP, i * Y_STEP)) for i, g in enumerate(ghost_ids.values())]
    all_ids = set(by_id) | set(ghost_ids)
    by_node = {n["id"]: n for n in nodes + ghosts}
    edges = []
    for c in conns:
        if c.from_asset_id not in all_ids or c.to_asset_id not in all_ids:
            continue
        s, t = by_node[c.from_asset_id], by_node[c.to_asset_id]
        is_open = c.state == "open" or (t["position"] == "open" and c.connection_type in ("switch", "busbar")) or (s["position"] == "open" and c.connection_type in ("switch", "busbar"))
        edges.append({"id": f"e{c.id}", "source": c.from_asset_id, "target": c.to_asset_id, "type": c.connection_type, "state": "open" if is_open else "closed",
                      "normally_open": bool(c.normally_open), "energised": not (s["de"] or t["de"] or is_open), "length_km": c.length_km})
    counts: dict[str, int] = defaultdict(int)
    for n in nodes:
        counts[n["asset_type"]] += 1
    return {"scope": {"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name}, "nodes": nodes, "ghosts": ghosts, "edges": edges, "counts": dict(counts),
            "layout": {"width": max_x + X_STEP * (2 if ghosts else 1), "height": max_y + Y_STEP, "x_step": X_STEP, "y_step": Y_STEP}, "truncated": truncated,
            "include_meters": include_meters, "as_of": now, "data_class": "measured", "basis": "asset_connections (model state) + latest telemetry"}
