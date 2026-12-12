"""
Pure-Python electrical network model shared by the load-flow, fault, what-if, losses and SLD engines.

No database, no web framework.  A DB -> model builder (owned by the GRID stream) fills it from
``assets / asset_connections / telemetry``.  See ``docs/03_DATA_MODEL.md`` section 3.

Sign conventions
  * Load.p_mw / q_mvar      : positive = consumption
  * Der.p_mw / q_mvar       : positive = generation (BESS: discharge positive, charge negative)
  * Shunt.q_mvar            : positive = capacitive injection (capacitor bank) per step
All dataclasses are JSON-serialisable through ``NetworkModel.to_dict`` / ``from_dict``.
"""
from __future__ import annotations

import copy
import math
import random
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Type, TypeVar

import networkx as nx

SCHEMA_VERSION = "1.0"

BUS_KINDS = ("grid", "hv_bus", "mv_bus", "tap", "lv_bus", "der")
ELEMENT_KINDS = ("bus", "line", "trafo", "load", "der", "shunt", "ext_grid", "switch")


# --------------------------------------------------------------------------- elements
@dataclass
class Bus:
    id: str
    name: str = ""
    vn_kv: float = 11.0
    kind: str = "mv_bus"
    asset_id: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    in_service: bool = True
    proposed: bool = False
    substation_id: Optional[str] = None


@dataclass
class Line:
    id: str
    from_bus: str
    to_bus: str
    length_km: float
    r_ohm_per_km: float
    x_ohm_per_km: float
    c_nf_per_km: float = 0.0
    max_i_ka: float = 0.3
    parallel: int = 1
    asset_id: Optional[str] = None
    feeder_id: Optional[str] = None
    in_service: bool = True
    proposed: bool = False
    conductor: Optional[str] = None
    r0_ohm_per_km: Optional[float] = None
    x0_ohm_per_km: Optional[float] = None
    c0_nf_per_km: Optional[float] = None


@dataclass
class Trafo:
    id: str
    hv_bus: str
    lv_bus: str
    sn_mva: float
    vn_hv_kv: float
    vn_lv_kv: float
    vk_percent: float
    vkr_percent: float
    pfe_kw: float = 0.0
    i0_percent: float = 0.0
    tap_pos: int = 0
    tap_neutral: int = 0
    tap_min: int = -8
    tap_max: int = 8
    tap_step_percent: float = 1.25
    tap_side: str = "hv"
    asset_id: Optional[str] = None
    kind: str = "distribution"  # power | distribution
    in_service: bool = True
    feeder_id: Optional[str] = None
    proposed: bool = False
    vector_group: Optional[str] = None  # e.g. "Dyn", "YNyn" (needed for 1-ph short circuit)
    vk0_percent: Optional[float] = None
    vkr0_percent: Optional[float] = None


@dataclass
class Load:
    id: str
    bus: str
    p_mw: float
    q_mvar: float = 0.0
    asset_id: Optional[str] = None
    category: Optional[str] = None
    scaling: float = 1.0
    in_service: bool = True
    feeder_id: Optional[str] = None
    proposed: bool = False


@dataclass
class Der:
    id: str
    bus: str
    p_mw: float
    q_mvar: float = 0.0
    kind: str = "solar"  # solar | wind | bess | other
    asset_id: Optional[str] = None
    in_service: bool = True
    feeder_id: Optional[str] = None
    proposed: bool = False


@dataclass
class Shunt:
    id: str
    bus: str
    q_mvar: float  # +ve = capacitive injection at 1.0 pu, per step
    step: int = 1
    max_step: int = 1
    asset_id: Optional[str] = None
    in_service: bool = True
    proposed: bool = False


@dataclass
class ExtGrid:
    id: str
    bus: str
    vm_pu: float = 1.0
    va_degree: float = 0.0
    s_sc_max_mva: Optional[float] = None
    rx_max: Optional[float] = None
    s_sc_min_mva: Optional[float] = None
    rx_min: Optional[float] = None
    asset_id: Optional[str] = None
    in_service: bool = True


@dataclass
class SwitchEl:
    id: str
    bus: str
    element_type: str  # line | trafo | bus
    element_id: str  # line/trafo id, or the other bus id for bus-bus switches
    closed: bool = True
    asset_id: Optional[str] = None
    normally_open: bool = False  # tie / normally-open point
    proposed: bool = False


