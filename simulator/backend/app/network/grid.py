"""In-memory numeric view of the network (loaded from the DB) used by the physics engine,
plus the radial topology / energisation builder that honours switch states and faults."""
from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from ..physics import profiles as pf
from .catalog import DEFAULT_NETWORK_CONFIG

SQRT3 = math.sqrt(3.0)


def _sorted(rows):
    return sorted(rows, key=lambda a: a.asset_id)


class Grid:
    """Static, array-based representation. Index orders follow sorted asset_id."""

    @classmethod
    def load(cls, session: Session) -> "Grid":
        g = cls()
        assets = session.execute(select(m.Asset)).scalars().all()
        by: dict[str, list[m.Asset]] = defaultdict(list)
        for a in assets:
            by[a.asset_type].append(a)
        g.asset_meta = {a.asset_id: (a.asset_type, a.substation_id, a.feeder_id) for a in assets}
        g.asset_names = {a.asset_id: a.name for a in assets}
        g.asset_pos = {a.asset_id: (a.lat, a.lon) for a in assets}

        subs, ptrs, fdrs, dts, mets = (_sorted(by[k]) for k in
                                       ("substation", "power_transformer", "feeder", "distribution_transformer", "smart_meter"))
        solars, besss, caps = (_sorted(by[k]) for k in ("solar_pv", "bess", "capacitor_bank"))
        g.sub_ids = [a.asset_id for a in subs]
        g.ptr_ids = [a.asset_id for a in ptrs]
        g.fdr_ids = [a.asset_id for a in fdrs]
        g.dt_ids = [a.asset_id for a in dts]
        g.sol_ids = [a.asset_id for a in solars]
        g.bess_ids = [a.asset_id for a in besss]
        g.cap_ids = [a.asset_id for a in caps]
        g.sub_idx = {k: i for i, k in enumerate(g.sub_ids)}
        g.ptr_idx = {k: i for i, k in enumerate(g.ptr_ids)}
        g.fdr_idx = {k: i for i, k in enumerate(g.fdr_ids)}
        g.dt_idx = {k: i for i, k in enumerate(g.dt_ids)}
        S, P, F, D = len(subs), len(ptrs), len(fdrs), len(dts)
        g.S, g.P, g.F, g.D = S, P, F, D

        # substations
        g.sub_lat = np.array([a.lat for a in subs])
        g.sub_ssc_kva = np.array([float((next((x for x in by["grid_source"] if x.substation_id == a.asset_id), None) or a).attrs.get("s_sc_mva", 500.0)) * 1000.0
                                  for a in subs]) if subs else np.zeros(0)
        # power transformers
        g.ptr_sub = np.array([g.sub_idx[a.substation_id] for a in ptrs], dtype=int)
        g.ptr_rating = np.array([a.rated_kva or 5000.0 for a in ptrs])
        g.ptr_z = np.array([a.attrs.get("z_pct", 7.15) for a in ptrs])
        g.ptr_pcu = np.array([a.attrs.get("pcu_kw", 20.0) for a in ptrs])
        g.ptr_pfe = np.array([a.attrs.get("pfe_kw", 5.0) for a in ptrs])
        g.ptr_i0 = np.array([a.attrs.get("i0_pct", 0.25) for a in ptrs])
        g.ptr_step = np.array([a.attrs.get("tap_step_pct", 1.25) for a in ptrs])
        g.ptr_tapmin = np.array([a.attrs.get("tap_min", -8) for a in ptrs], dtype=int)
        g.ptr_tapmax = np.array([a.attrs.get("tap_max", 8) for a in ptrs], dtype=int)
        g.ptr_section_bus = [a.attrs.get("section_bus") for a in ptrs]
        g.ptr_by_bus = {b: i for i, b in enumerate(g.ptr_section_bus)}
        # feeders
        g.fdr_ptr = np.array([g.ptr_idx[a.attrs["ptr_id"]] for a in fdrs], dtype=int)
        g.fdr_sub = np.array([g.sub_idx[a.substation_id] for a in fdrs], dtype=int)
        g.fdr_rated_a = np.array([a.rated_a or 300.0 for a in fdrs])
        g.fdr_cb = [a.attrs["cb_id"] for a in fdrs]
        g.fdr_iso = [a.attrs["iso_id"] for a in fdrs]
        g.fdr_dom = [a.attrs.get("dominant_category", "residential") for a in fdrs]
        # distribution transformers
        g.dt_feeder = np.array([g.fdr_idx[a.feeder_id] for a in dts], dtype=int)
        g.dt_rating = np.array([a.rated_kva or 200.0 for a in dts])
        g.dt_z = np.array([a.attrs.get("z_pct", 4.5) for a in dts])
        g.dt_pcu = np.array([a.attrs.get("pcu_kw", 2.0) for a in dts])
        g.dt_pfe = np.array([a.attrs.get("pfe_kw", 0.4) for a in dts])
        g.dt_i0 = np.array([a.attrs.get("i0_pct", 1.6) for a in dts])
        g.dt_alpha_p = np.array([a.attrs.get("alpha_p", 1.0) for a in dts])
        g.dt_alpha_q = np.array([a.attrs.get("alpha_q", 2.0) for a in dts])
        g.dt_nonlin = np.array([a.attrs.get("nonlinear_share", 0.2) for a in dts])
        g.dt_tap = np.array([float(a.attrs.get("tap_pct", 0.0)) for a in dts])      # off-load tap (% of LV no-load voltage), chosen by network/taps.py
        g.dt_sub = np.array([g.sub_idx[a.substation_id] for a in dts], dtype=int)
        # meters sorted by (dt, id)
        dt_of = {a.asset_id: a.attrs.get("dt_id", a.parent_id) for a in mets}
        mets = sorted(mets, key=lambda a: (g.dt_idx[dt_of[a.asset_id]], a.asset_id))
        g.met_ids = [a.asset_id for a in mets]
        g.met_idx = {k: i for i, k in enumerate(g.met_ids)}
        M = len(mets)
        g.M = M
        g.m_dt = np.array([g.dt_idx[dt_of[a.asset_id]] for a in mets], dtype=int)
        g.m_starts = np.searchsorted(g.m_dt, np.arange(D)) if M else np.zeros(D, dtype=int)
        g.m_counts = np.bincount(g.m_dt, minlength=D) if M else np.zeros(D, dtype=int)
        g.m_cat = np.array([pf.CAT_INDEX[a.attrs.get("category", "residential")] for a in mets], dtype=int)
        g.m_kw = np.array([a.attrs.get("connected_kw", 20.0) for a in mets])
        g.m_pf = np.array([a.attrs.get("pf_nom", 0.95) for a in mets])
        g.m_offset_h = np.array([a.attrs.get("offset_min", 0.0) / 60.0 for a in mets])
        g.m_shift = np.array([a.attrs.get("shift", 0) for a in mets], dtype=int)
        g.m_group = np.array([a.attrs.get("agri_group", 0) for a in mets], dtype=int)
        g.m_lt_z = np.array([a.attrs.get("lt_z_pu", 0.015) for a in mets])
        g.m_tamper = np.array([a.attrs.get("tamper_factor", 1.0) for a in mets])
        g.m_cf = np.array([pf.CAT_PARAMS[pf.CATEGORIES[c]]["cf"] for c in g.m_cat])
        g.m_consumer = [a.attrs.get("consumer_id") for a in mets]
        g.cat_members = [np.where(g.m_cat == c)[0] for c in range(4)]
        # DER
        g.sol_dt = np.array([g.dt_idx[a.attrs["dt_id"]] for a in solars], dtype=int)
        g.sol_rated = np.array([a.attrs.get("rated_kw", 100.0) for a in solars])
        g.sol_kind = [a.attrs.get("kind", "rooftop") for a in solars]
        g.sol_roof = np.array([k == "rooftop" for k in g.sol_kind], dtype=bool)
        g.sol_gamma = np.array([a.attrs.get("gamma_per_c", -0.004) for a in solars])
        g.sol_eff = np.array([a.attrs.get("inverter_eff", 0.975) for a in solars])
        g.sol_derate = np.array([a.attrs.get("derate", 0.95) for a in solars])
        g.sol_lat = np.array([a.lat for a in solars])
        g.sol_lon = np.array([a.lon for a in solars])
        g.bess_ptr = np.array([g.ptr_by_bus[a.attrs["section_bus"]] for a in besss], dtype=int)
        g.bess_rated = np.array([a.attrs.get("rated_kw", 1000.0) for a in besss])
        g.bess_cap = np.array([a.attrs.get("capacity_kwh", 2000.0) for a in besss])
        g.bess_soc0 = np.array([a.attrs.get("soc_init", 0.55) for a in besss])
        g.cap_ptr = np.array([g.ptr_by_bus[a.attrs["section_bus"]] for a in caps], dtype=int)
        g.cap_kvar = np.array([a.attrs.get("kvar", 1200.0) for a in caps])
        # dense incidence helpers
        g.H_dtf = np.zeros((D, F)); g.H_dtf[np.arange(D), g.dt_feeder] = 1.0  # DT -> home feeder
        g.H_fp = np.zeros((F, P)); g.H_fp[np.arange(F), g.fdr_ptr] = 1.0      # feeder -> PTR (section)
        g.H_ps = np.zeros((P, S)); g.H_ps[np.arange(P), g.ptr_sub] = 1.0      # PTR -> substation
        g.H_bp = np.zeros((len(besss), P)); g.H_bp[np.arange(len(besss)), g.bess_ptr] = 1.0
        g.H_cp = np.zeros((len(caps), P)); g.H_cp[np.arange(len(caps)), g.cap_ptr] = 1.0
        g.H_sd_roof = np.zeros((len(solars), D)); g.H_sd_ground = np.zeros((len(solars), D))
        for i, d in enumerate(g.sol_dt):
            (g.H_sd_roof if g.sol_roof[i] else g.H_sd_ground)[i, d] = 1.0
        # electrical edges between DTs / feeder heads
        conns = session.execute(select(m.Connection)).scalars().all()
        e_a, e_b, e_r, e_x, e_len, e_sw, e_kind, e_feeder = [], [], [], [], [], [], [], []
        g.head_edge = [-1] * F
        g.fdr_edges: list[list[int]] = [[] for _ in range(F)]
        for c in conns:
            if c.conn_type in ("feeds", "switch", "tie") and c.to_id in g.dt_idx and (c.from_id in g.dt_idx or c.from_id in g.fdr_idx):
                ei = len(e_a)
                L = c.length_km or 0.0
                if c.from_id in g.fdr_idx:
                    f = g.fdr_idx[c.from_id]
                    e_a.append(-1); e_kind.append("head"); e_feeder.append(f); g.head_edge[f] = ei
                else:
                    e_a.append(g.dt_idx[c.from_id]); e_kind.append(c.conn_type); e_feeder.append(-1)
                e_b.append(g.dt_idx[c.to_id]); e_len.append(L)
                e_r.append((c.r_ohm_per_km or 0.0) * L); e_x.append((c.x_ohm_per_km or 0.0) * L); e_sw.append(c.via_switch_id)
        g.e_a, g.e_b = np.array(e_a, dtype=int), np.array(e_b, dtype=int)
        g.e_r, g.e_x, g.e_len = np.array(e_r), np.array(e_x), np.array(e_len)
        g.e_sw, g.e_kind, g.e_feeder = e_sw, e_kind, e_feeder
        g.E = len(e_a)
        g.adj: list[list[tuple[int, int]]] = [[] for _ in range(D)]
        for ei in range(g.E):
            if e_kind[ei] in ("switch", "tie"):
                g.adj[e_a[ei]].append((ei, e_b[ei]))
                g.adj[e_b[ei]].append((ei, e_a[ei]))
        # per-feeder ordered edge list (head, sw1, sw2...) for fault placement: walk by home feeder membership
        for ei in range(g.E):
            if e_kind[ei] == "head":
                g.fdr_edges[e_feeder[ei]].append(ei)
        for ei in range(g.E):
            if e_kind[ei] == "switch":
                g.fdr_edges[int(g.dt_feeder[e_b[ei]])].append(ei)
        for f in range(F):
            g.fdr_edges[f].sort(key=lambda ei: g.e_b[ei])  # DT ids grow along the feeder
        g.tie_edges = [ei for ei in range(g.E) if e_kind[ei] == "tie"]
        g.sw_edge = {e_sw[ei]: ei for ei in range(g.E) if e_sw[ei]}
        # switch meta
        g.switch_ids = [a.asset_id for t in ("circuit_breaker", "isolator", "switch", "capacitor_bank") for a in by[t]]
        g.switch_type = {a.asset_id: t for t in ("circuit_breaker", "isolator", "switch", "capacitor_bank") for a in by[t]}
        g.feeder_of_asset = {a.asset_id: a.feeder_id for a in assets if a.feeder_id}
        # reference location for solar geometry (mean of solar sites or centre)
        g.site_lat = float(np.mean(g.sol_lat)) if len(g.sol_lat) else float(DEFAULT_NETWORK_CONFIG["centre_lat"])
        g.site_lon = float(np.mean([a.lon for a in solars])) if solars else float(DEFAULT_NETWORK_CONFIG["centre_lon"])
        # per-DT fixed phase biases (voltage / current imbalance), deterministic
        rng = np.random.default_rng(12345)
        vb = rng.uniform(0.003, 0.012, size=(D, 1)) * rng.choice([-1, 1], size=(D, 3))
        g.dt_vbias = vb - vb.mean(axis=1, keepdims=True)
        ub = rng.uniform(0.02, 0.08, size=(D, 1)) * rng.choice([-1, 1], size=(D, 3))
        g.dt_ibias = ub - ub.mean(axis=1, keepdims=True)
        fb = rng.uniform(0.005, 0.025, size=(F, 1)) * rng.choice([-1, 1], size=(F, 3))
        g.f_ibias = fb - fb.mean(axis=1, keepdims=True)
        g.sub_names = {a.asset_id: a.name for a in subs}
        return g

    # -------------------------------------------------------------- helpers
    def feeders_of_substation(self, sid: str) -> list[int]:
        si = self.sub_idx[sid]
        return [f for f in range(self.F) if self.fdr_sub[f] == si]


