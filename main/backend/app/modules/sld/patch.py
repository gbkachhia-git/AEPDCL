"""Pure helpers on raw diagram JSON: patches (undo/redo log), circuit operations (move / rotate / insert node)."""
from __future__ import annotations

import copy
import math
from collections import defaultdict, deque
from typing import Any, Iterable

from app.engines.sld import PORTS, SldDiagram, check_connection

EMPTY_PATCH: dict[str, Any] = {"nodes": {"upsert": [], "remove": []}, "edges": {"upsert": [], "remove": []}}


def blank_doc(name: str = "Untitled SLD", diagram_id: str = "sld-new") -> dict[str, Any]:
    return SldDiagram(id=diagram_id, name=name).to_json()


def normalise_patch(p: dict[str, Any] | None) -> dict[str, Any]:
    p = p or {}
    out = {"nodes": {"upsert": [], "remove": []}, "edges": {"upsert": [], "remove": []}}
    for k in ("nodes", "edges"):
        part = p.get(k) or {}
        out[k]["upsert"] = [x for x in (part.get("upsert") or []) if isinstance(x, dict) and x.get("id")]
        out[k]["remove"] = [str(x) for x in (part.get("remove") or [])]
    return out


def is_empty(p: dict[str, Any]) -> bool:
    n = normalise_patch(p)
    return not (n["nodes"]["upsert"] or n["nodes"]["remove"] or n["edges"]["upsert"] or n["edges"]["remove"])


