"""Electrical grid rules for single-line diagrams: connection matrix, per-edge checks, whole-diagram validation.

All rules are data-driven:
  * ``ALLOWED_CONNECTIONS``   plain ``dict[str, list[str]]`` (symmetric) - which node types may be connected.
  * ``PORTS`` (schema.py)     handles per node type with ``max`` connections and the voltage attribute they carry.
  * Thresholds / tolerances are arguments (``voltage_tolerance``) so MAIN-PLAT can expose them as settings.

``validate`` returns every issue as ``{severity, rule, message, nodes[], edges[]}``; the diagram is ``valid`` when it has
no ``error`` issues.  Rule ids: DUP_NODE_ID DUP_EDGE_ID DUP_ASSET_ID EDGE_DANGLING SELF_LOOP DUP_EDGE UNKNOWN_HANDLE
CONN_NOT_ALLOWED VOLTAGE_MISMATCH VOLTAGE_UNSPECIFIED PORT_OVERLOAD TRAFO_HV_CONNECTION TRAFO_LV_CONNECTION
TRAFO_VOLTAGE_ORDER TRAFO_VOLTAGE_MISSING ORPHAN_NODE NO_SOURCE INCOMPLETE_PATH FEEDER_LOOP PARALLEL_SOURCES
ISOLATOR_WITHOUT_BREAKER BREAKER_ISOLATOR_STATE FEEDER_NO_BREAKER DEENERGISED MISSING_ASSET_ID INVALID_SCHEMA.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from typing import Any, Iterable, Optional, Union

import networkx as nx
from pydantic import ValidationError

from .schema import PORTS, SOURCE_TYPES, SWITCHING_TYPES, TRANSFORMER_TYPES, SldDiagram, SldEdge, SldNode, node_voltage

# ---------------------------------------------------------------------------- allowed connection matrix
_PAIRS = [
    ("grid_source", "busbar"), ("grid_source", "circuit_breaker"), ("grid_source", "isolator"), ("grid_source", "switch"),
    ("grid_source", "power_transformer"), ("grid_source", "feeder"),
    ("busbar", "power_transformer"), ("busbar", "circuit_breaker"), ("busbar", "isolator"), ("busbar", "switch"), ("busbar", "feeder"),
    ("busbar", "capacitor_bank"), ("busbar", "generator"), ("busbar", "solar_pv"), ("busbar", "battery"),
    ("busbar", "distribution_transformer"), ("busbar", "load"), ("busbar", "meter"),
    ("power_transformer", "circuit_breaker"), ("power_transformer", "isolator"), ("power_transformer", "switch"), ("power_transformer", "meter"),
    ("power_transformer", "generator"), ("power_transformer", "solar_pv"), ("power_transformer", "battery"), ("power_transformer", "feeder"),
    ("distribution_transformer", "feeder"), ("distribution_transformer", "circuit_breaker"), ("distribution_transformer", "isolator"),
    ("distribution_transformer", "switch"), ("distribution_transformer", "load"), ("distribution_transformer", "meter"),
    ("distribution_transformer", "solar_pv"), ("distribution_transformer", "battery"), ("distribution_transformer", "capacitor_bank"),
    ("distribution_transformer", "generator"),
    ("circuit_breaker", "isolator"), ("circuit_breaker", "switch"), ("circuit_breaker", "feeder"), ("circuit_breaker", "capacitor_bank"),
    ("circuit_breaker", "generator"), ("circuit_breaker", "solar_pv"), ("circuit_breaker", "battery"), ("circuit_breaker", "load"),
    ("isolator", "switch"), ("isolator", "feeder"), ("isolator", "capacitor_bank"), ("isolator", "generator"), ("isolator", "solar_pv"),
    ("isolator", "battery"), ("isolator", "load"),
    ("switch", "feeder"), ("switch", "capacitor_bank"), ("switch", "generator"), ("switch", "solar_pv"), ("switch", "battery"), ("switch", "load"),
    ("feeder", "feeder"), ("feeder", "capacitor_bank"), ("feeder", "generator"), ("feeder", "solar_pv"), ("feeder", "battery"),
    ("feeder", "load"), ("feeder", "meter"),
    ("meter", "load"), ("meter", "generator"), ("meter", "solar_pv"), ("meter", "battery"),
]


def _build_matrix(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    m: dict[str, set[str]] = {t: set() for t in PORTS}
    for a, b in pairs:
        m[a].add(b)
        m[b].add(a)
    return {k: sorted(v) for k, v in m.items()}


#: Which node types may be connected to which (symmetric). Plain dict so other modules can import/override it.
ALLOWED_CONNECTIONS: dict[str, list[str]] = _build_matrix(_PAIRS)

DEFAULT_VOLTAGE_TOLERANCE = 0.12


def types_may_connect(a: str, b: str, matrix: Optional[dict[str, list[str]]] = None) -> bool:
    return b in (matrix or ALLOWED_CONNECTIONS).get(a, [])


def voltage_compatible(a: Optional[float], b: Optional[float], tol: float = DEFAULT_VOLTAGE_TOLERANCE) -> Optional[bool]:
    """True/False, or None when either voltage is unknown. LT nominal values (0.400/0.415/0.433 kV) are one class."""
    if a is None or b is None:
        return None
    if a < 1.0 and b < 1.0:
        return True
    return abs(a - b) / max(abs(a), abs(b), 1e-9) <= tol


# ---------------------------------------------------------------------------- issue model
@dataclass
class Issue:
    severity: str            # error | warning | info
    rule: str
    message: str
    nodes: list = field(default_factory=list)
    edges: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class ValidationReport:
    valid: bool
    issues: list
    stats: dict

    def to_dict(self) -> dict:
        return {"valid": self.valid, "stats": self.stats, "issues": [i.to_dict() for i in self.issues]}

    def by_rule(self, rule: str) -> list:
        return [i for i in self.issues if i.rule == rule]

    def errors(self) -> list:
        return [i for i in self.issues if i.severity == "error"]


@dataclass
class ConnectionCheck:
    ok: bool
    severity: str
    reasons: list
    suggested_source_handle: Optional[str] = None
    suggested_target_handle: Optional[str] = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _as_node(n: Union[SldNode, dict]) -> SldNode:
    return n if isinstance(n, SldNode) else SldNode.model_validate(n)


def _is_meter(n: SldNode) -> bool:
    return n.type == "meter"


def _label(n: SldNode) -> str:
    return n.data.asset_id or n.data.label or n.id


# ---------------------------------------------------------------------------- single connection check (drag-time)
def _check_pair(src: SldNode, sh: str, tgt: SldNode, th: str, tol: float, matrix: dict) -> list[dict]:
    reasons: list[dict] = []
    if sh not in PORTS.get(src.type, {}):
        reasons.append({"severity": "error", "rule": "UNKNOWN_HANDLE", "message": f"{src.type} has no handle '{sh}' (valid: {', '.join(PORTS.get(src.type, {}))})"})
    if th not in PORTS.get(tgt.type, {}):
        reasons.append({"severity": "error", "rule": "UNKNOWN_HANDLE", "message": f"{tgt.type} has no handle '{th}' (valid: {', '.join(PORTS.get(tgt.type, {}))})"})
    if not types_may_connect(src.type, tgt.type, matrix):
        reasons.append({"severity": "error", "rule": "CONN_NOT_ALLOWED", "message": f"{src.type} cannot be connected to {tgt.type}"})
    if not reasons:
        va, vb = node_voltage(src, sh), node_voltage(tgt, th)
        comp = voltage_compatible(va, vb, tol)
        if comp is False:
            reasons.append({"severity": "error", "rule": "VOLTAGE_MISMATCH",
                            "message": f"voltage mismatch: {_label(src)}.{sh} is {va:g} kV but {_label(tgt)}.{th} is {vb:g} kV (insert a transformer)"})
        elif comp is None:
            reasons.append({"severity": "info", "rule": "VOLTAGE_UNSPECIFIED", "message": f"voltage of {_label(src)}.{sh} or {_label(tgt)}.{th} is not specified - compatibility not checked"})
    return reasons


def _port_use(diagram: SldDiagram) -> dict[tuple[str, str], int]:
    """Connections per (node, handle); meters are measurement taps and do not use port capacity."""
    nm = diagram.node_map()
    use: dict[tuple[str, str], int] = {}
    for e in diagram.edges:
        s, t = nm.get(e.source), nm.get(e.target)
        if not s or not t:
            continue
        if _is_meter(t) or _is_meter(s):
            continue
        for node, h in ((s, e.source_handle), (t, e.target_handle)):
            if h:
                use[(node.id, h)] = use.get((node.id, h), 0) + 1
    return use


def _closed_graph(diagram: SldDiagram, extra_edges: Iterable[tuple[str, str]] = ()) -> nx.Graph:
    """Undirected graph of the diagram where open switching devices and normally-open edges are removed."""
    g = nx.Graph()
    nm = diagram.node_map()
    for n in diagram.nodes:
        if n.type in SWITCHING_TYPES and n.data.state == "open":
            g.add_node(n.id)  # present but isolated: nothing passes through
            continue
        g.add_node(n.id)
    for e in diagram.edges:
        if e.source not in nm or e.target not in nm:
            continue
        s, t = nm[e.source], nm[e.target]
        # a normally-open tie link is out of service unless a switching device on it says otherwise (its state decides)
        if e.data.normally_open and e.data.connection_type == "tie" and s.type not in SWITCHING_TYPES and t.type not in SWITCHING_TYPES:
            continue
        if (s.type in SWITCHING_TYPES and s.data.state == "open") or (t.type in SWITCHING_TYPES and t.data.state == "open"):
            continue
        g.add_edge(e.source, e.target)
    for a, b in extra_edges:
        g.add_edge(a, b)
    return g


def check_connection(
    from_node: Union[SldNode, dict],
    to_node: Union[SldNode, dict],
    from_handle: Optional[str] = None,
    to_handle: Optional[str] = None,
    diagram: Optional[Union[SldDiagram, dict]] = None,
    *,
    voltage_tolerance: float = DEFAULT_VOLTAGE_TOLERANCE,
    matrix: Optional[dict[str, list[str]]] = None,
    normally_open: bool = False,
) -> ConnectionCheck:
    """Live validation while the user drags a connection.  ``normally_open=True`` (a tie) skips the loop check.

    If handles are omitted, every handle combination is tried and the best valid one is suggested.  When ``diagram`` is
    given, port capacity (e.g. a transformer winding allows one connection) and closed feeder loops are checked too.
    """
    matrix = matrix or ALLOWED_CONNECTIONS
    s, t = _as_node(from_node), _as_node(to_node)
    d = SldDiagram.model_validate(diagram) if isinstance(diagram, dict) else diagram
    if s.id == t.id:
        return ConnectionCheck(False, "error", [{"severity": "error", "rule": "SELF_LOOP", "message": "a node cannot be connected to itself"}])
    use = _port_use(d) if d else {}

    def evaluate(sh: str, th: str) -> tuple[list[dict], int]:
        rs = _check_pair(s, sh, t, th, voltage_tolerance, matrix)
        if d and not _is_meter(s) and not _is_meter(t):
            for node, h in ((s, sh), (t, th)):
                spec = PORTS.get(node.type, {}).get(h)
                if spec and spec["max"] is not None and use.get((node.id, h), 0) >= spec["max"]:
                    rs.append({"severity": "error", "rule": "PORT_OVERLOAD", "message": f"{_label(node)}.{h} already has {spec['max']} connection(s) (max {spec['max']})"})
        if d:
            nm = d.node_map()
            for e in d.edges:
                if {e.source, e.target} == {s.id, t.id}:
                    rs.append({"severity": "warning", "rule": "DUP_EDGE", "message": "these two nodes are already connected"})
                    break
            if s.id in nm and t.id in nm and not normally_open:
                g = _closed_graph(d)
                if g.has_node(s.id) and g.has_node(t.id) and nx.has_path(g, s.id, t.id):
                    path = nx.shortest_path(g, s.id, t.id)
                    if any(nm[p].type == "feeder" for p in path) or s.type == "feeder" or t.type == "feeder":
                        rs.append({"severity": "error", "rule": "FEEDER_LOOP", "message": "this connection would close a loop in a radially operated feeder (already connected via "
                                                                                          + " - ".join(_label(nm[p]) for p in path[:6]) + (" ..." if len(path) > 6 else "") + ")"})
        score = sum(100 if r["severity"] == "error" else 10 if r["severity"] == "warning" else 1 for r in rs)
        return rs, score

    sh_opts = [from_handle] if from_handle else list(PORTS.get(s.type, {}))
    th_opts = [to_handle] if to_handle else list(PORTS.get(t.type, {}))
    best: Optional[tuple[int, str, str, list[dict]]] = None
    for sh, th in product(sh_opts, th_opts):
        rs, sc = evaluate(sh, th)
        if best is None or sc < best[0]:
            best = (sc, sh, th, rs)
    assert best is not None
    _, sh, th, rs = best
    sev = "error" if any(r["severity"] == "error" for r in rs) else "warning" if any(r["severity"] == "warning" for r in rs) else "info" if rs else "ok"
    return ConnectionCheck(ok=sev != "error", severity=sev, reasons=rs, suggested_source_handle=sh, suggested_target_handle=th)


# ---------------------------------------------------------------------------- series chain helper
def _series_chain(g: nx.Graph, nm: dict[str, SldNode], start: str) -> set[str]:
    """Series switching devices (CB / isolator / switch) reachable from ``start`` through other series devices."""
    seen = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        for nb in g.neighbors(cur):
            if nb not in seen and nm[nb].type in SWITCHING_TYPES:
                seen.add(nb)
                stack.append(nb)
    return seen


# ---------------------------------------------------------------------------- whole-diagram validation
def validate(
    diagram: Union[SldDiagram, dict],
    *,
    voltage_tolerance: float = DEFAULT_VOLTAGE_TOLERANCE,
    matrix: Optional[dict[str, list[str]]] = None,
) -> ValidationReport:
    """Validate a diagram against the grid rules (see module docstring for the rule ids)."""
    matrix = matrix or ALLOWED_CONNECTIONS
    if isinstance(diagram, dict):
        try:
            diagram = SldDiagram.model_validate(diagram)
        except ValidationError as ex:
            issues = [Issue("error", "INVALID_SCHEMA", f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}") for err in ex.errors()[:50]]
            return ValidationReport(False, issues, {"nodes": 0, "edges": 0, "errors": len(issues), "warnings": 0, "infos": 0})
    d: SldDiagram = diagram
    issues: list[Issue] = []
    nm: dict[str, SldNode] = {}

    # --- integrity
    seen_assets: dict[str, str] = {}
    for n in d.nodes:
        if n.id in nm:
            issues.append(Issue("error", "DUP_NODE_ID", f"duplicate node id '{n.id}'", [n.id]))
            continue
        nm[n.id] = n
        a = n.data.asset_id
        if a:
            if a in seen_assets:
                issues.append(Issue("error", "DUP_ASSET_ID", f"asset '{a}' appears on more than one node ({seen_assets[a]}, {n.id})", [seen_assets[a], n.id]))
            else:
                seen_assets[a] = n.id
        elif n.type not in ("load", "meter") and not n.data.stub and not getattr(n.data, "junction", False):
            issues.append(Issue("info", "MISSING_ASSET_ID", f"{n.type} '{n.data.label or n.id}' is not linked to a registered asset", [n.id]))
    eids: set[str] = set()
    valid_edges: list[SldEdge] = []
    pair_seen: dict[tuple, str] = {}
    for e in d.edges:
        if e.id in eids:
            issues.append(Issue("error", "DUP_EDGE_ID", f"duplicate edge id '{e.id}'", edges=[e.id]))
            continue
        eids.add(e.id)
        if e.source not in nm or e.target not in nm:
            missing = [x for x in (e.source, e.target) if x not in nm]
            issues.append(Issue("error", "EDGE_DANGLING", f"connection '{e.id}' references missing node(s): {', '.join(missing)}", edges=[e.id]))
            continue
        if e.source == e.target:
            issues.append(Issue("error", "SELF_LOOP", f"connection '{e.id}' connects node '{e.source}' to itself", [e.source], [e.id]))
            continue
        key = (frozenset((e.source, e.target)), frozenset(((e.source, e.source_handle), (e.target, e.target_handle))))
        if key in pair_seen:
            issues.append(Issue("warning", "DUP_EDGE", f"connections '{pair_seen[key]}' and '{e.id}' join the same terminals", [e.source, e.target], [e.id, pair_seen[key]]))
            continue
        pair_seen[key] = e.id
        valid_edges.append(e)

    # --- per-edge electrical rules
    for e in valid_edges:
        s, t = nm[e.source], nm[e.target]
        sh = e.source_handle or (next(iter(PORTS[s.type])) if len(PORTS[s.type]) == 1 else None)
        th = e.target_handle or (next(iter(PORTS[t.type])) if len(PORTS[t.type]) == 1 else None)
        if sh is None or th is None:  # ambiguous handle -> only type matrix can be judged
            if not types_may_connect(s.type, t.type, matrix):
                issues.append(Issue("error", "CONN_NOT_ALLOWED", f"{s.type} '{_label(s)}' cannot be connected to {t.type} '{_label(t)}'", [s.id, t.id], [e.id]))
            continue
        for r in _check_pair(s, sh, t, th, voltage_tolerance, matrix):
            issues.append(Issue(r["severity"], r["rule"], r["message"], [s.id, t.id], [e.id]))

    # --- port capacity & transformer windings
    use = _port_use(SldDiagram(nodes=list(nm.values()), edges=valid_edges))
    for n in nm.values():
        for h, spec in PORTS[n.type].items():
            c = use.get((n.id, h), 0)
            if spec["max"] is not None and c > spec["max"] and n.type not in TRANSFORMER_TYPES:
                issues.append(Issue("error", "PORT_OVERLOAD", f"{n.type} '{_label(n)}' handle '{h}' has {c} connections (max {spec['max']})", [n.id]))
        if n.type in TRANSFORMER_TYPES:
            for h, rule, name in (("hv", "TRAFO_HV_CONNECTION", "HV"), ("lv", "TRAFO_LV_CONNECTION", "LV")):
                c = use.get((n.id, h), 0)
                if c == 0:
                    issues.append(Issue("error", rule, f"transformer '{_label(n)}' has no {name} connection (exactly one required)", [n.id]))
                elif c > 1:
                    issues.append(Issue("error", rule, f"transformer '{_label(n)}' has {c} {name} connections (exactly one allowed; use a busbar to fan out)", [n.id]))
            hv, lv = n.data.hv_kv, n.data.lv_kv
            if hv is None or lv is None:
                issues.append(Issue("warning", "TRAFO_VOLTAGE_MISSING", f"transformer '{_label(n)}' needs hv_kv and lv_kv", [n.id]))
            elif hv <= lv:
                issues.append(Issue("error", "TRAFO_VOLTAGE_ORDER", f"transformer '{_label(n)}': HV ({hv:g} kV) must be higher than LV ({lv:g} kV)", [n.id]))

    # --- graph rules
    g = nx.Graph()
    g.add_nodes_from(nm)
    for e in valid_edges:
        g.add_edge(e.source, e.target)
    for nid in nm:
        if g.degree(nid) == 0 and len(nm) > 1:
            issues.append(Issue("warning", "ORPHAN_NODE", f"'{_label(nm[nid])}' ({nm[nid].type}) is not connected to anything", [nid]))
    sources = [n.id for n in nm.values() if n.type in SOURCE_TYPES]
    non_trivial = [n for n in nm.values() if n.type not in SOURCE_TYPES]
    if not sources and non_trivial:
        issues.append(Issue("error", "NO_SOURCE", "diagram has no source (grid source, generator, solar PV or battery)"))
    comps = list(nx.connected_components(g))
    terminals = {"load", "distribution_transformer", "feeder", "capacitor_bank"}
    for comp in comps:
        if len(comp) < 2:
            continue
        if not any(nm[x].type in SOURCE_TYPES for x in comp):
            for x in sorted(comp):
                if nm[x].type in terminals:
                    issues.append(Issue("error", "INCOMPLETE_PATH", f"no electrical path from any source to {nm[x].type} '{_label(nm[x])}'", [x]))
    # closed-state analysis
    cg = _closed_graph(SldDiagram(nodes=list(nm.values()), edges=valid_edges))
    for comp in nx.connected_components(cg):
        srcs = [x for x in comp if nm[x].type == "grid_source"]
        if len(srcs) > 1:
            issues.append(Issue("warning", "PARALLEL_SOURCES", f"{len(srcs)} grid sources are connected in parallel through closed devices ({', '.join(_label(nm[x]) for x in srcs)})", sorted(srcs)))
    try:
        cycles = nx.cycle_basis(cg)
    except nx.NetworkXError:
        cycles = []
    for cyc in cycles:
        if any(nm[x].type == "feeder" for x in cyc):
            issues.append(Issue("error", "FEEDER_LOOP", "closed loop through feeder(s) in a radially operated network: " + " - ".join(_label(nm[x]) for x in cyc), list(cyc)))
    # de-energised (info) - structurally connected to a source but isolated by open devices
    structural_ok = {x for comp in comps if any(nm[y].type in SOURCE_TYPES for y in comp) for x in comp}
    energised = {x for comp in nx.connected_components(cg) if any(nm[y].type in SOURCE_TYPES and not (nm[y].type in SWITCHING_TYPES) for y in comp) for x in comp}
    dead = sorted(x for x in structural_ok - energised if nm[x].type not in SWITCHING_TYPES)
    if dead:
        issues.append(Issue("info", "DEENERGISED", f"{len(dead)} element(s) are isolated from every source by open devices", dead))

    # --- breaker / isolator sequencing and protection
    for n in nm.values():
        if n.type == "isolator":
            chain = _series_chain(g, nm, n.id)
            if not any(nm[x].type == "circuit_breaker" for x in chain):
                issues.append(Issue("warning", "ISOLATOR_WITHOUT_BREAKER", f"isolator '{_label(n)}' has no circuit breaker in series - isolators must not interrupt load current", [n.id]))
            elif n.data.state == "open" and any(nm[x].type == "circuit_breaker" and nm[x].data.state == "closed" for x in chain):
                cb = next(nm[x] for x in chain if nm[x].type == "circuit_breaker" and nm[x].data.state == "closed")
                issues.append(Issue("warning", "BREAKER_ISOLATOR_STATE", f"breaker '{_label(cb)}' is closed while its series isolator '{_label(n)}' is open - the circuit is isolated; confirm intended state", [cb.id, n.id]))
    for e in valid_edges:  # a feeder whose incoming terminal sits directly on a bus/transformer/source has no protection device
        for fid, fh, oid in ((e.source, e.source_handle, e.target), (e.target, e.target_handle, e.source)):
            f, o = nm[fid], nm[oid]
            if f.type == "feeder" and fh == "in" and o.type in ("busbar", "power_transformer", "grid_source"):
                issues.append(Issue("warning", "FEEDER_NO_BREAKER", f"feeder '{_label(f)}' is connected directly to {o.type} '{_label(o)}' without a circuit breaker", [fid, oid], [e.id]))

    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda i: (order[i.severity], i.rule))
    stats = {"nodes": len(nm), "edges": len(valid_edges), "errors": sum(i.severity == "error" for i in issues),
             "warnings": sum(i.severity == "warning" for i in issues), "infos": sum(i.severity == "info" for i in issues),
             "sources": len(sources), "components": len(comps)}
    return ValidationReport(valid=stats["errors"] == 0, issues=issues, stats=stats)


# ---------------------------------------------------------------------------- operating (switching) sequence check
def check_operation(diagram: Union[SldDiagram, dict], node_id: str, action: str) -> ConnectionCheck:
    """May the device ``node_id`` be operated (``open`` / ``close``) in the diagram's current state?

    Rules: isolators may only be operated with every series circuit breaker open; closing a normally-open tie
    must not join two energised sources / form a feeder loop.
    """
    d = SldDiagram.model_validate(diagram) if isinstance(diagram, dict) else diagram
    nm = d.node_map()
    n = nm.get(node_id)
    reasons: list[dict] = []
    if n is None or n.type not in SWITCHING_TYPES:
        return ConnectionCheck(False, "error", [{"severity": "error", "rule": "NOT_SWITCHABLE", "message": f"'{node_id}' is not a switching device"}])
    if action not in ("open", "close"):
        raise ValueError("action must be 'open' or 'close'")
    if (n.data.state or "closed") == ("open" if action == "open" else "closed"):
        reasons.append({"severity": "warning", "rule": "NO_CHANGE", "message": f"'{_label(n)}' is already {n.data.state or 'closed'}"})
    g = nx.Graph()
    g.add_nodes_from(nm)
    for e in d.edges:
        if e.source in nm and e.target in nm:
            g.add_edge(e.source, e.target)
    if n.type == "isolator":
        chain = _series_chain(g, nm, n.id)
        live = [x for x in chain if nm[x].type == "circuit_breaker" and nm[x].data.state != "open"]
        if live:
            reasons.append({"severity": "error", "rule": "ISOLATOR_UNDER_LOAD", "message": f"isolator '{_label(n)}' must not be operated while breaker '{_label(nm[live[0]])}' is closed - open the breaker first"})
    if action == "close":
        d2 = d.model_copy(deep=True)
        d2.node_map()[node_id].data.state = "closed"
        cg0 = _closed_graph(d)
        cg1 = _closed_graph(d2)
        before = {frozenset(c) for c in nx.connected_components(cg0)}
        grid_comps = [c for c in nx.connected_components(cg0) if any(nm[x].type == "grid_source" for x in c)]
        nbrs = list(g.neighbors(node_id))
        sides = [next((c for c in grid_comps if nb in c), None) for nb in nbrs]
        energised_sides = [c for c in sides if c is not None]
        if len(energised_sides) >= 2 and energised_sides[0] is not energised_sides[1]:
            reasons.append({"severity": "error", "rule": "PARALLEL_ENERGISED_SOURCES", "message": f"closing '{_label(n)}' would parallel two energised sources"})
        for cyc in nx.cycle_basis(cg1):
            if node_id in cyc and any(nm[x].type == "feeder" for x in cyc):
                reasons.append({"severity": "error", "rule": "FEEDER_LOOP", "message": f"closing '{_label(n)}' would close a loop through feeder(s)"})
                break
    sev = "error" if any(r["severity"] == "error" for r in reasons) else "warning" if reasons else "ok"
    return ConnectionCheck(ok=sev != "error", severity=sev, reasons=reasons)
