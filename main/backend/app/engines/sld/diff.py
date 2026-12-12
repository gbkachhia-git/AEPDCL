"""Version comparison and topology-change extraction for SLDs.

* ``diff_versions(a, b)`` - structural diff of two diagram versions: added / removed / moved / changed nodes and edges
  (with per-property before/after), plus a summary.  Layout-only changes (moves) are separated from electrical changes.
* ``topology_changes(diagram, baseline)`` - the *electrical* edits implied by a diagram relative to the baseline
  (what must go through approval before the asset registry / connectivity tables are updated): add/remove asset,
  connect/disconnect, property modifications, switch-state changes.  Identity is by ``data.asset_id`` (falling back
  to the node id), so a node can be moved or re-id'd in the editor without producing spurious edits.
"""
from __future__ import annotations

from typing import Any, Optional, Union

from .schema import SWITCHING_TYPES, SldDiagram, SldEdge, SldNode

_POS_TOL = 0.5
ELECTRICAL_PROPS = ("voltage_kv", "hv_kv", "lv_kv", "rating", "rating_unit", "status", "normally_open", "asset_id")


def _d(x: Union[SldDiagram, dict]) -> SldDiagram:
    return SldDiagram.model_validate(x) if isinstance(x, dict) else x


def _data_dict(n: Union[SldNode, SldEdge]) -> dict:
    return n.data.model_dump(mode="json", exclude_none=True)


def _changed(a: dict, b: dict, skip: tuple = ()) -> dict:
    out = {}
    for k in sorted(set(a) | set(b)):
        if k in skip:
            continue
        if a.get(k) != b.get(k):
            out[k] = {"before": a.get(k), "after": b.get(k)}
    return out


def diff_versions(a: Union[SldDiagram, dict], b: Union[SldDiagram, dict]) -> dict:
    """Diff of version ``a`` (older) -> ``b`` (newer)."""
    da, db = _d(a), _d(b)
    na, nb = da.node_map(), db.node_map()
    ea = {e.id: e for e in da.edges}
    eb = {e.id: e for e in db.edges}
    added_n = [{"id": i, "type": nb[i].type, "label": nb[i].data.label, "asset_id": nb[i].data.asset_id} for i in sorted(set(nb) - set(na))]
    removed_n = [{"id": i, "type": na[i].type, "label": na[i].data.label, "asset_id": na[i].data.asset_id} for i in sorted(set(na) - set(nb))]
    moved, changed, rotated = [], [], []
    for i in sorted(set(na) & set(nb)):
        x, y = na[i], nb[i]
        dx, dy = y.position.x - x.position.x, y.position.y - x.position.y
        if abs(dx) > _POS_TOL or abs(dy) > _POS_TOL:
            moved.append({"id": i, "from": {"x": x.position.x, "y": x.position.y}, "to": {"x": y.position.x, "y": y.position.y}})
        if abs((x.rotation or 0) - (y.rotation or 0)) > 1e-6:
            rotated.append({"id": i, "from": x.rotation, "to": y.rotation})
        ch = _changed(_data_dict(x), _data_dict(y), skip=("layer",))
        if x.type != y.type:
            ch["type"] = {"before": x.type, "after": y.type}
        if (x.width, x.height) != (y.width, y.height) and (x.width and y.width):
            ch["size"] = {"before": [x.width, x.height], "after": [y.width, y.height]}
        if ch:
            changed.append({"id": i, "changes": ch, "electrical": any(k in ch for k in ELECTRICAL_PROPS + ("state", "type"))})
    added_e = [{"id": i, "source": eb[i].source, "target": eb[i].target} for i in sorted(set(eb) - set(ea))]
    removed_e = [{"id": i, "source": ea[i].source, "target": ea[i].target} for i in sorted(set(ea) - set(eb))]
    changed_e = []
    for i in sorted(set(ea) & set(eb)):
        x, y = ea[i], eb[i]
        ch = _changed(_data_dict(x), _data_dict(y))
        for k in ("source", "target", "source_handle", "target_handle"):
            if getattr(x, k) != getattr(y, k):
                ch[k] = {"before": getattr(x, k), "after": getattr(y, k)}
        if ch:
            changed_e.append({"id": i, "changes": ch})
    summary = {"nodes_added": len(added_n), "nodes_removed": len(removed_n), "nodes_moved": len(moved), "nodes_rotated": len(rotated),
               "nodes_changed": len(changed), "edges_added": len(added_e), "edges_removed": len(removed_e), "edges_changed": len(changed_e)}
    summary["identical"] = not any(summary.values())
    summary["layout_only"] = not summary["identical"] and not any(summary[k] for k in ("nodes_added", "nodes_removed", "nodes_changed", "edges_added", "edges_removed", "edges_changed"))
    return {"summary": summary, "nodes": {"added": added_n, "removed": removed_n, "moved": moved, "rotated": rotated, "changed": changed},
            "edges": {"added": added_e, "removed": removed_e, "changed": changed_e}}


