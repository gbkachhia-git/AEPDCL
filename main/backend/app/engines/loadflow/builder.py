"""NetworkModel -> pandapower network (11 kV lines, 33/11 & 11/0.433 kV trafos, shunts, DER sgens, loads, ext grids, switches).

Uses pandapower's *bulk* creators: building a 440-bus / 230-trafo network takes ~0.1 s instead of ~11 s with
per-element ``create_*`` calls.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List

import numpy as np
import pandapower as pp

from ..network_model import NetworkModel

MIN_LENGTH_KM = 1e-4  # zero-length lines are clamped to 0.1 m (validate() warns about them)


@dataclass
class BuiltNet:
    """A pandapower net plus id -> pandapower-index maps so results can be mapped back to model ids."""
    net: Any
    model: NetworkModel
    bus_idx: Dict[str, int] = field(default_factory=dict)
    line_idx: Dict[str, int] = field(default_factory=dict)
    trafo_idx: Dict[str, int] = field(default_factory=dict)
    load_idx: Dict[str, int] = field(default_factory=dict)
    der_idx: Dict[str, int] = field(default_factory=dict)
    shunt_idx: Dict[str, int] = field(default_factory=dict)
    ext_idx: Dict[str, int] = field(default_factory=dict)
    switch_idx: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


_EMPTY_NET_TEMPLATE: Any = None


def _new_net(name: str, f_hz: float, sn_mva: float) -> Any:
    """pp.create_empty_network() costs ~90 ms (dozens of typed DataFrames); deep-copying a cached template costs ~10 ms."""
    global _EMPTY_NET_TEMPLATE
    if _EMPTY_NET_TEMPLATE is None:
        _EMPTY_NET_TEMPLATE = pp.create_empty_network()
    net = copy.deepcopy(_EMPTY_NET_TEMPLATE)
    net["name"], net["f_hz"], net["sn_mva"] = name, f_hz, sn_mva
    return net


def pd_series_str(values: List[str], index) -> Any:
    import pandas as pd

    return pd.Series(values, index=index, dtype=object)


def _idx(ret: Any, n: int) -> List[int]:
    """Normalise whatever a bulk creator returns into a list of n ints."""
    arr = np.atleast_1d(np.asarray(ret)).astype(int).tolist()
    if len(arr) != n:
        raise RuntimeError(f"pandapower returned {len(arr)} indices for {n} elements")
    return arr


def build_pandapower_net(model: NetworkModel, *, short_circuit: bool = False, include_der: bool = True) -> BuiltNet:
    """
    Build a pandapower network from ``model``.

    * ``short_circuit=True`` additionally fills the zero-sequence / vector-group columns that IEC 60909
      calculations need (used by ``engines.faults``).
    * ``include_der=False`` leaves DER (sgen) out (short-circuit studies ignore inverter-based sources).
    """
    net = _new_net(model.name, model.f_hz, model.base_mva)
    bt = BuiltNet(net=net, model=model)

    # ---- buses
    if model.buses:
        ids = _idx(pp.create_buses(net, len(model.buses), vn_kv=[b.vn_kv for b in model.buses],
                                   name=[b.id for b in model.buses], in_service=[b.in_service for b in model.buses],
                                   type="b"), len(model.buses))
        bt.bus_idx = {b.id: i for b, i in zip(model.buses, ids)}

    # ---- lines
    if model.lines:
        kw: Dict[str, Any] = {}
        if short_circuit:
            kw = dict(
                r0_ohm_per_km=[l.r0_ohm_per_km if l.r0_ohm_per_km is not None else 3.0 * l.r_ohm_per_km for l in model.lines],
                x0_ohm_per_km=[l.x0_ohm_per_km if l.x0_ohm_per_km is not None else 3.0 * l.x_ohm_per_km for l in model.lines],
                c0_nf_per_km=[l.c0_nf_per_km if l.c0_nf_per_km is not None else 0.6 * l.c_nf_per_km for l in model.lines],
            )
        ids = _idx(pp.create_lines_from_parameters(
            net, [bt.bus_idx[l.from_bus] for l in model.lines], [bt.bus_idx[l.to_bus] for l in model.lines],
            length_km=[l.length_km if l.length_km > 0 else MIN_LENGTH_KM for l in model.lines],
            r_ohm_per_km=[l.r_ohm_per_km for l in model.lines], x_ohm_per_km=[l.x_ohm_per_km for l in model.lines],
            c_nf_per_km=[l.c_nf_per_km for l in model.lines],
            max_i_ka=[l.max_i_ka if l.max_i_ka > 0 else 1e3 for l in model.lines],
            name=[l.id for l in model.lines], parallel=[l.parallel for l in model.lines],
            in_service=[l.in_service for l in model.lines], **kw), len(model.lines))
        bt.line_idx = {l.id: i for l, i in zip(model.lines, ids)}

    # ---- transformers
    if model.trafos:
        ts = model.trafos
        kw = {}
        if short_circuit:
            kw = dict(
                vk0_percent=[t.vk0_percent if t.vk0_percent is not None else t.vk_percent for t in ts],
                vkr0_percent=[t.vkr0_percent if t.vkr0_percent is not None else t.vkr_percent for t in ts],
                mag0_percent=[100.0] * len(ts), mag0_rx=[0.0] * len(ts), si0_hv_partial=[0.9] * len(ts),
            )
        ids = _idx(pp.create_transformers_from_parameters(
            net, [bt.bus_idx[t.hv_bus] for t in ts], [bt.bus_idx[t.lv_bus] for t in ts],
            sn_mva=[t.sn_mva for t in ts], vn_hv_kv=[t.vn_hv_kv for t in ts], vn_lv_kv=[t.vn_lv_kv for t in ts],
            vkr_percent=[t.vkr_percent for t in ts], vk_percent=[t.vk_percent for t in ts],
            pfe_kw=[t.pfe_kw for t in ts], i0_percent=[t.i0_percent for t in ts], shift_degree=[0.0] * len(ts),
            tap_side=[t.tap_side for t in ts], tap_neutral=[t.tap_neutral for t in ts], tap_min=[t.tap_min for t in ts],
            tap_max=[t.tap_max for t in ts], tap_step_percent=[t.tap_step_percent for t in ts],
            tap_pos=[t.tap_pos for t in ts], name=[t.id for t in ts], in_service=[t.in_service for t in ts], **kw), len(ts))
        bt.trafo_idx = {t.id: i for t, i in zip(ts, ids)}
        # without a tap_changer_type pandapower silently IGNORES tap_pos (default None = "no tap changer")
        net.trafo["tap_changer_type"] = pd_series_str(["Ratio"] * len(ts), net.trafo.index)
        if short_circuit:  # string column cannot go through the bulk creator (pandapower isnan() check)
            net.trafo["vector_group"] = pd_series_str([t.vector_group or "Dyn" for t in ts], net.trafo.index)

    # ---- loads (positive = consumption)
    if model.loads:
        ls = model.loads
        ids = _idx(pp.create_loads(net, [bt.bus_idx[l.bus] for l in ls], p_mw=[l.p_mw for l in ls],
                                   q_mvar=[l.q_mvar for l in ls], scaling=[l.scaling for l in ls],
                                   name=[l.id for l in ls], in_service=[l.in_service for l in ls]), len(ls))
        bt.load_idx = {l.id: i for l, i in zip(ls, ids)}

    # ---- DER (positive = generation).  pandapower sgen: p_mw > 0 is generation (verified in tests).
    if include_der and model.ders:
        ds = model.ders
        ids = _idx(pp.create_sgens(net, [bt.bus_idx[d.bus] for d in ds], p_mw=[d.p_mw for d in ds],
                                   q_mvar=[d.q_mvar for d in ds], name=[d.id for d in ds],
                                   in_service=[d.in_service for d in ds]), len(ds))
        bt.der_idx = {d.id: i for d, i in zip(ds, ids)}

    # ---- shunts: model q_mvar > 0 = capacitive injection; pandapower q_mvar < 0 = capacitive
    if model.shunts:
        ss = model.shunts
        ids = _idx(pp.create_shunts(net, [bt.bus_idx[s.bus] for s in ss], q_mvar=[-s.q_mvar for s in ss],
                                    p_mw=[0.0] * len(ss), step=[max(s.step, 1) for s in ss],
                                    max_step=[max(s.max_step, 1) for s in ss], name=[s.id for s in ss],
                                    in_service=[s.in_service and s.step > 0 for s in ss]), len(ss))
        bt.shunt_idx = {s.id: i for s, i in zip(ss, ids)}

    # ---- external grids (slack)
    for e in model.ext_grids:
        kw = {}
        if e.s_sc_max_mva is not None:
            kw["s_sc_max_mva"] = e.s_sc_max_mva
            kw["rx_max"] = e.rx_max if e.rx_max is not None else 0.1
        if e.s_sc_min_mva is not None:
            kw["s_sc_min_mva"] = e.s_sc_min_mva
            kw["rx_min"] = e.rx_min if e.rx_min is not None else 0.1
        if short_circuit and e.s_sc_max_mva is not None:
            kw.update(x0x_max=1.0, r0x0_max=0.1)
            if e.s_sc_min_mva is not None:
                kw.update(x0x_min=1.0, r0x0_min=0.1)
        bt.ext_idx[e.id] = int(pp.create_ext_grid(net, bt.bus_idx[e.bus], vm_pu=e.vm_pu, va_degree=e.va_degree,
                                                  name=e.id, in_service=e.in_service, **kw))

    # ---- switches
    et_map = {"line": "l", "trafo": "t", "bus": "b"}
    sw_ok = []
    for s in model.switches:
        elem = {"line": bt.line_idx, "trafo": bt.trafo_idx, "bus": bt.bus_idx}.get(s.element_type, {}).get(s.element_id)
        if elem is None:
            bt.warnings.append(f"switch '{s.id}' references unknown {s.element_type} '{s.element_id}' (ignored)")
            continue
        sw_ok.append((s, elem))
    if sw_ok:
        ids = _idx(pp.create_switches(net, [bt.bus_idx[s.bus] for s, _ in sw_ok], [e for _, e in sw_ok],
                                      et=[et_map[s.element_type] for s, _ in sw_ok], closed=[s.closed for s, _ in sw_ok],
                                      name=[s.id for s, _ in sw_ok]), len(sw_ok))
        bt.switch_idx = {s.id: i for (s, _), i in zip(sw_ok, ids)}
    return bt