@dataclass
class Topology:
    """Result of an energisation / radial-structure pass (parents before children in `order`)."""
    par: np.ndarray
    src: np.ndarray
    seg_r: np.ndarray
    seg_x: np.ndarray
    seg_len: np.ndarray
    energized: np.ndarray
    order: list[int]
    head_ok: np.ndarray
    cap_on: np.ndarray
    ptr_ok: np.ndarray
    groups: list[np.ndarray] = field(default_factory=list)
    far_node: np.ndarray | None = None
    loops: list[tuple[int, int]] = field(default_factory=list)       # (edge idx, dt idx) double-fed nodes
    fault_hits: dict[int, int] = field(default_factory=dict)         # source feeder -> faulted edge idx
    par_edge: np.ndarray | None = None
    cap_ok: bool = True


def build_topology(grid: Grid, closed: dict[str, bool], ptr_ok: np.ndarray | None = None,
                   fault_edges: set[int] | None = None, r_mult: np.ndarray | None = None) -> Topology:
    D, F = grid.D, grid.F
    fault_edges = fault_edges or set()
    ptr_ok = np.ones(grid.P, dtype=bool) if ptr_ok is None else ptr_ok
    par = -np.ones(D, dtype=int)
    par_edge = -np.ones(D, dtype=int)
    src = np.zeros(D, dtype=int)
    seg_r, seg_x, seg_len = np.zeros(D), np.zeros(D), np.zeros(D)
    energized = np.zeros(D, dtype=bool)
    order: list[int] = []
    head_ok = np.zeros(F, dtype=bool)
    loops: list[tuple[int, int]] = []
    hits: dict[int, int] = {}

    def take(ei: int, nb: int, p: int, f: int):
        energized[nb] = True
        par[nb], par_edge[nb], src[nb] = p, ei, f
        k = r_mult[nb] if r_mult is not None else 1.0
        seg_r[nb], seg_x[nb], seg_len[nb] = grid.e_r[ei] * k, grid.e_x[ei] * k, grid.e_len[ei]
        order.append(nb)

    for f in range(F):
        ok = closed.get(grid.fdr_cb[f], True) and closed.get(grid.fdr_iso[f], True) and bool(ptr_ok[grid.fdr_ptr[f]])
        head_ok[f] = ok
        if not ok:
            continue
        he = grid.head_edge[f]
        if he < 0:
            continue
        d0 = int(grid.e_b[he])
        if he in fault_edges:
            hits[f] = he
            continue
        if energized[d0]:
            loops.append((he, d0))
            continue
        take(he, d0, -1, f)
        q = deque([d0])
        while q:
            cur = q.popleft()
            for ei, nb in grid.adj[cur]:
                if ei == par_edge[cur]:
                    continue
                sw = grid.e_sw[ei]
                if sw is not None and not closed.get(sw, not (grid.e_kind[ei] == "tie")):
                    continue
                if ei in fault_edges:
                    hits[f] = ei
                    continue
                if energized[nb]:
                    loops.append((ei, nb))
                    continue
                take(ei, nb, cur, f)
                q.append(nb)

    groups = [np.where(energized & (src == f))[0] for f in range(F)]
    far = -np.ones(F, dtype=int)
    for f in range(F):
        if len(groups[f]):
            far[f] = int(groups[f][-1])  # BFS order => last visited is (one of) the farthest
    last = {}
    for d in order:
        last[int(src[d])] = d
    for f, d in last.items():
        far[f] = d
    cap_on = np.array([closed.get(c, True) for c in grid.cap_ids], dtype=bool) if grid.cap_ids else np.zeros(0, dtype=bool)
    return Topology(par=par, src=src, seg_r=seg_r, seg_x=seg_x, seg_len=seg_len, energized=energized, order=order, head_ok=head_ok,
                    cap_on=cap_on, ptr_ok=ptr_ok, groups=groups, far_node=far, loops=loops, fault_hits=hits, par_edge=par_edge)


def default_closed(session: Session) -> dict[str, bool]:
    rows = session.execute(select(m.SwitchState)).scalars().all()
    return {r.asset_id: (r.state == "closed") for r in rows}