def _key(n: SldNode) -> str:
    return n.data.asset_id or n.id


def _edge_pairs(d: SldDiagram) -> dict[frozenset, SldEdge]:
    """Edges keyed by the unordered pair of asset keys; the asset keys in edge orientation are stored on the edge."""
    nm = d.node_map()
    out = {}
    for e in d.edges:
        if e.source in nm and e.target in nm:
            a, b = _key(nm[e.source]), _key(nm[e.target])
            e2 = e.model_copy(update={"source": a, "target": b})
            out[frozenset((a, b))] = e2
    return out


def topology_changes(diagram: Union[SldDiagram, dict], baseline: Union[SldDiagram, dict]) -> list[dict]:
    """Electrical edits needed to turn ``baseline`` into ``diagram`` (for the approval workflow).

    Each item: ``{op, risk, requires_approval, ...}`` with ``op`` in add_asset | remove_asset | modify_asset |
    connect | disconnect | switch_state.  Stub / virtual / junction helper nodes are ignored.
    """
    new, old = _d(diagram), _d(baseline)

    def real(d: SldDiagram) -> dict[str, SldNode]:
        return {_key(n): n for n in d.nodes if not n.data.stub and not getattr(n.data, "virtual", False) and not getattr(n.data, "junction", False)}

    nn, on = real(new), real(old)
    out: list[dict] = []
    for k in sorted(set(nn) - set(on)):
        n = nn[k]
        out.append({"op": "add_asset", "asset_id": n.data.asset_id, "node_id": n.id, "asset_type": n.type, "label": n.data.label, "properties": _data_dict(n),
                    "risk": "medium", "requires_approval": True})
    for k in sorted(set(on) - set(nn)):
        n = on[k]
        out.append({"op": "remove_asset", "asset_id": n.data.asset_id, "node_id": n.id, "asset_type": n.type, "label": n.data.label,
                    "risk": "high", "requires_approval": True})
    for k in sorted(set(nn) & set(on)):
        a, b = on[k], nn[k]
        ch = _changed(_data_dict(a), _data_dict(b), skip=("layer", "label"))
        if a.type != b.type:
            ch["type"] = {"before": a.type, "after": b.type}
        if not ch:
            continue
        if set(ch) == {"state"} and b.type in SWITCHING_TYPES:
            out.append({"op": "switch_state", "asset_id": b.data.asset_id, "node_id": b.id, "asset_type": b.type, "from": ch["state"]["before"], "to": ch["state"]["after"],
                        "risk": "high", "requires_approval": True,
                        "note": "operational state change - execute through the control path (human approval; simulator only in the demo), not as a registry edit"})
        else:
            out.append({"op": "modify_asset", "asset_id": b.data.asset_id, "node_id": b.id, "asset_type": b.type, "changes": ch,
                        "risk": "high" if any(x in ch for x in ("voltage_kv", "hv_kv", "lv_kv", "type")) else "low", "requires_approval": True})
    pn, po = _edge_pairs(new), _edge_pairs(old)
    keys_new = {_key(n) for n in new.nodes}
    keys_old = {_key(n) for n in old.nodes}

    for p in sorted(pn.keys() - po.keys(), key=lambda s: sorted(s)):
        e = pn[p]
        a, b = e.source, e.target  # edge orientation (normally upstream -> downstream)
        out.append({"op": "connect", "from_asset_id": a, "to_asset_id": b, "edge_id": e.id, "connection_type": e.data.connection_type,
                    "normally_open": e.data.normally_open, "risk": "high" if not e.data.normally_open else "medium", "requires_approval": True})
    for p in sorted(po.keys() - pn.keys(), key=lambda s: sorted(s)):
        e = po[p]
        a, b = e.source, e.target
        out.append({"op": "disconnect", "from_asset_id": a, "to_asset_id": b, "edge_id": e.id, "connection_type": e.data.connection_type,
                    "risk": "high", "requires_approval": True})
    for p in sorted(pn.keys() & po.keys(), key=lambda s: sorted(s)):
        ch = _changed({"connection_type": po[p].data.connection_type, "normally_open": po[p].data.normally_open, "conductor_type": po[p].data.conductor_type, "length_km": po[p].data.length_km},
                      {"connection_type": pn[p].data.connection_type, "normally_open": pn[p].data.normally_open, "conductor_type": pn[p].data.conductor_type, "length_km": pn[p].data.length_km})
        if ch:
            a, b = pn[p].source, pn[p].target
            out.append({"op": "modify_connection", "from_asset_id": a, "to_asset_id": b, "changes": ch, "risk": "medium", "requires_approval": True})
    # an edge to/from an added/removed asset is implied by add/remove; keep (needed to create the connectivity rows) but mark
    for item in out:
        if item["op"] in ("connect", "disconnect"):
            ids = (item["from_asset_id"], item["to_asset_id"])
            item["implied_by_asset_change"] = any(i in (set(nn) ^ set(on)) for i in ids)
    return out