def apply_patch(doc: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Return a NEW doc with the patch applied (removals first, then upserts; an edge whose endpoint vanished is dropped)."""
    p = normalise_patch(patch)
    out = copy.deepcopy(doc)
    nodes = {n["id"]: n for n in out.get("nodes", [])}
    edges = {e["id"]: e for e in out.get("edges", [])}
    for nid in p["nodes"]["remove"]:
        nodes.pop(nid, None)
    for eid in p["edges"]["remove"]:
        edges.pop(eid, None)
    for n in p["nodes"]["upsert"]:
        nodes[n["id"]] = copy.deepcopy(n)
    for e in p["edges"]["upsert"]:
        edges[e["id"]] = copy.deepcopy(e)
    edges = {k: e for k, e in edges.items() if e.get("source") in nodes and e.get("target") in nodes}
    out["nodes"] = list(nodes.values())
    out["edges"] = list(edges.values())
    return out


def make_patch(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Patch turning `before` into `after` (element granularity)."""
    bn = {n["id"]: n for n in before.get("nodes", [])}
    an = {n["id"]: n for n in after.get("nodes", [])}
    be = {e["id"]: e for e in before.get("edges", [])}
    ae = {e["id"]: e for e in after.get("edges", [])}
    return {
        "nodes": {"upsert": [n for i, n in an.items() if bn.get(i) != n], "remove": [i for i in bn if i not in an]},
        "edges": {"upsert": [e for i, e in ae.items() if be.get(i) != e], "remove": [i for i in be if i not in ae]},
    }


# ---------------------------------------------------------------------------------------------- graph helpers
def _adj(doc: dict[str, Any]) -> dict[str, list[tuple[str, dict]]]:
    nodes = {n["id"] for n in doc.get("nodes", [])}
    adj: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for e in doc.get("edges", []):
        if e["source"] in nodes and e["target"] in nodes:
            adj[e["source"]].append((e["target"], e))
            adj[e["target"]].append((e["source"], e))
    return adj


def downstream_ids(doc: dict[str, Any], start: str) -> set[str]:
    """Nodes reachable from `start` moving AWAY from the supply: follow each edge to the neighbour that sits lower on the
    canvas (greater y) and never through a normally-open tie. `start` itself is included."""
    pos = {n["id"]: (n.get("position") or {}).get("y", 0.0) for n in doc.get("nodes", [])}
    adj = _adj(doc)
    seen = {start}
    q = deque([start])
    while q:
        cur = q.popleft()
        for nb, e in adj.get(cur, []):
            if nb in seen:
                continue
            d = e.get("data") or {}
            if d.get("normally_open") and d.get("connection_type") == "tie":
                continue
            if pos.get(nb, 0.0) >= pos.get(cur, 0.0) - 1e-6 and pos.get(nb, 0.0) > pos.get(start, 0.0) - 1e-6:
                seen.add(nb)
                q.append(nb)
    return seen


def move_circuit(doc: dict[str, Any], node_id: str, dx: float, dy: float) -> dict[str, Any]:
    """Patch shifting `node_id` and everything downstream of it by (dx, dy)."""
    ids = downstream_ids(doc, node_id)
    ups = []
    for n in doc.get("nodes", []):
        if n["id"] in ids:
            m = copy.deepcopy(n)
            m["position"] = {"x": round(n["position"]["x"] + dx, 2), "y": round(n["position"]["y"] + dy, 2)}
            ups.append(m)
    return {"nodes": {"upsert": ups, "remove": []}, "edges": {"upsert": [], "remove": []}}


def rotate_circuit(doc: dict[str, Any], node_id: str, degrees: float, rotate_nodes: bool = False) -> dict[str, Any]:
    """Patch rotating the circuit hanging off `node_id` by `degrees` around that node's centre (any angle)."""
    nm = {n["id"]: n for n in doc.get("nodes", [])}
    src = nm[node_id]

    def centre(n):
        w, h = n.get("width") or 40, n.get("height") or 40
        return n["position"]["x"] + w / 2, n["position"]["y"] + h / 2

    cx, cy = centre(src)
    th = math.radians(degrees)
    c, s = math.cos(th), math.sin(th)
    ups = []
    for i in downstream_ids(doc, node_id):
        if i == node_id and not rotate_nodes:
            continue
        n = nm[i]
        m = copy.deepcopy(n)
        if i != node_id:
            nx_, ny_ = centre(n)
            rx, ry = nx_ - cx, ny_ - cy
            px, py = cx + rx * c - ry * s, cy + rx * s + ry * c
            w, h = n.get("width") or 40, n.get("height") or 40
            m["position"] = {"x": round(px - w / 2, 2), "y": round(py - h / 2, 2)}
        if rotate_nodes:
            m["rotation"] = round(((n.get("rotation") or 0.0) + degrees) % 360, 2)
        ups.append(m)
    return {"nodes": {"upsert": ups, "remove": []}, "edges": {"upsert": [], "remove": []}}


def rotate_node(doc: dict[str, Any], node_id: str, degrees: float) -> dict[str, Any]:
    nm = {n["id"]: n for n in doc.get("nodes", [])}
    m = copy.deepcopy(nm[node_id])
    m["rotation"] = round(((m.get("rotation") or 0.0) + degrees) % 360, 2)
    return {"nodes": {"upsert": [m], "remove": []}, "edges": {"upsert": [], "remove": []}}


def _pick_handle(ntype: str, side: str) -> str:
    """Handle used when a node is wired 'upstream' (top) or 'downstream' (bottom)."""
    ports = PORTS.get(ntype, {})
    want = "top" if side == "up" else "bottom"
    for h, spec in ports.items():
        if spec["side"] == want:
            return h
    return next(iter(ports), "conn")


def insert_node(doc: dict[str, Any], edge_id: str, node: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict]]:
    """Insert `node` between the two ends of `edge_id`: edge A->B becomes A->node and node->B. Returns (patch, reasons);
    `patch` is None when either new link breaks a grid rule (reasons explain)."""
    edges = {e["id"]: e for e in doc.get("edges", [])}
    nodes = {n["id"]: n for n in doc.get("nodes", [])}
    e = edges.get(edge_id)
    if e is None:
        return None, [{"severity": "error", "rule": "EDGE_NOT_FOUND", "message": f"edge '{edge_id}' not found"}]
    if node["id"] in nodes:
        return None, [{"severity": "error", "rule": "DUP_NODE_ID", "message": f"node id '{node['id']}' already exists"}]
    a, b = nodes[e["source"]], nodes[e["target"]]
    ntype = node.get("type")
    if ntype not in PORTS:
        return None, [{"severity": "error", "rule": "UNKNOWN_TYPE", "message": f"unknown node type '{ntype}'"}]
    if (e.get("data") or {}).get("normally_open"):
        return None, [{"severity": "error", "rule": "TIE_INSERT", "message": "cannot insert a device on a normally-open tie link"}]
    # the new device sits between: top handle towards A (upstream), bottom handle towards B (downstream)
    n_up, n_down = _pick_handle(ntype, "up"), _pick_handle(ntype, "down")
    work = copy.deepcopy(doc)
    work["edges"] = [x for x in work["edges"] if x["id"] != edge_id]
    work["nodes"] = work["nodes"] + [node]
    e1 = {"id": f"e-{a['id']}-{node['id']}", "source": a["id"], "sourceHandle": e.get("sourceHandle"), "target": node["id"], "targetHandle": n_up,
          "type": e.get("type", "smoothstep"), "data": {**(e.get("data") or {}), "asset_id": None}}
    e2 = {"id": f"e-{node['id']}-{b['id']}", "source": node["id"], "sourceHandle": n_down, "target": b["id"], "targetHandle": e.get("targetHandle"),
          "type": e.get("type", "smoothstep"), "data": {**(e.get("data") or {}), "asset_id": None}}
    reasons: list[dict] = []
    probe = copy.deepcopy(work)
    pm = {x["id"]: x for x in probe["nodes"]}
    for ed in (e1, e2):
        chk = check_connection(pm[ed["source"]], pm[ed["target"]], ed["sourceHandle"], ed["targetHandle"], probe)
        reasons += [r for r in chk.reasons if r["severity"] == "error"]
        probe["edges"].append(ed)
    if reasons:
        return None, reasons
    return {"nodes": {"upsert": [node], "remove": []}, "edges": {"upsert": [e1, e2], "remove": [edge_id]}}, []


def patch_stats(patch: dict[str, Any]) -> dict[str, int]:
    p = normalise_patch(patch)
    return {"nodes_upserted": len(p["nodes"]["upsert"]), "nodes_removed": len(p["nodes"]["remove"]),
            "edges_upserted": len(p["edges"]["upsert"]), "edges_removed": len(p["edges"]["remove"])}


def asset_ids(doc: dict[str, Any]) -> list[str]:
    return sorted({(n.get("data") or {}).get("asset_id") for n in doc.get("nodes", []) if (n.get("data") or {}).get("asset_id")})


def iter_nodes(doc: dict[str, Any]) -> Iterable[dict]:
    return doc.get("nodes", [])
