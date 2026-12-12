"""A mutable (model + pandapower net) pair for fast repeated what-if evaluations without rebuilding the net."""
from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pandapower as pp

from ..limits import DEFAULT_LIMITS, Limits
from ..loadflow import PFOptions, build_pandapower_net, run_ac_powerflow
from ..loadflow.runner import _solve
from ..network_model import NetworkModel, Shunt


class WhatIfSession:
    """
    Keeps ``model`` and the built pandapower net in sync for cheap switch / service-state / tap / rating / shunt edits.
    The caller's model is copied; the session never touches it.

    Two ways to evaluate:
      * ``run()``   - full result dict (same schema as ``run_ac_powerflow``); always a COLD solve.
      * ``solve()`` + ``light()`` - solver only and a handful of summary arrays read straight from the pandapower result
        tables (no dict extraction).  ``solve(warm=True)`` starts from the previous solution - valid while the topology
        is unchanged (taps, shunts, DER output, loads); use a cold solve after switching.
    """

    def __init__(self, model: NetworkModel, options: Optional[PFOptions] = None, limits: Optional[Limits] = None):
        self.model = model.copy()
        self.opts = options or PFOptions(trace_sources=False)
        self.lim = limits or DEFAULT_LIMITS
        self.bt = build_pandapower_net(self.model)
        self.evaluations = 0
        self._last_ok = False

    # ---- edits (each keeps model and net consistent)
    def set_switch(self, switch_id: str, closed: bool) -> bool:
        sw = self.model.get("switch", switch_id)
        old = sw.closed
        sw.closed = closed
        idx = self.bt.switch_idx.get(switch_id)
        if idx is not None:
            self.bt.net.switch.at[idx, "closed"] = closed
        self._last_ok = False  # topology changed: never warm-start across a switching action
        return old

    def set_in_service(self, kind: str, eid: str, flag: bool) -> bool:
        el = self.model.get(kind, eid)
        old = el.in_service
        el.in_service = flag
        table = {"line": ("line", self.bt.line_idx), "trafo": ("trafo", self.bt.trafo_idx), "bus": ("bus", self.bt.bus_idx),
                 "load": ("load", self.bt.load_idx), "der": ("sgen", self.bt.der_idx), "shunt": ("shunt", self.bt.shunt_idx)}[kind]
        self.bt.net[table[0]].at[table[1][eid], "in_service"] = flag
        if kind in ("line", "trafo", "bus"):
            self._last_ok = False
        return old

    def set_tap(self, trafo_id: str, tap_pos: int) -> int:
        t = self.model.get("trafo", trafo_id)
        old = t.tap_pos
        t.tap_pos = tap_pos
        self.bt.net.trafo.at[self.bt.trafo_idx[trafo_id], "tap_pos"] = tap_pos
        return old

    def set_trafo_rating(self, trafo_id: str, sn_mva: float) -> float:
        t = self.model.get("trafo", trafo_id)
        old = t.sn_mva
        t.sn_mva = sn_mva
        self.bt.net.trafo.at[self.bt.trafo_idx[trafo_id], "sn_mva"] = sn_mva
        return old

    def set_der_p(self, der_id: str, p_mw: float) -> float:
        d = self.model.get("der", der_id)
        old = d.p_mw
        d.p_mw = p_mw
        self.bt.net.sgen.at[self.bt.der_idx[der_id], "p_mw"] = p_mw
        return old

    # ---- shunts (capacitor banks) added / moved / removed in place - no rebuild
    def add_shunt(self, shunt_id: str, bus: str, q_mvar: float, in_service: bool = True) -> None:
        if any(s.id == shunt_id for s in self.model.shunts):
            raise ValueError(f"shunt '{shunt_id}' already exists")
        self.model.shunts.append(Shunt(shunt_id, bus, q_mvar, proposed=True, in_service=in_service))
        idx = pp.create_shunt(self.bt.net, self.bt.bus_idx[bus], q_mvar=-q_mvar, p_mw=0.0, step=1, max_step=1,
                              name=shunt_id, in_service=in_service)
        self.bt.shunt_idx[shunt_id] = int(idx)

    def move_shunt(self, shunt_id: str, bus: Optional[str] = None, q_mvar: Optional[float] = None,
                   in_service: Optional[bool] = None) -> None:
        s = self.model.get("shunt", shunt_id)
        idx = self.bt.shunt_idx[shunt_id]
        if bus is not None:
            s.bus = bus
            self.bt.net.shunt.at[idx, "bus"] = self.bt.bus_idx[bus]
        if q_mvar is not None:
            s.q_mvar = q_mvar
            self.bt.net.shunt.at[idx, "q_mvar"] = -q_mvar
        if in_service is not None:
            s.in_service = in_service
            self.bt.net.shunt.at[idx, "in_service"] = in_service

    def remove_shunt(self, shunt_id: str) -> None:
        s = self.model.get("shunt", shunt_id)
        self.model.shunts.remove(s)
        idx = self.bt.shunt_idx.pop(shunt_id)
        self.bt.net.shunt.drop(idx, inplace=True)
        if idx in self.bt.net.res_shunt.index:
            self.bt.net.res_shunt.drop(idx, inplace=True)

    # ---- evaluation
    def run(self) -> Dict[str, Any]:
        """Full result dict, cold solve."""
        self.evaluations += 1
        res = run_ac_powerflow(self.model, self.opts, self.lim, built=self.bt)
        self._last_ok = bool(res["converged"])
        return res

    def solve(self, warm: bool = False) -> bool:
        """Solver only.  ``warm=True`` initialises from the previous solution (same topology only)."""
        self.evaluations += 1
        init = "results" if (warm and self._last_ok) else None
        sol = _solve(self.bt, self.opts, init=init)
        if not sol["converged"] and init:
            sol = _solve(self.bt, self.opts)
        self._last_ok = bool(sol["converged"])
        return self._last_ok

    def light(self) -> Dict[str, Any]:
        """Summary arrays of the last solution straight from the pandapower result tables (call after a converged solve)."""
        net = self.bt.net
        vm_all = net.res_bus["vm_pu"].to_numpy(float)
        vm = vm_all[np.isfinite(vm_all)]
        ll = net.res_line["loading_percent"].to_numpy(float)
        tl = net.res_trafo["loading_percent"].to_numpy(float)
        ll, tl = ll[np.isfinite(ll)], tl[np.isfinite(tl)]
        lp = net.res_load["p_mw"].to_numpy(float)
        dead = net.load["in_service"].to_numpy(bool) & ~np.isfinite(lp)
        unserved = float((net.load["p_mw"].to_numpy(float) * net.load["scaling"].to_numpy(float))[dead].sum())
        return {
            "vm": vm, "min_vm": float(vm.min()) if len(vm) else None, "max_vm": float(vm.max()) if len(vm) else None,
            "line_loading": ll, "trafo_loading": tl,
            "max_line_loading": float(ll.max()) if len(ll) else 0.0, "max_trafo_loading": float(tl.max()) if len(tl) else 0.0,
            "losses_mw": float(np.nansum(net.res_line["pl_mw"].to_numpy(float)) + np.nansum(net.res_trafo["pl_mw"].to_numpy(float))),
            "ext_p_mw": float(np.nansum(net.res_ext_grid["p_mw"].to_numpy(float))),
            "ext_q_mvar": float(np.nansum(net.res_ext_grid["q_mvar"].to_numpy(float))),
            "unserved_mw": unserved,
        }

    def supplied(self) -> set:
        return self.model.supplied_buses()
