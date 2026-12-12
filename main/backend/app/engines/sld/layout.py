"""Automatic SLD generation from network topology.

``autolayout(topology_nodes, topology_edges, scope, options)`` converts asset records (as stored by the asset module:
``asset_id, asset_type, name, voltage_kv, rated_kva, rated_a, state, status, parent_asset_id, substation_id, feeder_id,
attrs``) and connectivity records (``from, to, connection_type, normally_open, state``) into an :class:`SldDiagram`.

Layout: layered "organisation-chart" drawing - every element sits one row below its upstream element; a subtree reserves
the width of its children so nothing overlaps; busbars are drawn as horizontal bars sized to span their children;
normally-open ties are drawn as dashed cross links; coordinates are snapped to a grid so connectors render orthogonally
(React Flow ``smoothstep`` edges).  Where a single-terminal device (breaker / isolator / switch / transformer LV) would
fan out to several elements a small *junction busbar* is inserted so the generated diagram obeys the same rules the
editor enforces; the result is validated and the report is attached to ``meta['validation']``.
"""
from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from .rules import validate, voltage_compatible
from .schema import DEFAULT_SIZE, DOWN_PORT, PORTS, SWITCHING_TYPES, UP_PORT, SldDiagram, SldEdge, SldEdgeData, SldNode, SldNodeData, XY

ASSET_TO_SLD = {
    "grid_source": "grid_source", "power_transformer": "power_transformer", "busbar": "busbar", "circuit_breaker": "circuit_breaker",
    "isolator": "isolator", "feeder": "feeder", "lt_feeder": "feeder", "distribution_transformer": "distribution_transformer",
    "switch": "switch", "capacitor_bank": "capacitor_bank", "solar_pv": "solar_pv", "wind": "generator", "bess": "battery",
    "other_der": "generator", "smart_meter": "meter",
}
DER_TYPES = ("solar_pv", "generator", "battery")


@dataclass
class LayoutOptions:
    include_dts: bool = True
    include_loads: bool = True        # one aggregated load node per DT
    include_meters: bool = False
    include_der: bool = True
    max_dts_per_feeder: Optional[int] = None
    grid: int = 20
    h_gap: float = 40.0
    v_gap: float = 60.0
    bus_pad: float = 30.0
    run_validation: bool = True
    diagram_id: Optional[str] = None
    name: Optional[str] = None


def _nat(s: str) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def _rec(r: dict) -> dict:
    attrs = dict(r.get("attrs") or {})
    atype = r.get("asset_type") or r.get("type")
    aid = r.get("asset_id") or r.get("id")
    state = r.get("state") or r.get("current_state") or attrs.get("state") or attrs.get("current_state")
    return {
        "id": aid, "atype": atype, "name": r.get("name") or aid,
        "voltage_kv": r.get("voltage_kv") if r.get("voltage_kv") is not None else attrs.get("voltage_kv"),
        "hv_kv": attrs.get("hv_kv", r.get("hv_kv")), "lv_kv": attrs.get("lv_kv", r.get("lv_kv")),
        "rated_kva": r.get("rated_kva"), "rated_a": r.get("rated_a"), "rated_kw": r.get("rated_kw"),
        "state": state, "status": r.get("status"), "parent": r.get("parent_asset_id"),
        "substation": r.get("substation_id"), "feeder": r.get("feeder_id"), "attrs": attrs,
        "normally_open": bool(attrs.get("normally_open") or attrs.get("is_tie") or r.get("normally_open")),
        "dt": r.get("dt_id") or attrs.get("dt_id"), "connected_load_kw": r.get("connected_load_kw") or attrs.get("connected_load_kw"),
    }


def _edge_rec(e: dict) -> dict:
    return {"from": e.get("from") or e.get("from_asset_id"), "to": e.get("to") or e.get("to_asset_id"),
            "ctype": e.get("connection_type") or "feeds", "no": bool(e.get("normally_open")), "state": e.get("state"), "asset_id": e.get("asset_id"),
            "conductor_type": e.get("conductor_type"), "length_km": e.get("length_km")}