@dataclass
class Issue:
    level: str  # error | warning | info
    code: str
    message: str
    element_kind: Optional[str] = None
    element_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


T = TypeVar("T")


def _build(cls: Type[T], d: Dict[str, Any]) -> T:
    names = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    return cls(**{k: v for k, v in d.items() if k in names})  # type: ignore[arg-type]


_COLLECTIONS: Dict[str, Type] = {
    "buses": Bus,
    "lines": Line,
    "trafos": Trafo,
    "loads": Load,
    "ders": Der,
    "shunts": Shunt,
    "ext_grids": ExtGrid,
    "switches": SwitchEl,
}


# --------------------------------------------------------------------------- model
@dataclass
class NetworkModel:
    name: str = "network"
    base_mva: float = 1.0
    f_hz: float = 50.0
    buses: List[Bus] = field(default_factory=list)
    lines: List[Line] = field(default_factory=list)
    trafos: List[Trafo] = field(default_factory=list)
    loads: List[Load] = field(default_factory=list)
    ders: List[Der] = field(default_factory=list)
    shunts: List[Shunt] = field(default_factory=list)
    ext_grids: List[ExtGrid] = field(default_factory=list)
    switches: List[SwitchEl] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)

    # ---- (de)serialisation ------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "name": self.name,
            "base_mva": self.base_mva,
            "f_hz": self.f_hz,
            "meta": copy.deepcopy(self.meta),
        }
        for k in _COLLECTIONS:
            d[k] = [asdict(e) for e in getattr(self, k)]
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "NetworkModel":
        m = cls(
            name=d.get("name", "network"),
            base_mva=float(d.get("base_mva", 1.0)),
            f_hz=float(d.get("f_hz", 50.0)),
            meta=copy.deepcopy(d.get("meta") or {}),
        )
        for k, typ in _COLLECTIONS.items():
            setattr(m, k, [_build(typ, e) for e in d.get(k, [])])
        return m

    def copy(self) -> "NetworkModel":
        return copy.deepcopy(self)

    # ---- lookups ----------------------------------------------------------
    def _index(self, attr: str) -> Dict[str, Any]:
        return {e.id: e for e in getattr(self, attr)}

    def bus(self, bid: str) -> Bus:
        for b in self.buses:
            if b.id == bid:
                return b
        raise KeyError(f"unknown bus {bid}")

    def get(self, kind: str, eid: str):
        """kind in bus|line|trafo|load|der|shunt|ext_grid|switch"""
        attr = {"bus": "buses", "line": "lines", "trafo": "trafos", "load": "loads", "der": "ders",
                "shunt": "shunts", "ext_grid": "ext_grids", "switch": "switches"}[kind]
        for e in getattr(self, attr):
            if e.id == eid:
                return e
        raise KeyError(f"unknown {kind} {eid}")

    def all_ids(self) -> Dict[str, set]:
        return {k: {e.id for e in getattr(self, k)} for k in _COLLECTIONS}

    # ---- topology ---------------------------------------------------------
    def _open_line_ends(self) -> Dict[str, set]:
        """line/trafo id -> set of bus ids at which an OPEN switch disconnects it"""
        out: Dict[str, set] = defaultdict(set)
        for s in self.switches:
            if s.element_type in ("line", "trafo") and not s.closed:
                out[s.element_id].add(s.bus)
        return out

    def active_edges(self) -> Iterator[Tuple[str, str, str, str]]:
        """Yield (u, v, kind, element_id) for every branch that currently conducts."""
        in_service_bus = {b.id for b in self.buses if b.in_service}
        open_ends = self._open_line_ends()
        for ln in self.lines:
            if not ln.in_service or ln.from_bus not in in_service_bus or ln.to_bus not in in_service_bus:
                continue
            if open_ends.get(ln.id):
                continue
            yield ln.from_bus, ln.to_bus, "line", ln.id
        for t in self.trafos:
            if not t.in_service or t.hv_bus not in in_service_bus or t.lv_bus not in in_service_bus:
                continue
            if open_ends.get(t.id):
                continue
            yield t.hv_bus, t.lv_bus, "trafo", t.id
        for s in self.switches:
            if s.element_type == "bus" and s.closed and s.bus in in_service_bus and s.element_id in in_service_bus:
                yield s.bus, s.element_id, "switch", s.id

    def graph(self) -> nx.MultiGraph:
        g = nx.MultiGraph()
        g.add_nodes_from(b.id for b in self.buses if b.in_service)
        for u, v, kind, eid in self.active_edges():
            g.add_edge(u, v, key=eid, kind=kind, id=eid)
        return g

    def islands(self) -> List[set]:
        return [set(c) for c in nx.connected_components(self.graph())]

    def supplied_buses(self) -> set:
        g = self.graph()
        sup: set = set()
        for eg in self.ext_grids:
            if eg.in_service and eg.bus in g:
                sup |= nx.node_connected_component(g, eg.bus)
        return sup

    def unsupplied_buses(self) -> set:
        return {b.id for b in self.buses if b.in_service} - self.supplied_buses()

    def radial_parents(self, source_bus: str) -> Dict[str, Optional[Tuple[str, str, str]]]:
        """BFS tree from ``source_bus`` over the active graph: bus -> (parent_bus, edge_kind, edge_id)."""
        g = self.graph()
        parent: Dict[str, Optional[Tuple[str, str, str]]] = {source_bus: None}
        if source_bus not in g:
            return parent
        q = deque([source_bus])
        while q:
            u = q.popleft()
            for _, v, key, data in g.edges(u, keys=True, data=True):
                if v not in parent:
                    parent[v] = (u, data["kind"], key)
                    q.append(v)
        return parent

    def path_to_source(self, bus_id: str) -> List[str]:
        """Bus ids from the nearest supplying ext_grid bus down to ``bus_id`` (empty if unsupplied)."""
        g = self.graph()
        best: List[str] = []
        for eg in self.ext_grids:
            if eg.in_service and eg.bus in g and bus_id in g and nx.has_path(g, eg.bus, bus_id):
                p = nx.shortest_path(g, eg.bus, bus_id)
                if not best or len(p) < len(best):
                    best = p
        return best

    def subnetwork(self, bus_ids: Iterable[str], name: Optional[str] = None) -> "NetworkModel":
        """A new model containing only the given buses and the elements fully inside them."""
        keep = set(bus_ids)
        m = NetworkModel(name=name or f"{self.name}-sub", base_mva=self.base_mva, f_hz=self.f_hz, meta=copy.deepcopy(self.meta))
        m.buses = [copy.deepcopy(b) for b in self.buses if b.id in keep]
        m.lines = [copy.deepcopy(e) for e in self.lines if e.from_bus in keep and e.to_bus in keep]
        m.trafos = [copy.deepcopy(e) for e in self.trafos if e.hv_bus in keep and e.lv_bus in keep]
        m.loads = [copy.deepcopy(e) for e in self.loads if e.bus in keep]
        m.ders = [copy.deepcopy(e) for e in self.ders if e.bus in keep]
        m.shunts = [copy.deepcopy(e) for e in self.shunts if e.bus in keep]
        m.ext_grids = [copy.deepcopy(e) for e in self.ext_grids if e.bus in keep]
        lids = {x.id for x in m.lines}
        tids = {x.id for x in m.trafos}
        m.switches = [
            copy.deepcopy(s) for s in self.switches
            if s.bus in keep and (
                (s.element_type == "line" and s.element_id in lids)
                or (s.element_type == "trafo" and s.element_id in tids)
                or (s.element_type == "bus" and s.element_id in keep))
        ]
        return m

    def substation_scope(self, ext_grid_id: str) -> "NetworkModel":
        """Sub-model of everything reachable (incl. via open tie switches) from one ext_grid -> one substation."""
        eg = self.get("ext_grid", ext_grid_id)
        g = nx.MultiGraph()
        g.add_nodes_from(b.id for b in self.buses)
        for ln in self.lines:
            g.add_edge(ln.from_bus, ln.to_bus)
        for t in self.trafos:
            g.add_edge(t.hv_bus, t.lv_bus)
        return self.subnetwork(nx.node_connected_component(g, eg.bus), name=f"{self.name}:{ext_grid_id}")

    # ---- derived quantities ----------------------------------------------
    def total_load_mw(self) -> float:
        return sum(l.p_mw * l.scaling for l in self.loads if l.in_service)

    def summary(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "buses": len(self.buses), "lines": len(self.lines), "trafos": len(self.trafos),
            "loads": len(self.loads), "ders": len(self.ders), "shunts": len(self.shunts),
            "ext_grids": len(self.ext_grids), "switches": len(self.switches),
            "total_load_mw": round(self.total_load_mw(), 6),
            "total_der_mw": round(sum(d.p_mw for d in self.ders if d.in_service), 6),
        }

    # ---- validation -------------------------------------------------------
    def validate(self) -> List[Issue]:
        issues: List[Issue] = []
        add = lambda lvl, code, msg, kind=None, eid=None: issues.append(Issue(lvl, code, msg, kind, eid))  # noqa: E731

        # duplicate ids
        for coll in _COLLECTIONS:
            seen: set = set()
            for e in getattr(self, coll):
                if e.id in seen:
                    add("error", "duplicate_id", f"duplicate {coll[:-1]} id '{e.id}'", coll[:-1], e.id)
                seen.add(e.id)

        bus_ids = {b.id for b in self.buses}
        bus_vn = {b.id: b.vn_kv for b in self.buses}

        def need_bus(kind: str, eid: str, bid: str):
            if bid not in bus_ids:
                add("error", "unknown_bus", f"{kind} '{eid}' references unknown bus '{bid}'", kind, eid)
                return False
            return True

        for b in self.buses:
            if b.vn_kv <= 0:
                add("error", "bad_voltage", f"bus '{b.id}' has non-positive nominal voltage", "bus", b.id)

        for ln in self.lines:
            ok = need_bus("line", ln.id, ln.from_bus) & need_bus("line", ln.id, ln.to_bus)
            if ln.from_bus == ln.to_bus:
                add("error", "self_loop", f"line '{ln.id}' connects bus '{ln.from_bus}' to itself", "line", ln.id)
            if ok and abs(bus_vn[ln.from_bus] - bus_vn[ln.to_bus]) > 1e-6:
                add("error", "voltage_mismatch",
                    f"line '{ln.id}' joins {bus_vn[ln.from_bus]} kV and {bus_vn[ln.to_bus]} kV buses (use a transformer)", "line", ln.id)
            if ln.length_km <= 0:
                add("warning", "zero_length", f"line '{ln.id}' has non-positive length (treated as 0.1 m)", "line", ln.id)
            if ln.r_ohm_per_km == 0 and ln.x_ohm_per_km == 0:
                add("warning", "zero_impedance", f"line '{ln.id}' has zero impedance", "line", ln.id)
            if ln.max_i_ka <= 0:
                add("warning", "no_rating", f"line '{ln.id}' has no thermal rating", "line", ln.id)

        for t in self.trafos:
            ok = need_bus("trafo", t.id, t.hv_bus) & need_bus("trafo", t.id, t.lv_bus)
            if t.hv_bus == t.lv_bus:
                add("error", "self_loop", f"transformer '{t.id}' connects bus '{t.hv_bus}' to itself", "trafo", t.id)
            if t.sn_mva <= 0:
                add("error", "bad_rating", f"transformer '{t.id}' has non-positive rating", "trafo", t.id)
            if t.vn_hv_kv <= t.vn_lv_kv:
                add("error", "bad_ratio", f"transformer '{t.id}': HV rating ({t.vn_hv_kv} kV) must exceed LV ({t.vn_lv_kv} kV)", "trafo", t.id)
            if ok:
                for side, bid, vn in (("HV", t.hv_bus, t.vn_hv_kv), ("LV", t.lv_bus, t.vn_lv_kv)):
                    if abs(bus_vn[bid] - vn) / max(vn, 1e-9) > 0.10:
                        add("error", "voltage_mismatch",
                            f"transformer '{t.id}' {side} rating {vn} kV is incompatible with bus '{bid}' ({bus_vn[bid]} kV)", "trafo", t.id)
            if t.vk_percent <= 0 or t.vkr_percent < 0 or t.vkr_percent > t.vk_percent:
                add("error", "bad_impedance", f"transformer '{t.id}' has invalid vk/vkr", "trafo", t.id)
            if not (t.tap_min <= t.tap_pos <= t.tap_max):
                add("warning", "tap_out_of_range", f"transformer '{t.id}' tap {t.tap_pos} outside [{t.tap_min},{t.tap_max}]", "trafo", t.id)

        for coll, kind, attr in (("loads", "load", "bus"), ("ders", "der", "bus"), ("shunts", "shunt", "bus"), ("ext_grids", "ext_grid", "bus")):
            for e in getattr(self, coll):
                need_bus(kind, e.id, getattr(e, attr))
        for ld in self.loads:
            if ld.p_mw < 0:
                add("warning", "negative_load", f"load '{ld.id}' has negative P (use a DER for generation)", "load", ld.id)

        lines = {x.id: x for x in self.lines}
        trafos = {x.id: x for x in self.trafos}
        for s in self.switches:
            need_bus("switch", s.id, s.bus)
            if s.element_type == "line":
                if s.element_id not in lines:
                    add("error", "unknown_element", f"switch '{s.id}' references unknown line '{s.element_id}'", "switch", s.id)
                elif s.bus not in (lines[s.element_id].from_bus, lines[s.element_id].to_bus):
                    add("error", "switch_not_at_end", f"switch '{s.id}' is not at an end of line '{s.element_id}'", "switch", s.id)
            elif s.element_type == "trafo":
                if s.element_id not in trafos:
                    add("error", "unknown_element", f"switch '{s.id}' references unknown transformer '{s.element_id}'", "switch", s.id)
                elif s.bus not in (trafos[s.element_id].hv_bus, trafos[s.element_id].lv_bus):
                    add("error", "switch_not_at_end", f"switch '{s.id}' is not at a terminal of transformer '{s.element_id}'", "switch", s.id)
            elif s.element_type == "bus":
                need_bus("switch", s.id, s.element_id)
            else:
                add("error", "bad_switch_type", f"switch '{s.id}' has unknown element_type '{s.element_type}'", "switch", s.id)

        # slack / islands
        active_eg = [e for e in self.ext_grids if e.in_service]
        if not active_eg:
            add("error", "missing_slack", "no in-service external grid (slack bus) defined")
        # dangling buses (no branch, nothing attached)
        touched: set = set()
        for ln in self.lines:
            touched |= {ln.from_bus, ln.to_bus}
        for t in self.trafos:
            touched |= {t.hv_bus, t.lv_bus}
        for s in self.switches:
            if s.element_type == "bus":
                touched |= {s.bus, s.element_id}
        attached = {e.bus for e in (*self.loads, *self.ders, *self.shunts, *self.ext_grids)}
        for b in self.buses:
            if b.id not in touched and b.id not in attached:
                add("warning", "dangling_bus", f"bus '{b.id}' is not connected to anything", "bus", b.id)

        if active_eg and not any(i.code in ("unknown_bus",) for i in issues):
            uns = self.unsupplied_buses()
            if uns:
                loads_off = sorted(l.id for l in self.loads if l.in_service and l.bus in uns)
                add("warning", "unsupplied_island",
                    f"{len(uns)} bus(es) are not connected to any source ({len(loads_off)} load(s) un-served)", "bus",
                    sorted(uns)[0])
            # loops (meshed) are informational for radial distribution
            g = self.graph()
            n_comp = nx.number_connected_components(g)
            if g.number_of_edges() > g.number_of_nodes() - n_comp:
                add("info", "meshed", "network contains loops (not purely radial)")
        return issues

    @property
    def is_valid(self) -> bool:
        return not any(i.level == "error" for i in self.validate())


