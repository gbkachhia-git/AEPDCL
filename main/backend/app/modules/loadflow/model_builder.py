"""DB -> ``NetworkModel`` builder for the load-flow / what-if / fault engines (stream GRID-LF).

Reads the *asset registry* (``assets`` + ``asset_connections``, i.e. the digitised network that the Integration
Hub keeps in sync with GIS/SCADA) and a *telemetry snapshot* (latest, or the newest sample at/before a historical
timestamp) and produces an electrically complete :class:`app.engines.network_model.NetworkModel`.

Every modelling assumption is explicit, listed in ``BuildResult.assumptions`` and every place where measured data
was missing (and a documented fallback was used) is listed in ``BuildResult.fallbacks`` so the UI can flag it.

Topology interpretation
-----------------------
* ``busbar`` .................. one Bus (33 kV bus, 11 kV bus sections)
* ``feeder`` .................. one 11 kV junction Bus (head of the feeder, after breaker + isolator)
* ``distribution_transformer``  HV tap Bus + LV Bus + Trafo (+ Load on the LV bus)
* ``power_transformer`` ....... Trafo between the 33 kV bus (higher voltage neighbour) and the 11 kV section bus
* ``grid_source`` ............. ExtGrid on its 33 kV bus (voltage = measured 33 kV side of the PTRs when available)
* ``capacitor_bank`` .......... Shunt on the bus it is connected to
* ``solar_pv|wind|bess|other_der``  Der on the DT LV bus (rooftop) / DT HV bus (ground) / section bus (BESS)
* ``circuit_breaker|isolator|switch`` are *series devices*: they never become buses. They are collapsed into the
  connection between the two electrical nodes around them and become pandapower switches on the resulting line.
  This works whether the registry stores the device as an intermediate node (``DT -> SW -> DT``) or as the ``via``
  attribute of a direct edge.
* ``smart_meter``, ``consumer``, ``lt_feeder`` are not modelled (loads are lumped at the DT LV bus).

Direction of edges (upstream -> downstream) is not relied upon for impedance; it is only used for ordering.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from sqlalchemy import bindparam, select, text
from sqlalchemy.orm import Session

from app.engines.limits import Limits
from app.engines.network_model import Bus, Der, ExtGrid, Line, Load, NetworkModel, Shunt, SwitchEl, Trafo
from app.models.assets import Asset, AssetConnection

SUPPLY_CONN = {"feeds", "switch", "tie", "busbar"}
DEVICE_TYPES = {"circuit_breaker", "isolator", "switch"}
DER_TYPES = {"solar_pv", "wind", "bess", "other_der"}
JUNCTION_TYPES = {"busbar", "feeder", "distribution_transformer"}
TERMINAL_TYPES = JUNCTION_TYPES | {"power_transformer", "grid_source", "capacitor_bank"}
ACTIVE_STATUSES = {"in_service", "existing"}

# Conductor library (11 kV / 33 kV overhead ACSR). r, x in ohm/km, ampacity in A. Used only when neither the connection
# nor the feeder carries impedance data (documented default).
CONDUCTORS: dict[str, tuple[float, float, float]] = {
    "squirrel": (1.394, 0.425, 90.0), "weasel": (0.929, 0.410, 120.0), "rabbit": (0.5426, 0.390, 210.0),
    "dog": (0.2712, 0.380, 300.0), "wolf": (0.1815, 0.365, 400.0), "panther": (0.1363, 0.350, 460.0),
}
DEFAULT_CONDUCTOR_11KV = "rabbit"
DEFAULT_CONDUCTOR_33KV = "dog"
ROUTE_FACTOR = 1.25  # route length = haversine * factor when no length is stored

SNAP_FIELDS = ("p_kw", "q_kvar", "v_pu", "v_ll_kv", "v_hv_kv", "tap_pos", "i_avg_a", "loading_pct", "supply_ok", "comm_ok",
               "s_kva", "temp_c", "freq_hz")
SNAP_TYPES = ("distribution_transformer", "power_transformer", "feeder", "substation", "solar_pv", "bess")


# ----------------------------------------------------------------------------------------------- options/results
@dataclass
class BuildOptions:
    scope: str = "network"               # network | substation | feeder
    scope_id: Optional[str] = None       # substation or feeder asset_id
    ts: Optional[datetime] = None        # None = latest (telemetry_latest); else newest sample <= ts within tolerance
    tolerance_min: float = 30.0
    use_measured_loads: bool = True
    use_measured_ext_grid_voltage: bool = True
    use_measured_taps: bool = True
    fallback_dt_loading: float = 0.5     # fraction of DT kVA used when a DT has no (fresh) measurement
    fallback_pf: float = 0.92
    load_scale: float = 1.0
    include_der: bool = True
    ptr_tap_side: str = "lv"             # simulator convention: +tap raises LV voltage == pandapower LV-side changer


@dataclass
class BuildResult:
    model: NetworkModel
    scope: dict[str, Any]
    snapshot: dict[str, Any]
    fallbacks: list[dict[str, str]]
    assumptions: list[str]
    warnings: list[str]
    elements: dict[str, dict[str, Any]]      # "bus:<id>" / "line:<id>" / "trafo:<id>" -> {asset_id, asset_type, feeder_id, substation_id, name}
    focus: dict[str, list[str]]              # element ids that are "in focus" for the selected scope (bus/line/trafo/load)
    snap: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)  # raw telemetry snapshot (asset_id -> values)


# ----------------------------------------------------------------------------------------------- telemetry snapshot
def snapshot(db: Session, ts: Optional[datetime] = None, tolerance_min: float = 30.0,
             asset_types: Iterable[str] = SNAP_TYPES) -> dict[str, dict[str, Any]]:
    """Newest telemetry per asset: from ``telemetry_latest`` (ts=None) or the newest raw sample in (ts - tol, ts]."""
    cols = ", ".join(SNAP_FIELDS)
    types = list(asset_types)
    if ts is None:
        sql = text(f"SELECT asset_id, asset_type, ts, stale, extra, {cols} FROM telemetry_latest WHERE asset_type IN :types")
        params: dict[str, Any] = {}
    else:
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        sql = text(f"SELECT DISTINCT ON (asset_id) asset_id, asset_type, ts, false AS stale, extra, {cols} FROM telemetry "
                   f"WHERE asset_type IN :types AND ts <= :ts AND ts > :t0 ORDER BY asset_id, ts DESC")
        params = {"ts": ts, "t0": ts - timedelta(minutes=tolerance_min)}
    sql = sql.bindparams(bindparam("types", expanding=True))
    out: dict[str, dict[str, Any]] = {}
    for r in db.execute(sql, {**params, "types": types}).mappings():
        d = dict(r)
        out[d.pop("asset_id")] = d
    return out


def snapshot_series(db: Session, frm: datetime, to: datetime, step_s: int,
                    asset_types: Iterable[str] = ("distribution_transformer", "solar_pv", "bess", "power_transformer")) -> dict[str, dict[datetime, dict[str, float]]]:
    """Bucketed (AVG per ``step_s``) telemetry for a time range: {asset_id: {bucket_ts: {field: value}}}. One query."""
    sql = text(
        "SELECT asset_id, to_timestamp(floor(extract(epoch from ts) / :step) * :step) AS b, "
        "avg(p_kw) AS p_kw, avg(q_kvar) AS q_kvar, avg(v_hv_kv) AS v_hv_kv, avg(v_ll_kv) AS v_ll_kv, avg(v_pu) AS v_pu, "
        "round(avg(tap_pos))::int AS tap_pos FROM telemetry "
        "WHERE asset_type IN :types AND ts >= :frm AND ts < :to GROUP BY asset_id, b ORDER BY b"
    ).bindparams(bindparam("types", expanding=True))
    out: dict[str, dict[datetime, dict[str, float]]] = defaultdict(dict)
    for r in db.execute(sql, {"types": list(asset_types), "frm": frm, "to": to, "step": step_s}).mappings():
        out[r["asset_id"]][r["b"]] = {k: (float(v) if v is not None else None) for k, v in r.items() if k not in ("asset_id", "b")}
    return out


# ----------------------------------------------------------------------------------------------- helpers
def _f(x: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(v) or math.isinf(v) else v


def _haversine_km(a: Asset, b: Asset) -> Optional[float]:
    if None in (a.lat, a.lon, b.lat, b.lon):
        return None
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dphi, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(h))


def _ratio(attrs: dict, default_hv: float, default_lv: float) -> tuple[float, float]:
    hv, lv = _f(attrs.get("hv_kv")), _f(attrs.get("lv_kv"))
    ratio = attrs.get("ratio")
    if (hv is None or lv is None) and isinstance(ratio, str) and "/" in ratio:
        try:
            a, b = ratio.split("/")[:2]
            hv, lv = hv or float(a), lv or float(b)
        except ValueError:
            pass
    return (hv or default_hv, lv or default_lv)


class _Builder:
    def __init__(self, assets: dict[str, Asset], conns: list[AssetConnection], snap: dict[str, dict[str, Any]], opts: BuildOptions):
        self.assets, self.snap, self.opts = assets, snap, opts
        self.model = NetworkModel(name=f"{opts.scope}:{opts.scope_id or 'all'}", base_mva=1.0)
        self.fallbacks: list[dict[str, str]] = []
        self.warnings: list[str] = []
        self.assumptions: set[str] = set()
        self.elements: dict[str, dict[str, Any]] = {}
        self.adj: dict[str, list[tuple[str, AssetConnection]]] = defaultdict(list)
        for c in conns:
            if c.connection_type not in SUPPLY_CONN or c.from_asset_id not in assets or c.to_asset_id not in assets:
                continue
            ta, tb = assets[c.from_asset_id].asset_type, assets[c.to_asset_id].asset_type
            if ta in DER_TYPES or tb in DER_TYPES or ta in ("smart_meter", "consumer", "lt_feeder") or tb in ("smart_meter", "consumer", "lt_feeder"):
                continue
            self.adj[c.from_asset_id].append((c.to_asset_id, c))
            self.adj[c.to_asset_id].append((c.from_asset_id, c))
        self.bus_of: dict[str, str] = {}          # junction asset_id -> bus id (HV side for DTs)
        self.dt_lv_bus: dict[str, str] = {}

    # ---------------------------------------------------------------------------------- generic helpers
    def active(self, a: Asset) -> bool:
        return (a.status or "in_service") in ACTIVE_STATUSES

    def fb(self, element: str, reason: str) -> None:
        self.fallbacks.append({"element": element, "reason": reason})

    def tel(self, asset_id: str) -> Optional[dict[str, Any]]:
        return self.snap.get(asset_id)

    def reg(self, kind: str, eid: str, a: Optional[Asset], name: Optional[str] = None) -> None:
        self.elements[f"{kind}:{eid}"] = {
            "asset_id": a.asset_id if a else None, "asset_type": a.asset_type if a else None,
            "feeder_id": a.feeder_id if a else None, "substation_id": a.substation_id if a else None,
            "name": name or (a.name if a else eid),
        }

    def device_closed(self, a: Asset, conn_states: Iterable[str] = ()) -> bool:
        if any(s == "open" for s in conn_states):
            return False
        if a.switch_state:
            return a.switch_state != "open"
        return not bool((a.attrs or {}).get("normally_open"))

    # ---------------------------------------------------------------------------------- build
    def build(self) -> None:
        A = self.assets
        m = self.model
        o = self.opts
        # ---- buses
        for a in A.values():
            if (a.status or "") == "proposed":
                continue
            if a.asset_type == "busbar":
                vn = a.voltage_kv or 11.0
                m.buses.append(Bus(id=a.asset_id, name=a.name, vn_kv=vn, kind="hv_bus" if vn >= 22 else "mv_bus", asset_id=a.asset_id,
                                   lat=a.lat, lon=a.lon, in_service=self.active(a), substation_id=a.substation_id))
                self.bus_of[a.asset_id] = a.asset_id
                self.reg("bus", a.asset_id, a)
            elif a.asset_type == "feeder":
                bid = f"{a.asset_id}.HEAD"
                m.buses.append(Bus(id=bid, name=f"{a.name} head", vn_kv=a.voltage_kv or 11.0, kind="mv_bus", asset_id=a.asset_id,
                                   lat=a.lat, lon=a.lon, in_service=self.active(a), substation_id=a.substation_id))
                self.bus_of[a.asset_id] = bid
                self.reg("bus", bid, a)
            elif a.asset_type == "distribution_transformer":
                hv, lv = _ratio(a.attrs or {}, a.voltage_kv or 11.0, 0.42)
                hb, lb = f"{a.asset_id}.HV", f"{a.asset_id}.LV"
                act = self.active(a)
                m.buses.append(Bus(id=hb, name=f"{a.asset_id} 11 kV tap", vn_kv=hv, kind="tap", asset_id=a.asset_id, lat=a.lat, lon=a.lon,
                                   in_service=True, substation_id=a.substation_id))
                m.buses.append(Bus(id=lb, name=f"{a.asset_id} LV", vn_kv=lv, kind="lv_bus", asset_id=a.asset_id, lat=a.lat, lon=a.lon,
                                   in_service=True, substation_id=a.substation_id))
                self.bus_of[a.asset_id] = hb
                self.dt_lv_bus[a.asset_id] = lb
                self.reg("bus", hb, a, f"{a.asset_id} HV tap")
                self.reg("bus", lb, a, f"{a.asset_id} LV")
                self._dt_trafo_and_load(a, hv, lv, hb, lb, act)
        # ---- links (junction<->junction lines, PTR, ext grid, capacitor)
        for lk in self._links():
            self._emit_link(lk)
        # ---- DER
        if o.include_der:
            self._ders()
        self._ext_grid_voltages()
        if o.load_scale != 1.0:
            for ld in m.loads:
                ld.p_mw *= o.load_scale
                ld.q_mvar *= o.load_scale
            self.assumptions.add(f"all loads scaled by {o.load_scale:g} (user option)")

    # ---------------------------------------------------------------------------------- DT: trafo + load
    def _dt_trafo_and_load(self, a: Asset, hv: float, lv: float, hb: str, lb: str, act: bool) -> None:
        at = a.attrs or {}
        sn_kva = a.rated_kva or _f(at.get("size_kva")) or 500.0
        if not a.rated_kva and not at.get("size_kva"):
            self.fb(a.asset_id, "no rated_kva — 500 kVA assumed")
        z = _f(at.get("z_pct"), 4.5)
        pcu = _f(at.get("pcu_kw"))
        if pcu is None:
            pcu = 0.0105 * sn_kva * 0.9 if sn_kva > 0 else 0.0
            self.assumptions.add("DT copper loss defaults to ~1 % of rating when pcu_kw is missing")
        vkr = max(min(pcu / sn_kva * 100.0, z * 0.95), 0.01)
        pfe = _f(at.get("pfe_kw"), 0.002 * sn_kva)
        i0 = _f(at.get("i0_pct"), 1.5)
        # Off-load DT tap (master data, attrs.tap_pct = % of the LV no-load voltage; + raises the LV side — the simulator's convention).
        # Modelled as a one-step LV-side changer whose step is |tap_pct|; without it every DT with a non-zero tap is off by that much.
        tap_pct = _f(at.get("tap_pct"), 0.0) or 0.0
        if abs(tap_pct) > 1e-9:
            tap_kw = dict(tap_pos=1 if tap_pct > 0 else -1, tap_neutral=0, tap_min=-1, tap_max=1, tap_step_percent=abs(tap_pct), tap_side="lv")
            self.assumptions.add("DT off-load tap positions (attrs.tap_pct) are applied on the LV side (+ raises LV voltage)")
        else:
            tap_kw = dict(tap_pos=0, tap_neutral=0, tap_min=0, tap_max=0, tap_step_percent=0.0)
        self.model.trafos.append(Trafo(id=a.asset_id, hv_bus=hb, lv_bus=lb, sn_mva=sn_kva / 1000.0, vn_hv_kv=hv, vn_lv_kv=lv, vk_percent=z,
                                       vkr_percent=vkr, pfe_kw=pfe, i0_percent=i0, **tap_kw, asset_id=a.asset_id, kind="distribution", in_service=act,
                                       feeder_id=a.feeder_id, vector_group="Dyn"))
        self.reg("trafo", a.asset_id, a)
        # load: measured LT-side P/Q (net of rooftop PV in the simulator; rooftop PV is added back as a DER below)
        t = self.tel(a.asset_id) if self.opts.use_measured_loads else None
        if t and t.get("p_kw") is not None and t.get("q_kvar") is not None:
            p, q = float(t["p_kw"]), float(t["q_kvar"])
            if t.get("stale"):
                self.fb(a.asset_id, "measurement is stale (no recent telemetry) — last value used")
        else:
            pf = self.opts.fallback_pf
            p = self.opts.fallback_dt_loading * sn_kva * pf
            q = p * math.tan(math.acos(pf))
            self.fb(a.asset_id, f"no telemetry at snapshot — load assumed {self.opts.fallback_dt_loading:.0%} of {sn_kva:g} kVA at pf {pf}")
        self.model.loads.append(Load(id=f"LOAD-{a.asset_id}", bus=lb, p_mw=p / 1000.0, q_mvar=q / 1000.0, asset_id=a.asset_id,
                                     category=(a.attrs or {}).get("dominant_category"), in_service=act, feeder_id=a.feeder_id))
        self.reg("load", f"LOAD-{a.asset_id}", a)

    # ---------------------------------------------------------------------------------- links
    def _links(self) -> list[dict[str, Any]]:
        A = self.assets
        links: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for t, a in A.items():
            if a.asset_type not in TERMINAL_TYPES or (a.status or "") == "proposed":
                continue
            for n, c in self.adj.get(t, []):
                devs: list[str] = []
                conns = [c]
                prev, cur = t, n
                hops = 0
                while cur in A and A[cur].asset_type in DEVICE_TYPES and hops < 12:
                    devs.append(cur)
                    nxt = [(mm, cc) for mm, cc in self.adj.get(cur, []) if mm != prev]
                    if len(nxt) != 1:
                        cur = None  # dead end / branching device
                        break
                    prev, (cur, cc) = cur, nxt[0]
                    conns.append(cc)
                    hops += 1
                if cur is None or cur == t or cur not in A or A[cur].asset_type not in TERMINAL_TYPES:
                    continue
                key = (tuple(sorted((t, cur))), tuple(sorted(devs)))
                if key in seen:
                    continue
                seen.add(key)
                links.append({"a": t, "b": cur, "devices": devs, "conns": conns})
        return links

    def _link_attr(self, lk: dict[str, Any], name: str) -> Any:
        for c in lk["conns"]:
            v = getattr(c, name, None)
            if v is None:
                v = (c.attrs or {}).get(name)
            if v is not None:
                return v
        return None

    def _link_closed(self, lk: dict[str, Any]) -> list[tuple[str, bool]]:
        res: list[tuple[str, bool]] = []
        states = [c.state for c in lk["conns"]]
        for d in lk["devices"]:
            res.append((d, self.device_closed(self.assets[d], states)))
        if not lk["devices"] and any(s == "open" for s in states):
            res.append(("", False))
        return res

    def _emit_link(self, lk: dict[str, Any]) -> None:
        A, m = self.assets, self.model
        a, b = A[lk["a"]], A[lk["b"]]
        ta, tb = a.asset_type, b.asset_type
        pair = {ta, tb}
        # --- grid source -> ext grid
        if "grid_source" in pair:
            gs, bus_a = (a, b) if ta == "grid_source" else (b, a)
            if bus_a.asset_type != "busbar":
                return
            ssc = _f((gs.attrs or {}).get("s_sc_mva"))
            m.ext_grids.append(ExtGrid(id=gs.asset_id, bus=self.bus_of[bus_a.asset_id], vm_pu=1.0, s_sc_max_mva=ssc, rx_max=0.1,
                                       asset_id=gs.asset_id, in_service=self.active(gs)))
            if ssc is None:
                self.fb(gs.asset_id, "no short-circuit capacity (s_sc_mva) — fault levels unavailable for this source")
            return
        # --- capacitor bank -> shunt
        if "capacitor_bank" in pair:
            cap, bus_a = (a, b) if ta == "capacitor_bank" else (b, a)
            if bus_a.asset_type != "busbar":
                return
            kvar = _f((cap.attrs or {}).get("kvar")) or cap.rated_kva or 0.0
            on = self.active(cap) and (cap.switch_state != "open") and all(c for _, c in self._link_closed(lk))
            m.shunts.append(Shunt(id=cap.asset_id, bus=self.bus_of[bus_a.asset_id], q_mvar=kvar / 1000.0, step=1, max_step=1,
                                  asset_id=cap.asset_id, in_service=on))
            self.reg("bus", self.bus_of[bus_a.asset_id], bus_a)
            return
        # --- power transformer
        if "power_transformer" in pair:
            ptr, other = (a, b) if ta == "power_transformer" else (b, a)
            if other.asset_type != "busbar":
                return
            self._ptr_ends.setdefault(ptr.asset_id, []).append((other, lk))
            if len(self._ptr_ends[ptr.asset_id]) == 2:
                self._emit_ptr(ptr, self._ptr_ends.pop(ptr.asset_id))
            return
        # --- junction <-> junction
        if ta in JUNCTION_TYPES and tb in JUNCTION_TYPES:
            if ta == "busbar" and tb == "busbar":
                states = self._link_closed(lk)
                m.switches.append(SwitchEl(id=(lk["devices"] or [f"{a.asset_id}~{b.asset_id}"])[0], bus=self.bus_of[a.asset_id], element_type="bus",
                                           element_id=self.bus_of[b.asset_id], closed=all(c for _, c in states) if states else True,
                                           asset_id=(lk["devices"] or [None])[0]))
                return
            self._emit_line(lk, a, b)

    _ptr_ends: dict[str, list[tuple[Asset, dict[str, Any]]]]

    def _emit_ptr(self, ptr: Asset, ends: list[tuple[Asset, dict[str, Any]]]) -> None:
        (b1, l1), (b2, l2) = ends
        if (b1.voltage_kv or 0) < (b2.voltage_kv or 0):
            (b1, l1), (b2, l2) = (b2, l2), (b1, l1)
        hv_bus, lv_bus = self.bus_of[b1.asset_id], self.bus_of[b2.asset_id]
        at = ptr.attrs or {}
        hv, lv = _ratio(at, b1.voltage_kv or 33.0, b2.voltage_kv or 11.0)
        mva = (ptr.rated_kva or (_f(at.get("rating_mva"), 0) or 0) * 1000.0 or 8000.0) / 1000.0
        z = _f(at.get("z_pct"), 7.15)
        pcu = _f(at.get("pcu_kw"), 0.0055 * mva * 1000.0)
        vkr = max(min(pcu / (mva * 1000.0) * 100.0, z * 0.95), 0.01)
        tap_pos = 0
        t = self.tel(ptr.asset_id)
        if self.opts.use_measured_taps and t and t.get("tap_pos") is not None:
            tap_pos = int(t["tap_pos"])
        elif self.opts.use_measured_taps:
            self.fb(ptr.asset_id, "no tap-position telemetry — nominal tap assumed")
        tr = Trafo(id=ptr.asset_id, hv_bus=hv_bus, lv_bus=lv_bus, sn_mva=mva, vn_hv_kv=hv, vn_lv_kv=lv, vk_percent=z, vkr_percent=vkr,
                   pfe_kw=_f(at.get("pfe_kw"), 0.0025 * mva * 1000.0), i0_percent=_f(at.get("i0_pct"), 0.3),
                   tap_pos=tap_pos, tap_neutral=int(_f(at.get("tap_nominal"), 0)), tap_min=int(_f(at.get("tap_min"), -8)),
                   tap_max=int(_f(at.get("tap_max"), 8)), tap_step_percent=_f(at.get("tap_step_pct"), 1.25),
                   tap_side=self.opts.ptr_tap_side, asset_id=ptr.asset_id, kind="power", in_service=self.active(ptr), vector_group="Dyn")
        self.model.trafos.append(tr)
        self.reg("trafo", ptr.asset_id, ptr)
        for (bus_asset, lk) in ((b1, l1), (b2, l2)):
            st = self._link_closed(lk)
            for dev, closed in st:
                self.model.switches.append(SwitchEl(id=dev or f"{ptr.asset_id}~{bus_asset.asset_id}",
                                                    bus=hv_bus if bus_asset is b1 else lv_bus, element_type="trafo", element_id=ptr.asset_id,
                                                    closed=closed, asset_id=dev or None))

    def _emit_line(self, lk: dict[str, Any], a: Asset, b: Asset) -> None:
        A, m = self.assets, self.model
        # orient: upstream -> downstream (busbar < feeder < DT)
        rank = {"busbar": 0, "feeder": 1, "distribution_transformer": 2}
        if rank[a.asset_type] > rank[b.asset_type]:
            a, b = b, a
        fb_, tb_ = self.bus_of[a.asset_id], self.bus_of[b.asset_id]
        feeder_id = b.feeder_id or a.feeder_id or (a.asset_id if a.asset_type == "feeder" else None)
        feeder = A.get(feeder_id) if feeder_id else None
        vn = m.bus(fb_).vn_kv
        # length
        length = _f(self._link_attr(lk, "length_km"))
        est = False
        if length is None:
            length = _f((b.attrs or {}).get("seg_length_km"))
        is_head = a.asset_type == "busbar" and b.asset_type == "feeder"
        if length is None and not is_head:
            hv = _haversine_km(a, b)
            if hv is not None:
                length, est = hv * ROUTE_FACTOR, True
        if length is None:
            length, est = (0.001 if is_head else 1.0), True
        if est and not is_head:
            self.fb(f"{a.asset_id}->{b.asset_id}", f"no stored length — estimated {length:.2f} km (great-circle x {ROUTE_FACTOR})")
        # impedance
        r, x = _f(self._link_attr(lk, "r_ohm_per_km")), _f(self._link_attr(lk, "x_ohm_per_km"))
        cname = self._link_attr(lk, "conductor_type") or ((feeder.attrs or {}).get("conductor") if feeder else None)
        if r is None or x is None:
            fa = (feeder.attrs or {}) if feeder else {}
            r, x = _f(fa.get("r_ohm_per_km")), _f(fa.get("x_ohm_per_km"))
        if r is None or x is None:
            key = next((k for k in CONDUCTORS if cname and k in str(cname).lower()), DEFAULT_CONDUCTOR_33KV if vn >= 22 else DEFAULT_CONDUCTOR_11KV)
            r, x = CONDUCTORS[key][0], CONDUCTORS[key][1]
            self.assumptions.add(f"conductor impedance defaulted from the ACSR library ({key}) where the registry has none")
        amp = _f(self._link_attr(lk, "rated_a")) or (feeder.rated_a if feeder and feeder.rated_a else None)
        if amp is None:
            key = next((k for k in CONDUCTORS if cname and k in str(cname).lower()), DEFAULT_CONDUCTOR_11KV)
            amp = CONDUCTORS[key][2]
        devs = lk["devices"]
        lid = (devs[0] if devs else f"{a.asset_id}~{b.asset_id}")
        if f"line:{lid}" in self.elements:
            lid = f"{lid}#{a.asset_id}"
        in_service = (self.active(feeder) if feeder else True) and self.active(a) and self.active(b)
        ln = Line(id=lid, from_bus=fb_, to_bus=tb_, length_km=max(length, 0.0001), r_ohm_per_km=r, x_ohm_per_km=x, c_nf_per_km=0.0,
                  max_i_ka=amp / 1000.0, asset_id=(devs[0] if devs else (feeder.asset_id if feeder else b.asset_id)),
                  feeder_id=feeder_id, in_service=in_service, conductor=str(cname) if cname else None)
        m.lines.append(ln)
        self.reg("line", ln.id, A.get(ln.asset_id) or b)
        self.elements[f"line:{ln.id}"]["feeder_id"] = feeder_id
        self.elements[f"line:{ln.id}"]["from"] = a.asset_id
        self.elements[f"line:{ln.id}"]["to"] = b.asset_id
        self.elements[f"line:{ln.id}"]["is_tie"] = any(c.connection_type == "tie" for c in lk["conns"])
        states = self._link_closed(lk)
        ends = [fb_, tb_]
        for i, (dev, closed) in enumerate(states):
            m.switches.append(SwitchEl(id=dev or f"{lid}.open", bus=ends[min(i, 1)], element_type="line", element_id=ln.id, closed=closed,
                                       asset_id=dev or None, normally_open=bool(dev and (A[dev].attrs or {}).get("normally_open"))))

    # ---------------------------------------------------------------------------------- DER
    def _ders(self) -> None:
        A, m = self.assets, self.model
        for a in A.values():
            if a.asset_type not in DER_TYPES or (a.status or "") == "proposed":
                continue
            at = a.attrs or {}
            t = self.tel(a.asset_id)
            p = _f((t or {}).get("p_kw"))
            q = _f((t or {}).get("q_kvar"), 0.0) or 0.0
            if p is None:
                p = 0.0
                self.fb(a.asset_id, "no telemetry at snapshot — DER output assumed 0")
            bus = None
            dt_id = at.get("dt_id") or (a.parent_asset_id if A.get(a.parent_asset_id or "") and A[a.parent_asset_id].asset_type == "distribution_transformer" else None)
            if a.asset_type in ("solar_pv", "wind", "other_der") and dt_id in self.dt_lv_bus:
                kind = str(at.get("kind", "rooftop"))
                bus = self.bus_of[dt_id] if kind == "ground" else self.dt_lv_bus[dt_id]
                if kind != "ground":
                    self.assumptions.add("rooftop PV is connected on the DT LV bus; ground-mounted PV on the DT 11 kV tap")
            if bus is None:
                sec = at.get("section_bus")
                tgt = sec if sec in self.bus_of else (a.parent_asset_id if a.parent_asset_id in self.bus_of else None)
                bus = self.bus_of.get(tgt) if tgt else None
            if bus is None:
                self.warnings.append(f"{a.asset_id}: cannot determine connection point — DER skipped")
                continue
            kind = {"solar_pv": "solar", "wind": "wind", "bess": "bess"}.get(a.asset_type, "other")
            m.ders.append(Der(id=a.asset_id, bus=bus, p_mw=p / 1000.0, q_mvar=q / 1000.0, kind=kind, asset_id=a.asset_id,
                              in_service=self.active(a), feeder_id=a.feeder_id))
            self.reg("der", a.asset_id, a)
            # the simulator's DT load measurement is NET of rooftop PV -> add it back so the LV load is the gross consumption
            if kind == "solar" and bus.endswith(".LV") and self.opts.use_measured_loads:
                dt = bus[:-3]
                ld = next((l for l in m.loads if l.asset_id == dt), None)
                if ld is not None and p > 0:
                    ld.p_mw += p / 1000.0
                    self.assumptions.add("DT telemetry is net of rooftop PV: gross LV load = measured net load + rooftop PV output")

    # ---------------------------------------------------------------------------------- ext grid voltage from measurements
    def _ext_grid_voltages(self) -> None:
        A = self.assets
        if not self.opts.use_measured_ext_grid_voltage:
            return
        by_sub: dict[str, list[float]] = defaultdict(list)
        for a in A.values():
            if a.asset_type == "power_transformer" and a.substation_id:
                t = self.tel(a.asset_id)
                v = _f((t or {}).get("v_hv_kv"))
                if v and v > 1:
                    by_sub[a.substation_id].append(v)
        bus_sub = {b.id: b for b in self.model.buses}
        for eg in self.model.ext_grids:
            b = bus_sub[eg.bus]
            vals = by_sub.get(b.substation_id or "")
            if vals:
                eg.vm_pu = min(max(sum(vals) / len(vals) / b.vn_kv, 0.90), 1.10)
                self.assumptions.add("slack (ext grid) voltage = measured 33 kV side of the substation's power transformers")
            else:
                self.fb(eg.id, "no measured 33 kV voltage — slack set to 1.00 pu")


# ----------------------------------------------------------------------------------------------- public API
def load_registry(db: Session) -> tuple[dict[str, Asset], list[AssetConnection]]:
    """Fetch the asset registry once (used by multi-step runs so each step does not re-read it)."""
    assets = {a.asset_id: a for a in db.scalars(select(Asset).where(Asset.deleted_at.is_(None)))}
    return assets, list(db.scalars(select(AssetConnection)))


def build_model(db: Session, opts: Optional[BuildOptions] = None, snap: Optional[dict[str, dict[str, Any]]] = None,
                registry: Optional[tuple[dict[str, Asset], list[AssetConnection]]] = None) -> BuildResult:
    """Build the :class:`NetworkModel` for ``opts.scope`` (network | substation | feeder) from the registry + telemetry."""
    opts = opts or BuildOptions()
    assets, conns = registry or load_registry(db)
    if snap is None:
        snap = snapshot(db, opts.ts, opts.tolerance_min)
    bld = _Builder(assets, conns, snap, opts)
    bld._ptr_ends = {}
    bld.build()
    model = bld.model
    scope_info: dict[str, Any] = {"scope": opts.scope, "scope_id": opts.scope_id}

    focus_sub: set[str] = set()
    if opts.scope == "substation":
        if not opts.scope_id or opts.scope_id not in assets:
            raise ValueError(f"unknown substation '{opts.scope_id}'")
        focus_sub = {opts.scope_id}
    elif opts.scope == "feeder":
        f = assets.get(opts.scope_id or "")
        if f is None or f.asset_type != "feeder":
            raise ValueError(f"unknown feeder '{opts.scope_id}'")
        focus_sub = {f.substation_id} if f.substation_id else set()
        scope_info["substation_id"] = f.substation_id
    focus = {"bus": [b.id for b in model.buses], "line": [l.id for l in model.lines], "trafo": [t.id for t in model.trafos],
             "load": [l.id for l in model.loads], "der": [d.id for d in model.ders]}

    if opts.scope in ("substation", "feeder"):
        import networkx as nx

        sel = {b.id for b in model.buses if b.substation_id in focus_sub}
        g = model.graph()  # active (closed) edges only: other substations join only through CLOSED ties
        keep = set(sel)
        for s in list(sel):
            if s in g:
                keep |= nx.node_connected_component(g, s)
        model = model.subnetwork(keep, name=f"{opts.scope}:{opts.scope_id}")
        kept = {k: {e.id for e in getattr(model, coll)} for k, coll in
                (("bus", "buses"), ("line", "lines"), ("trafo", "trafos"), ("load", "loads"), ("der", "ders"))}
        if opts.scope == "feeder":
            fid = opts.scope_id
            fl = {l.id for l in model.lines if l.feeder_id == fid}
            fb_ = {b.id for b in model.buses if bld.elements.get(f"bus:{b.id}", {}).get("feeder_id") == fid}
            ptr_ids = {t.id for t in model.trafos if t.kind == "power" and (assets[fid].attrs or {}).get("ptr_id") == t.id}
            sec = (assets[fid].attrs or {}).get("section_bus")
            focus = {
                "bus": sorted(fb_ | ({sec} if sec in kept["bus"] else set())),
                "line": sorted(fl),
                "trafo": sorted({t.id for t in model.trafos if t.feeder_id == fid} | ptr_ids),
                "load": sorted({l.id for l in model.loads if l.feeder_id == fid}),
                "der": sorted({d.id for d in model.ders if d.feeder_id == fid}),
            }
        else:
            focus = {k: sorted(v) for k, v in kept.items()}
    else:
        focus = {k: sorted(v) for k, v in focus.items()}

    keep_ids = {f"{k}:{i}" for k, ids in (("bus", [b.id for b in model.buses]), ("line", [l.id for l in model.lines]),
                                           ("trafo", [t.id for t in model.trafos]), ("load", [l.id for l in model.loads]),
                                           ("der", [d.id for d in model.ders])) for i in ids}
    elements = {k: v for k, v in bld.elements.items() if k in keep_ids}
    if opts.scope == "network":
        fallbacks = bld.fallbacks
    else:  # keep only fallbacks about assets that are part of the (sub)model
        rel = {v["asset_id"] for v in elements.values() if v.get("asset_id")} | {s.asset_id for s in model.switches if s.asset_id}
        fallbacks = [f for f in bld.fallbacks if f["element"] in rel or f["element"].split("->")[0] in rel]
    snap_ts = [v["ts"] for v in snap.values() if v.get("ts")]
    snap_info = {
        "mode": "latest" if opts.ts is None else "historical",
        "requested_ts": opts.ts.isoformat() if opts.ts else None,
        "tolerance_min": opts.tolerance_min,
        "telemetry_assets": len(snap),
        "oldest_sample": min(snap_ts).isoformat() if snap_ts else None,
        "newest_sample": max(snap_ts).isoformat() if snap_ts else None,
        "dt_loads_measured": sum(1 for l in model.loads if not any(f["element"] == l.asset_id for f in bld.fallbacks)),
        "dt_loads_total": len(model.loads),
    }
    model.meta = {**(model.meta or {}), "builder": "grid-lf/1", "scope": scope_info, "snapshot": snap_info,
                  "fallback_count": len(fallbacks), "data_class": "calculated"}
    return BuildResult(model=model, scope=scope_info, snapshot=snap_info, fallbacks=fallbacks, assumptions=sorted(bld.assumptions),
                       warnings=bld.warnings, elements=elements, focus=focus, snap=snap)


def limits_from_settings() -> Limits:
    """Operating limits from the live, admin-editable ``app_settings`` (docs/05 §5)."""
    from app.core import settings_service as ss

    flat = {k: ss.get_setting(k) for k in (
        "threshold.voltage.normal_low", "threshold.voltage.normal_high", "threshold.voltage.warning_low", "threshold.voltage.warning_high",
        "threshold.loading.normal_max", "threshold.loading.warning_max", "threshold.loading.high_max",
        "threshold.frequency.low", "threshold.frequency.high", "threshold.frequency.critical_low", "threshold.frequency.critical_high",
        "threshold.pf.min", "threshold.temp.dt_warn_c", "threshold.temp.dt_critical_c", "telemetry.stale_after_s")}
    return Limits.from_settings(flat)