def autolayout(
    topology_nodes: Iterable[dict],
    topology_edges: Optional[Iterable[dict]] = None,
    scope: Optional[dict] = None,
    options: Optional[LayoutOptions] = None,
) -> SldDiagram:
    """Generate a laid-out, validated SLD.  ``scope``: ``{"type":"substation"|"feeder"|"network"|"nodes", "id"|"ids": ...}``."""
    opt = options or LayoutOptions()
    scope = scope or {"type": "network"}
    recs = {r["id"]: r for r in (_rec(x) for x in topology_nodes) if r["id"]}
    explicit = [_edge_rec(e) for e in topology_edges] if topology_edges is not None else None

    # ---- raw oriented edge list (upstream -> downstream)
    raw: list[dict] = []
    if explicit is not None:
        raw.extend(explicit)
    have = {frozenset((e["from"], e["to"])) for e in raw}
    for a, r in recs.items():
        p = r["parent"]
        if p and p in recs and frozenset((p, a)) not in have and (explicit is None or r["atype"] in ("consumer",) or True):
            raw.append({"from": p, "to": a, "ctype": "feeds", "no": False, "state": None, "asset_id": None, "conductor_type": None, "length_km": None})
            have.add(frozenset((p, a)))
    raw = [e for e in raw if e["from"] in recs and e["to"] in recs]
    for e in raw:  # tie detection
        if recs[e["from"]]["normally_open"] or recs[e["to"]]["normally_open"] or e["ctype"] == "tie":
            if e["ctype"] == "tie" or recs[e["from"]]["atype"] == "switch" and recs[e["from"]]["normally_open"] or recs[e["to"]]["atype"] == "switch" and recs[e["to"]]["normally_open"]:
                e["no"] = True
                e["ctype"] = "tie"

    # ---- scope selection
    st = scope.get("type", "network")
    if st == "substation":
        sid = scope["id"]
        inc = {a for a, r in recs.items() if r["substation"] == sid or a == sid}
    elif st == "feeder":
        fid = scope["id"]
        inc = {a for a, r in recs.items() if r["feeder"] == fid or a == fid}
        up = defaultdict(list)
        for e in raw:
            if not e["no"]:
                up[e["to"]].append(e["from"])
        stack = list(inc)
        while stack:  # ancestors (source, transformer, bus, breaker ...)
            cur = stack.pop()
            for p in up.get(cur, []):
                if p not in inc:
                    inc.add(p)
                    stack.append(p)
    elif st == "nodes":
        inc = set(scope["ids"]) & set(recs)
    else:
        inc = set(recs)
    # Tie switches adjacent to the scope are drawn normally; the far-end elements beyond them (other feeders) become stubs.
    stub_ids: set[str] = set()
    tie_devices: set[str] = set()
    tie_edges = [e for e in raw if e["no"]]
    for e in tie_edges:
        for x, y in ((e["from"], e["to"]), (e["to"], e["from"])):
            if x in inc and y not in inc:
                (tie_devices if recs[y]["atype"] == "switch" else stub_ids).add(y)
    inc |= tie_devices
    for e in tie_edges:
        for x, y in ((e["from"], e["to"]), (e["to"], e["from"])):
            if x in tie_devices and y not in inc:
                stub_ids.add(y)
    inc |= stub_ids

    # ---- element filtering / mapping
    nodes: dict[str, dict] = {}
    for a in inc:
        r = recs[a]
        t = ASSET_TO_SLD.get(r["atype"])
        if t is None:
            continue
        if t == "distribution_transformer" and not opt.include_dts:
            continue
        if t in DER_TYPES and not opt.include_der:
            continue
        if t == "meter" and not opt.include_meters:
            continue
        nodes[a] = {"id": a, "type": t, "rec": r, "stub": a in stub_ids}
    # truncate DTs per feeder (readability)
    truncated: dict[str, int] = {}
    if opt.max_dts_per_feeder:
        per: dict[str, list[str]] = defaultdict(list)
        for a, n in nodes.items():
            if n["type"] == "distribution_transformer":
                per[n["rec"]["feeder"] or ""].append(a)
        for f, lst in per.items():
            lst.sort(key=_nat)
            for a in lst[opt.max_dts_per_feeder:]:
                nodes.pop(a, None)
                truncated[f] = truncated.get(f, 0) + 1
    # DER children whose parent was dropped, and aggregated loads
    consumers_by_dt: dict[str, list[dict]] = defaultdict(list)
    for r in recs.values():
        if r["atype"] == "consumer":
            dt = r["dt"] or r["parent"]
            if dt:
                consumers_by_dt[dt].append(r)
    if opt.include_loads:
        for a, n in list(nodes.items()):
            if n["type"] == "distribution_transformer":
                cons = consumers_by_dt.get(a, [])
                kw = sum(float(c["connected_load_kw"] or 0) for c in cons)
                lid = f"LOAD:{a}"
                nodes[lid] = {"id": lid, "type": "load", "rec": {"id": lid, "atype": "load", "name": (f"{len(cons)} consumers" + (f" · {kw:,.0f} kW" if kw else "")) if cons else "Consumers",
                                                                 "voltage_kv": None, "hv_kv": None, "lv_kv": None, "rated_kva": None, "rated_a": None, "rated_kw": kw or None,
                                                                 "state": None, "status": None, "parent": a, "substation": n["rec"]["substation"], "feeder": n["rec"]["feeder"],
                                                                 "attrs": {"consumers": len(cons)}, "normally_open": False, "dt": a, "connected_load_kw": kw}, "stub": False, "virtual": True}
                raw.append({"from": a, "to": lid, "ctype": "lt", "no": False, "state": None, "asset_id": None, "conductor_type": None, "length_km": None})

    # ---- edges among included nodes (dedupe)
    edges: list[dict] = []
    seen: set = set()
    for e in raw:
        if e["from"] in nodes and e["to"] in nodes:
            k = (e["from"], e["to"])
            if k in seen or (e["to"], e["from"]) in seen:
                continue
            seen.add(k)
            edges.append(dict(e))
    # nodes whose parent was dropped (e.g. DER under an excluded DT) are removed
    connected = {x for e in edges for x in (e["from"], e["to"])}
    for a in list(nodes):
        if a not in connected and nodes[a]["type"] in DER_TYPES + ("meter", "load"):
            nodes.pop(a)

    # ---- junction insertion where a single-terminal device would fan out
    out_edges: dict[str, list[dict]] = defaultdict(list)
    for e in edges:
        if not e["no"]:
            out_edges[e["from"]].append(e)
    for u, es in list(out_edges.items()):
        t = nodes[u]["type"]
        if t in SWITCHING_TYPES or t in ("power_transformer", "distribution_transformer"):
            non_meter = [e for e in es if nodes[e["to"]]["type"] != "meter"]
            if len(non_meter) > 1:
                jid = f"JCT:{u}"
                nodes[jid] = {"id": jid, "type": "busbar", "junction": True, "stub": False,
                              "rec": {"id": jid, "atype": "busbar", "name": "LV bus" if t == "distribution_transformer" else "junction", "voltage_kv": None, "hv_kv": None, "lv_kv": None,
                                      "rated_kva": None, "rated_a": None, "rated_kw": None, "state": None, "status": None, "parent": u, "substation": nodes[u]["rec"]["substation"],
                                      "feeder": nodes[u]["rec"]["feeder"], "attrs": {}, "normally_open": False, "dt": None, "connected_load_kw": None}}
                for e in non_meter:
                    e["from"] = jid
                edges.append({"from": u, "to": jid, "ctype": "feeds", "no": False, "state": None, "asset_id": None, "conductor_type": None, "length_km": None})

    # ---- tree structure
    layer_edges = [e for e in edges if not e["no"]]
    children: dict[str, list[str]] = defaultdict(list)
    parents: dict[str, list[str]] = defaultdict(list)
    for e in layer_edges:
        children[e["from"]].append(e["to"])
        parents[e["to"]].append(e["from"])
    for k in children:
        children[k].sort(key=_nat)

    def root_key(a: str):
        t = nodes[a]["type"]
        return (0 if t == "grid_source" else 1, _nat(nodes[a]["rec"]["substation"] or ""), _nat(a))

    roots = sorted([a for a in nodes if not parents.get(a) and (children.get(a) or not any(e["no"] and a in (e["from"], e["to"]) for e in edges))], key=root_key)
    tree_children: dict[str, list[str]] = defaultdict(list)
    depth: dict[str, int] = {}
    placed: set[str] = set()
    dq: deque = deque()
    for r in roots:
        depth[r] = 0
        placed.add(r)
        dq.append(r)
    while dq:
        cur = dq.popleft()
        for c in children.get(cur, []):
            if c not in placed:
                placed.add(c)
                depth[c] = depth[cur] + 1
                tree_children[cur].append(c)
                dq.append(c)
    # floaters (tie-only nodes, cycles): hang under a placed neighbour, else become roots
    guard = 0
    while len(placed) < len(nodes) and guard < len(nodes) + 5:
        guard += 1
        progressed = False
        for a in sorted(nodes, key=_nat):
            if a in placed:
                continue
            nbrs = sorted([e["from"] if e["to"] == a else e["to"] for e in edges if a in (e["from"], e["to"])], key=_nat)
            host = next((n for n in nbrs if n in placed), None)
            if host is not None:
                placed.add(a)
                depth[a] = depth[host] + 1
                tree_children[host].append(a)
                dq.append(a)
                while dq:  # also bring its own subtree
                    cur = dq.popleft()
                    for c in children.get(cur, []):
                        if c not in placed:
                            placed.add(c)
                            depth[c] = depth[cur] + 1
                            tree_children[cur].append(c)
                            dq.append(c)
                progressed = True
        if not progressed:
            a = next(x for x in sorted(nodes, key=_nat) if x not in placed)
            placed.add(a)
            depth[a] = 0
            roots.append(a)
            dq.append(a)
            while dq:
                cur = dq.popleft()
                for c in children.get(cur, []):
                    if c not in placed:
                        placed.add(c)
                        depth[c] = depth[cur] + 1
                        tree_children[cur].append(c)
                        dq.append(c)
    for k in tree_children:
        tree_children[k].sort(key=_nat)

    # ---- geometry
    size = {a: list(DEFAULT_SIZE[n["type"]]) for a, n in nodes.items()}
    for a, n in nodes.items():
        if n.get("junction"):
            size[a] = [100, 12]
    sub_w: dict[str, float] = {}
    cx_rel: dict[str, float] = {}
    kid_off: dict[str, list] = {}

    def measure(a: str) -> None:
        ks = tree_children.get(a, [])
        for k in ks:
            measure(k)
        w0 = size[a][0]
        if not ks:
            sub_w[a], cx_rel[a], kid_off[a] = w0, w0 / 2, []
            return
        offs, x = [], 0.0
        for k in ks:
            offs.append(x)
            x += sub_w[k] + opt.h_gap
        total = x - opt.h_gap
        first, last = offs[0] + cx_rel[ks[0]], offs[-1] + cx_rel[ks[-1]]
        w = w0
        if nodes[a]["type"] == "busbar":
            w = max(w0, (last - first) + 2 * opt.bus_pad)
            size[a][0] = w
        sw = max(total, w)
        shift = (sw - total) / 2
        offs = [o + shift for o in offs]
        first, last = first + shift, last + shift
        cx = (first + last) / 2
        left = cx - w / 2
        if left < 0:
            offs = [o - left for o in offs]
            cx -= left
            sw -= left
        kid_off[a], cx_rel[a], sub_w[a] = offs, cx, max(sw, cx + w / 2)

    cxs: dict[str, float] = {}

    def place(a: str, left: float) -> None:
        cxs[a] = left + cx_rel[a]
        for k, off in zip(tree_children.get(a, []), kid_off[a]):
            place(k, left + off)

    x0 = 0.0
    root_left: dict[str, float] = {}
    sub_gap = 4 * opt.h_gap
    for r in roots:
        measure(r)
        place(r, x0)
        root_left[r] = x0
        x0 += sub_w[r] + sub_gap
    max_depth = max(depth.values(), default=0)
    row_h = [0.0] * (max_depth + 1)
    for a in nodes:
        row_h[depth[a]] = max(row_h[depth[a]], size[a][1])
    row_y = [0.0] * (max_depth + 1)
    for i in range(1, max_depth + 1):
        row_y[i] = row_y[i - 1] + row_h[i - 1] + opt.v_gap
    snap = lambda v: round(v / opt.grid) * opt.grid

    # ---- voltages (propagate downstream where unknown)
    volt_down: dict[str, Optional[float]] = {}
    volt_up: dict[str, Optional[float]] = {}

    def own_v(a: str) -> tuple[Optional[float], Optional[float], Optional[float]]:
        r, t = nodes[a]["rec"], nodes[a]["type"]
        if t == "power_transformer":
            return None, r["hv_kv"], r["lv_kv"]
        if t == "distribution_transformer":
            return None, r["hv_kv"] if r["hv_kv"] is not None else r["voltage_kv"], r["lv_kv"]
        return r["voltage_kv"], None, None

    order = sorted(nodes, key=lambda a: depth[a])
    for a in order:
        v, hv, lv = own_v(a)
        t = nodes[a]["type"]
        ps = [p for p in parents.get(a, []) if p in volt_down]
        inherited = volt_down[ps[0]] if ps and volt_down.get(ps[0]) is not None else None
        if t == "power_transformer":
            hv = hv if hv is not None else inherited
            lv = lv if lv is not None else (11.0 if (hv or 0) >= 22 else 0.433)
            volt_up[a], volt_down[a] = hv, lv
            nodes[a]["hv"], nodes[a]["lv"] = hv, lv
        elif t == "distribution_transformer":
            hv = hv if hv is not None else (inherited if inherited is not None else 11.0)
            lv = lv if lv is not None else 0.433
            volt_up[a], volt_down[a] = hv, lv
            nodes[a]["hv"], nodes[a]["lv"] = hv, lv
        else:
            vv = v if v is not None else inherited
            if vv is None and t == "grid_source":
                vv = 33.0
            volt_up[a] = volt_down[a] = vv
            nodes[a]["v"] = vv
    # grid_source / roots with unknown voltage borrow from first child
    for a in reversed(order):
        if nodes[a]["type"] not in ("power_transformer", "distribution_transformer") and nodes[a].get("v") is None:
            for c in tree_children.get(a, []):
                if volt_up.get(c) is not None:
                    nodes[a]["v"] = volt_up[c]
                    volt_up[a] = volt_down[a] = volt_up[c]
                    break

    # ---- build the diagram
    sld_nodes: list[SldNode] = []
    for a in sorted(nodes, key=_nat):
        n = nodes[a]
        r, t = n["rec"], n["type"]
        w, h = size[a]
        rating, unit = None, None
        if t in ("power_transformer", "distribution_transformer") and r["rated_kva"]:
            rating, unit = float(r["rated_kva"]), "kVA"
        elif t in ("circuit_breaker", "isolator", "switch", "feeder") and r["rated_a"]:
            rating, unit = float(r["rated_a"]), "A"
        elif r["rated_kw"]:
            rating, unit = float(r["rated_kw"]), "kW"
        elif r["rated_kva"]:
            rating, unit = float(r["rated_kva"]), "kVA"
        state = None
        if t in SWITCHING_TYPES:
            state = "open" if (str(r["state"]).lower() == "open" or (r["normally_open"] and not r["state"])) else "closed"
        data = SldNodeData(label=r["name"], asset_id=None if n.get("virtual") or n.get("junction") else a, voltage_kv=n.get("v"), hv_kv=n.get("hv"), lv_kv=n.get("lv"),
                           rating=rating, rating_unit=unit, state=state, status=r["status"], normally_open=bool(r["normally_open"] and t in SWITCHING_TYPES), stub=bool(n["stub"]))
        extra = {"layer": depth[a]}
        if n.get("junction"):
            extra["junction"] = True
        if n.get("virtual"):
            extra["virtual"] = True
        for k, v in extra.items():
            setattr(data, k, v)
        sld_nodes.append(SldNode(id=a, type=t, position=XY(x=snap(cxs[a] - w / 2), y=snap(row_y[depth[a]] + (row_h[depth[a]] - h) / 2)), width=w, height=h, data=data))
    nmap = {n.id: n for n in sld_nodes}

    def pick_handles(e: dict) -> tuple[str, str]:
        s, t = nmap[e["from"]], nmap[e["to"]]
        sh, th = DOWN_PORT.get(s.type) or next(iter(PORTS[s.type])), UP_PORT.get(t.type) or next(iter(PORTS[t.type]))
        if e["no"] and t.type == "feeder":
            th = "out"  # tie joins the far end of the other feeder
        if s.type in ("power_transformer", "distribution_transformer") and t.type != "meter":
            sv = nodes[t.id].get("v") if t.type not in ("power_transformer", "distribution_transformer") else nodes[t.id].get("hv")
            if sv is not None and s.data.hv_kv is not None and voltage_compatible(sv, s.data.hv_kv) and not voltage_compatible(sv, s.data.lv_kv):
                sh = "hv"
        if t.type in ("power_transformer", "distribution_transformer"):
            sv = nodes[s.id].get("v") if s.type not in ("power_transformer", "distribution_transformer") else nodes[s.id].get("lv")
            if sv is not None and t.data.lv_kv is not None and voltage_compatible(sv, t.data.lv_kv) and not voltage_compatible(sv, t.data.hv_kv):
                th = "lv"
        return sh, th

    sld_edges: list[SldEdge] = []
    used_ids: set[str] = set()
    for e in sorted(edges, key=lambda x: (_nat(x["from"]), _nat(x["to"]))):
        sh, th = pick_handles(e)
        eid = f"e:{e['from']}->{e['to']}"
        if eid in used_ids:
            continue
        used_ids.add(eid)
        v = nodes[e["from"]].get("v") if nodes[e["from"]]["type"] not in ("power_transformer", "distribution_transformer") else nodes[e["from"]].get("lv")
        sld_edges.append(SldEdge(id=eid, source=e["from"], target=e["to"], sourceHandle=sh, targetHandle=th, type="smoothstep",
                                 data=SldEdgeData(connection_type=e["ctype"], voltage_kv=v, asset_id=e["asset_id"], normally_open=bool(e["no"]),
                                                  conductor_type=e["conductor_type"], length_km=e["length_km"])))

    # frames per substation
    frames = []
    groups: dict[str, list[SldNode]] = defaultdict(list)
    for a, n in nodes.items():
        sid = n["rec"]["substation"]
        if sid:
            groups[sid].append(nmap[a])
    for sid, ns in sorted(groups.items(), key=lambda kv: _nat(kv[0])):
        xs0 = min(n.position.x for n in ns) - 30
        ys0 = min(n.position.y for n in ns) - 30
        xs1 = max(n.position.x + (n.width or 0) for n in ns) + 30
        ys1 = max(n.position.y + (n.height or 0) for n in ns) + 30
        frames.append({"id": sid, "label": recs.get(sid, {}).get("name") or sid, "x": xs0, "y": ys0, "width": xs1 - xs0, "height": ys1 - ys0})

    sid_part = scope.get("id") or st
    diagram = SldDiagram(
        id=opt.diagram_id or f"sld-{st}-{sid_part}", name=opt.name or f"SLD - {st} {scope.get('id', '')}".strip(),
        nodes=sld_nodes, edges=sld_edges,
        meta={"source": "autolayout", "scope": scope, "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
              "frames": frames, "truncated_dts": truncated, "grid": opt.grid,
              "counts": {"nodes": len(sld_nodes), "edges": len(sld_edges), "stubs": len(stub_ids)}},
    )
    if opt.run_validation:
        rep = validate(diagram).to_dict()
        if not opt.include_loads and opt.include_dts:
            # loads were hidden on purpose: DT LV windings are intentionally unterminated, do not report that as a defect
            dts = {n.id for n in diagram.nodes if n.type == "distribution_transformer"}
            kept = [i for i in rep["issues"] if not (i["rule"] == "TRAFO_LV_CONNECTION" and set(i["nodes"]) <= dts)]
            if len(kept) != len(rep["issues"]):
                rep["issues"] = kept
                rep["suppressed_rules"] = ["TRAFO_LV_CONNECTION (loads hidden by option include_loads=False)"]
                rep["stats"].update(errors=sum(i["severity"] == "error" for i in kept), warnings=sum(i["severity"] == "warning" for i in kept),
                                    infos=sum(i["severity"] == "info" for i in kept))
                rep["valid"] = rep["stats"]["errors"] == 0
        diagram.meta["validation"] = rep
    return diagram