# --------------------------------------------------------------------------- sample/test builders
CONDUCTORS: Dict[str, Dict[str, float]] = {
    # name: r, x [ohm/km], c [nF/km], thermal limit [kA]  (11 kV overhead ACSR, typical figures)
    "Rabbit":  {"r": 0.5400, "x": 0.3900, "c": 9.0, "imax": 0.205},
    "Dog":     {"r": 0.2732, "x": 0.3850, "c": 9.5, "imax": 0.300},
    "Wolf":    {"r": 0.1869, "x": 0.3700, "c": 10.0, "imax": 0.390},
    "Panther": {"r": 0.1390, "x": 0.3550, "c": 10.5, "imax": 0.460},
}
DT_SIZES_KVA = (100, 160, 200, 315, 400, 500, 630, 1000)
PT_SIZES_MVA = (3.15, 5.0, 8.0, 10.0, 12.5, 16.0, 20.0)


def _next_std(value: float, sizes: Sequence[float]) -> float:
    for s in sizes:
        if s >= value:
            return float(s)
    return float(sizes[-1])


def pick_conductor(i_ka: float, utilisation: float = 0.85) -> str:
    for name, c in CONDUCTORS.items():
        if c["imax"] * utilisation >= i_ka:
            return name
    return "Panther"


def _add_substation(
    m: NetworkModel, rng: random.Random, ss: str, *, trafos_per_substation: int, feeders_per_substation: int,
    dts_per_feeder: int, dt_counter: List[int], loading_range: Tuple[float, float], grid_sc_mva: float,
    ext_vm_pu: float, pt_tap_pos: int, dt_tap_pos: int, lat0: float, lon0: float,
) -> Dict[str, Any]:
    """Create one 33/11 kV substation with feeders; returns bookkeeping for tie creation."""
    b33 = f"BUS-{ss}-33"
    m.buses.append(Bus(b33, b33, 33.0, "grid", asset_id=f"GRID-{ss}", lat=lat0, lon=lon0, substation_id=ss))
    m.ext_grids.append(ExtGrid(f"GRID-{ss}", b33, vm_pu=ext_vm_pu, s_sc_max_mva=grid_sc_mva, rx_max=0.1,
                               s_sc_min_mva=grid_sc_mva * 0.7, rx_min=0.1, asset_id=f"GRID-{ss}"))
    sections = [chr(ord("A") + i) for i in range(trafos_per_substation)]
    for sec in sections:
        m.buses.append(Bus(f"BUS-{ss}-{sec}", f"BUS-{ss}-{sec}", 11.0, "mv_bus", asset_id=f"BUS-{ss}-{sec}",
                           lat=lat0 + 0.002, lon=lon0 + 0.002, substation_id=ss))
    feeder_sec: Dict[str, str] = {}
    feeder_tail: Dict[str, str] = {}
    feeder_load_mva: Dict[str, float] = {}
    sec_load: Dict[str, float] = {s: 0.0 for s in sections}
    for fi in range(1, feeders_per_substation + 1):
        fid = f"FDR-{ss}-{fi:02d}"
        sec = sections[(fi - 1) % len(sections)]
        feeder_sec[fid] = sec
        head = f"BUS-{ss}-{sec}"
        # DT sizes/loads first so that the conductor can be chosen from the trunk current
        dts = []
        for _ in range(dts_per_feeder):
            dt_counter[0] += 1
            kva = rng.choice(DT_SIZES_KVA)
            u = rng.uniform(*loading_range)
            pf = rng.uniform(0.88, 0.96)
            s_load = kva * u / 1000.0
            dts.append((f"DT-{dt_counter[0]:04d}", kva, s_load, pf))
        trunk_mva = sum(d[2] for d in dts)
        feeder_load_mva[fid] = trunk_mva
        sec_load[sec] += trunk_mva
        i_ka = trunk_mva / (math.sqrt(3) * 11.0)
        cname = pick_conductor(i_ka * 1.25)  # headroom for emergency transfer
        c = CONDUCTORS[cname]
        prev = head
        first_line = None
        for k, (dt_id, kva, s_load, pf) in enumerate(dts, start=1):
            tap = f"BUS-{fid}-T{k}"
            ang = rng.uniform(0, 2 * math.pi)
            dlat, dlon = 0.006 * k * math.sin(ang), 0.006 * k * math.cos(ang)
            m.buses.append(Bus(tap, tap, 11.0, "tap", lat=lat0 + dlat, lon=lon0 + dlon, substation_id=ss))
            lid = f"LN-{fid}-{k:02d}"
            m.lines.append(Line(lid, prev, tap, round(rng.uniform(0.6, 2.0), 3), c["r"], c["x"], c["c"], c["imax"],
                                asset_id=lid, feeder_id=fid, conductor=cname,
                                r0_ohm_per_km=3 * c["r"], x0_ohm_per_km=3 * c["x"], c0_nf_per_km=c["c"] * 0.6))
            if first_line is None:
                first_line = lid
            lv = f"BUS-{dt_id}-LV"
            m.buses.append(Bus(lv, lv, 0.433, "lv_bus", asset_id=dt_id, lat=lat0 + dlat, lon=lon0 + dlon, substation_id=ss))
            sn = kva / 1000.0
            vkr = 2.0 if kva <= 200 else (1.4 if kva <= 500 else 1.1)
            m.trafos.append(Trafo(dt_id, tap, lv, sn, 11.0, 0.433, 4.5, vkr, pfe_kw=round(kva * 0.0030, 3),
                                  i0_percent=1.5 if kva <= 200 else 1.2, tap_pos=dt_tap_pos, tap_neutral=0,
                                  tap_min=-2, tap_max=2, tap_step_percent=2.5, asset_id=dt_id, kind="distribution",
                                  feeder_id=fid, vector_group="Dyn", vk0_percent=4.5, vkr0_percent=vkr))
            m.loads.append(Load(f"LD-{dt_id}", lv, round(s_load * pf, 6), round(s_load * math.sqrt(1 - pf ** 2), 6),
                                asset_id=dt_id, category=rng.choice(["residential", "commercial", "industrial", "agricultural"]),
                                feeder_id=fid))
            prev = tap
        feeder_tail[fid] = prev
        # head breaker at the section bus end of the first line
        m.switches.append(SwitchEl(f"CB-{fid}", head, "line", first_line, True, asset_id=f"CB-{fid}"))
    # power transformers (one per section)
    for i, sec in enumerate(sections, start=1):
        sn = _next_std(max(sec_load[sec], 1.0) / 0.72, PT_SIZES_MVA)
        ptid = f"PTR-{ss}-{i}"
        m.trafos.append(Trafo(ptid, b33, f"BUS-{ss}-{sec}", sn, 33.0, 11.0, 8.0, 0.7, pfe_kw=round(sn * 1.1, 3),
                              i0_percent=0.25, tap_pos=pt_tap_pos, tap_neutral=0, tap_min=-8, tap_max=8,
                              tap_step_percent=1.25, asset_id=ptid, kind="power", vector_group="Dyn",
                              vk0_percent=8.0, vkr0_percent=0.7))
        m.switches.append(SwitchEl(f"CB-{ptid}", b33, "trafo", ptid, True, asset_id=f"CB-{ptid}"))
    return {"feeder_sec": feeder_sec, "feeder_tail": feeder_tail, "feeder_load_mva": feeder_load_mva}


def build_sample_network(
    n_substations: int = 1,
    trafos_per_substation: int = 3,
    feeders_per_substation: int = 5,
    dts_per_feeder: int = 4,
    seed: int = 7,
    *,
    with_ties: bool = True,
    n_solar: int = 0,
    solar_mw: float = 0.25,
    loading_range: Tuple[float, float] = (0.45, 0.85),
    grid_sc_mva: float = 600.0,
    ext_vm_pu: float = 1.0,
    pt_tap_pos: int = -4,
    dt_tap_pos: int = -1,
    name: str = "sample",
) -> NetworkModel:
    """
    Simulator-like network: per substation a 33 kV slack bus, ``trafos_per_substation`` 33/11 kV transformers each
    feeding an 11 kV section bus, ``feeders_per_substation`` radial 11 kV feeders (round-robin over sections) with
    ``dts_per_feeder`` 11/0.433 kV distribution transformers tapped along the trunk, one aggregated load per DT LV bus,
    head breakers, and normally-open tie lines (+open switch) between neighbouring feeders / adjacent substations.
    Defaults (n_substations=10) reproduce the default demo scale: 10 x 5 x 4 = 200 DTs.
    """
    rng = random.Random(seed)
    m = NetworkModel(name=name)
    counter = [0]
    books: List[Dict[str, Any]] = []
    for si in range(1, n_substations + 1):
        ss = f"SS{si:02d}"
        books.append(_add_substation(
            m, rng, ss, trafos_per_substation=trafos_per_substation, feeders_per_substation=feeders_per_substation,
            dts_per_feeder=dts_per_feeder, dt_counter=counter, loading_range=loading_range, grid_sc_mva=grid_sc_mva,
            ext_vm_pu=ext_vm_pu, pt_tap_pos=pt_tap_pos, dt_tap_pos=dt_tap_pos,
            lat0=23.0225 + 0.05 * si, lon0=72.5714 + 0.05 * (si % 4)))
    if with_ties:
        n_tie = 0

        def add_tie(fa: str, fb: str, tail_a: str, tail_b: str):
            nonlocal n_tie
            n_tie += 1
            ln = f"LN-TIE-{n_tie:03d}"
            c = CONDUCTORS["Dog"]
            m.lines.append(Line(ln, tail_a, tail_b, round(rng.uniform(0.8, 2.2), 3), c["r"], c["x"], c["c"], c["imax"],
                                asset_id=ln, feeder_id=None, conductor="Dog",
                                r0_ohm_per_km=3 * c["r"], x0_ohm_per_km=3 * c["x"], c0_nf_per_km=c["c"] * 0.6))
            m.switches.append(SwitchEl(f"SW-TIE-{n_tie:03d}", tail_b, "line", ln, False, asset_id=f"SW-TIE-{n_tie:03d}",
                                       normally_open=True))

        for bk, ss_i in zip(books, range(1, n_substations + 1)):
            fids = list(bk["feeder_tail"].keys())
            for a, b in zip(fids[0::2], fids[1::2]):
                add_tie(a, b, bk["feeder_tail"][a], bk["feeder_tail"][b])
            if ss_i < n_substations and fids:  # cross-substation tie
                nxt = books[ss_i]
                nf = list(nxt["feeder_tail"].keys())
                add_tie(fids[-1], nf[-1], bk["feeder_tail"][fids[-1]], nxt["feeder_tail"][nf[-1]])
    # solar PV on random DT LV buses
    lv_loads = [l for l in m.loads]
    rng.shuffle(lv_loads)
    for i in range(n_solar):
        ld = lv_loads[i % len(lv_loads)]
        m.ders.append(Der(f"SOL-{i + 1:02d}", ld.bus, solar_mw, 0.0, "solar", asset_id=f"SOL-{i + 1:02d}", feeder_id=ld.feeder_id))
    m.meta["builder"] = "build_sample_network"
    return m


def from_feeder_chain(
    n_dt: int = 4,
    dt_kva: float = 500.0,
    dt_load_fraction: float = 0.7,
    pf: float = 0.92,
    segment_km: float = 1.5,
    conductor: str = "Dog",
    *,
    pt_mva: float = 10.0,
    ext_vm_pu: float = 1.0,
    pt_tap_pos: int = 0,
    dt_tap_pos: int = 0,
    with_pt: bool = True,
    name: str = "feeder-chain",
) -> NetworkModel:
    """
    Deterministic single radial feeder:  [33 kV slack] -PT- [11 kV bus] -line- T1 -line- T2 ... Tn, each tap
    with an 11/0.433 kV DT and a load at the LV bus.  With ``with_pt=False`` the slack sits directly on the
    11 kV bus (useful for closed-form checks).
    """
    m = NetworkModel(name=name)
    c = CONDUCTORS[conductor]
    if with_pt:
        m.buses.append(Bus("B33", "B33", 33.0, "grid", substation_id="SS01"))
        m.buses.append(Bus("B11", "B11", 11.0, "mv_bus", substation_id="SS01"))
        m.ext_grids.append(ExtGrid("GRID", "B33", vm_pu=ext_vm_pu, s_sc_max_mva=600.0, rx_max=0.1,
                                   s_sc_min_mva=400.0, rx_min=0.1))
        m.trafos.append(Trafo("PTR-1", "B33", "B11", pt_mva, 33.0, 11.0, 8.0, 0.7, pfe_kw=pt_mva * 1.1, i0_percent=0.25,
                              tap_pos=pt_tap_pos, kind="power", vector_group="Dyn", vk0_percent=8.0, vkr0_percent=0.7))
    else:
        m.buses.append(Bus("B11", "B11", 11.0, "grid", substation_id="SS01"))
        m.ext_grids.append(ExtGrid("GRID", "B11", vm_pu=ext_vm_pu, s_sc_max_mva=300.0, rx_max=0.1,
                                   s_sc_min_mva=200.0, rx_min=0.1))
    prev = "B11"
    for k in range(1, n_dt + 1):
        tap, lv = f"T{k}", f"LV{k}"
        m.buses.append(Bus(tap, tap, 11.0, "tap", lat=23.0 + 0.01 * k, lon=72.5, substation_id="SS01"))
        m.buses.append(Bus(lv, lv, 0.433, "lv_bus", substation_id="SS01"))
        m.lines.append(Line(f"L{k}", prev, tap, segment_km, c["r"], c["x"], c["c"], c["imax"], feeder_id="FDR-1",
                            conductor=conductor, r0_ohm_per_km=3 * c["r"], x0_ohm_per_km=3 * c["x"], c0_nf_per_km=c["c"] * 0.6))
        sn = dt_kva / 1000.0
        m.trafos.append(Trafo(f"DT{k}", tap, lv, sn, 11.0, 0.433, 4.5, 1.4, pfe_kw=dt_kva * 0.003, i0_percent=1.2,
                              tap_pos=dt_tap_pos, tap_min=-2, tap_max=2, tap_step_percent=2.5, kind="distribution",
                              feeder_id="FDR-1", vector_group="Dyn", vk0_percent=4.5, vkr0_percent=1.4))
        s = sn * dt_load_fraction
        m.loads.append(Load(f"LD{k}", lv, s * pf, s * math.sqrt(1 - pf ** 2), feeder_id="FDR-1"))
        prev = tap
    m.switches.append(SwitchEl("CB-FDR-1", "B11", "line", "L1", True))
    return m
