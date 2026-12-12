"""
What-if / Analysis-mode network modifications.

``apply_modifications(model, mods)`` NEVER mutates the input model: it returns a deep copy with the edits applied,
a structured ``diff`` and the ids of all newly created ("proposed") elements, which carry ``proposed=True`` so UIs
can draw them dashed / in a different colour (RFP "Analysis mode": ad-hoc changes never touch the actual network).

Supported ``op`` values (dict keys in brackets, * = optional):
  scale_load      [target, factor, scale_q*=True]         target: 'all' | load id | [ids] | {feeder_id|bus|category|substation_id}
  set_load        [load, p_mw, q_mvar*]
  add_load        [bus, p_mw, q_mvar*, id*, category*]
  remove          [kind, id]                              kind in load|der|shunt|line|trafo|switch
  add_der         [bus, p_mw, q_mvar*, kind*='solar', id*]
  scale_der       [target 'all'|id|[ids], factor]
  add_capacitor   [bus, q_mvar, id*, step*, max_step*]
  set_shunt_step  [shunt, step]
  set_tap         [trafo, tap_pos]
  change_conductor[line | feeder_id, conductor | (r_ohm_per_km,x_ohm_per_km,max_i_ka,c_nf_per_km)]
  set_switch      [switch, closed]                        (tie reconfiguration: close a normally-open switch, open a closed one)
  set_in_service  [kind, id, in_service]
  add_bus         [id, vn_kv, kind*, name*]
  add_line        [from_bus, to_bus, length_km, conductor*|r/x/max_i_ka, id*, feeder_id*]
  add_dt          [at_bus, kva, load_kw*, pf*=0.92, line_length_km*, conductor*, id*]   new DT (+LV bus, +load); with line_length_km a new tap bus
                  and line are created from ``at_bus``
  set_transformer_rating [trafo, sn_mva]
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence

from ..network_model import (CONDUCTORS, DT_SIZES_KVA, PT_SIZES_MVA, Bus, Der, Line, Load, NetworkModel, Shunt,
                             SwitchEl, Trafo)


class WhatIfError(ValueError):
    """Invalid modification request (unknown element, out-of-range value, ...)."""


@dataclass
class WhatIfOutcome:
    model: NetworkModel
    diff: List[Dict[str, Any]] = field(default_factory=list)
    proposed: Dict[str, List[str]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"diff": self.diff, "proposed": self.proposed, "warnings": self.warnings,
                "model_summary": self.model.summary()}


_KIND_ATTR = {"load": "loads", "der": "ders", "shunt": "shunts", "line": "lines", "trafo": "trafos", "switch": "switches", "bus": "buses"}


def _get(model: NetworkModel, kind: str, eid: str):
    try:
        return model.get(kind, eid)
    except KeyError:
        raise WhatIfError(f"unknown {kind} '{eid}'") from None


def _unique_id(model: NetworkModel, kind: str, prefix: str) -> str:
    existing = {e.id for e in getattr(model, _KIND_ATTR[kind])}
    n = 1
    while f"{prefix}{n:03d}" in existing:
        n += 1
    return f"{prefix}{n:03d}"


def _select(items: Sequence[Any], model: NetworkModel, target: Any, kind: str) -> List[Any]:
    if target in (None, "all", "*"):
        return list(items)
    if isinstance(target, str):
        return [_get(model, kind, target)]
    if isinstance(target, (list, tuple, set)):
        return [_get(model, kind, t) for t in target]
    if isinstance(target, dict):
        out = []
        sub_buses = None
        if "substation_id" in target:
            sub_buses = {b.id for b in model.buses if b.substation_id == target["substation_id"]}
        for it in items:
            ok = True
            if "feeder_id" in target:
                ok &= getattr(it, "feeder_id", None) == target["feeder_id"]
            if "bus" in target:
                ok &= getattr(it, "bus", None) == target["bus"]
            if "category" in target:
                ok &= getattr(it, "category", None) == target["category"]
            if sub_buses is not None:
                ok &= getattr(it, "bus", None) in sub_buses
            if "ids" in target:
                ok &= it.id in set(target["ids"])
            if ok:
                out.append(it)
        return out
    raise WhatIfError(f"unsupported target {target!r}")


def _conductor(spec: Dict[str, Any]) -> Dict[str, float]:
    if spec.get("conductor"):
        c = CONDUCTORS.get(spec["conductor"])
        if c is None:
            raise WhatIfError(f"unknown conductor '{spec['conductor']}' (known: {sorted(CONDUCTORS)})")
        return {"r": c["r"], "x": c["x"], "c": c["c"], "imax": c["imax"], "name": spec["conductor"]}
    try:
        return {"r": float(spec["r_ohm_per_km"]), "x": float(spec["x_ohm_per_km"]), "c": float(spec.get("c_nf_per_km", 0.0)),
                "imax": float(spec["max_i_ka"]), "name": spec.get("conductor_name")}
    except KeyError as e:
        raise WhatIfError(f"conductor data missing: {e}") from None


def apply_modifications(model: NetworkModel, mods: Iterable[Dict[str, Any]]) -> WhatIfOutcome:
    m = model.copy()
    out = WhatIfOutcome(model=m)
    m.name = f"{model.name} [what-if]"
    prop: Dict[str, List[str]] = {}

    def mark(kind: str, eid: str):
        prop.setdefault(kind, []).append(eid)

    def log(op: str, kind: str, eid: str, before: Any, after: Any, proposed: bool = False, **extra: Any):
        out.diff.append({"op": op, "kind": kind, "id": eid, "before": before, "after": after, "proposed": proposed, **extra})

    for raw in mods:
        mod = dict(raw)
        op = mod.get("op")
        if op == "scale_load":
            f = float(mod["factor"])
            if f < 0:
                raise WhatIfError("scale factor must be >= 0")
            for l in _select(m.loads, m, mod.get("target", "all"), "load"):
                before = {"p_mw": l.p_mw, "q_mvar": l.q_mvar}
                l.p_mw *= f
                if mod.get("scale_q", True):
                    l.q_mvar *= f
                log(op, "load", l.id, before, {"p_mw": l.p_mw, "q_mvar": l.q_mvar})
        elif op == "set_load":
            l = _get(m, "load", mod["load"])
            before = {"p_mw": l.p_mw, "q_mvar": l.q_mvar}
            l.p_mw = float(mod["p_mw"])
            if "q_mvar" in mod:
                l.q_mvar = float(mod["q_mvar"])
            log(op, "load", l.id, before, {"p_mw": l.p_mw, "q_mvar": l.q_mvar})
        elif op == "add_load":
            _get(m, "bus", mod["bus"])
            lid = mod.get("id") or _unique_id(m, "load", "NEW-LD-")
            m.loads.append(Load(lid, mod["bus"], float(mod["p_mw"]), float(mod.get("q_mvar", 0.0)), category=mod.get("category"),
                                feeder_id=mod.get("feeder_id"), proposed=True))
            mark("load", lid)
            log(op, "load", lid, None, {"bus": mod["bus"], "p_mw": float(mod["p_mw"])}, True)
        elif op == "remove":
            kind, eid = mod["kind"], mod["id"]
            if kind not in _KIND_ATTR or kind == "bus":
                raise WhatIfError(f"cannot remove kind '{kind}'")
            e = _get(m, kind, eid)
            getattr(m, _KIND_ATTR[kind]).remove(e)
            log(op, kind, eid, {"removed": True}, None)
        elif op == "add_der":
            _get(m, "bus", mod["bus"])
            did = mod.get("id") or _unique_id(m, "der", "NEW-DER-")
            m.ders.append(Der(did, mod["bus"], float(mod["p_mw"]), float(mod.get("q_mvar", 0.0)), mod.get("kind", "solar"),
                              feeder_id=mod.get("feeder_id"), proposed=True))
            mark("der", did)
            log(op, "der", did, None, {"bus": mod["bus"], "p_mw": float(mod["p_mw"]), "kind": mod.get("kind", "solar")}, True)
        elif op == "scale_der":
            f = float(mod["factor"])
            for d in _select(m.ders, m, mod.get("target", "all"), "der"):
                before = {"p_mw": d.p_mw}
                d.p_mw *= f
                log(op, "der", d.id, before, {"p_mw": d.p_mw})
        elif op == "add_capacitor":
            _get(m, "bus", mod["bus"])
            q = float(mod["q_mvar"])
            if q <= 0:
                raise WhatIfError("capacitor q_mvar must be > 0")
            sid = mod.get("id") or _unique_id(m, "shunt", "NEW-CAP-")
            m.shunts.append(Shunt(sid, mod["bus"], q, int(mod.get("step", 1)), int(mod.get("max_step", 1)), proposed=True))
            mark("shunt", sid)
            log(op, "shunt", sid, None, {"bus": mod["bus"], "q_mvar": q}, True, capex_basis={"mvar": q})
        elif op == "set_shunt_step":
            s = _get(m, "shunt", mod["shunt"])
            step = int(mod["step"])
            if not 0 <= step <= s.max_step:
                raise WhatIfError(f"step {step} outside 0..{s.max_step}")
            log(op, "shunt", s.id, {"step": s.step}, {"step": step})
            s.step = step
        elif op == "set_tap":
            t = _get(m, "trafo", mod["trafo"])
            pos = int(mod["tap_pos"])
            if not t.tap_min <= pos <= t.tap_max:
                raise WhatIfError(f"tap {pos} outside [{t.tap_min}, {t.tap_max}] for transformer '{t.id}'")
            log(op, "trafo", t.id, {"tap_pos": t.tap_pos}, {"tap_pos": pos})
            t.tap_pos = pos
        elif op == "change_conductor":
            if "line" in mod:
                lines = [_get(m, "line", mod["line"])]
            elif "feeder_id" in mod:
                lines = [l for l in m.lines if l.feeder_id == mod["feeder_id"]]
                if not lines:
                    raise WhatIfError(f"no lines on feeder '{mod['feeder_id']}'")
            else:
                raise WhatIfError("change_conductor needs 'line' or 'feeder_id'")
            c = _conductor(mod)
            for l in lines:
                before = {"conductor": l.conductor, "r": l.r_ohm_per_km, "x": l.x_ohm_per_km, "max_i_ka": l.max_i_ka}
                l.r_ohm_per_km, l.x_ohm_per_km, l.c_nf_per_km, l.max_i_ka, l.conductor = c["r"], c["x"], c["c"], c["imax"], c["name"]
                l.r0_ohm_per_km, l.x0_ohm_per_km = 3 * c["r"], 3 * c["x"]
                log(op, "line", l.id, before, {"conductor": c["name"], "r": c["r"], "x": c["x"], "max_i_ka": c["imax"]},
                    length_km=l.length_km)
        elif op == "set_switch":
            s = _get(m, "switch", mod["switch"])
            closed = bool(mod["closed"])
            log(op, "switch", s.id, {"closed": s.closed}, {"closed": closed}, tie=s.normally_open)
            s.closed = closed
        elif op == "set_in_service":
            kind = mod["kind"]
            if kind not in _KIND_ATTR:
                raise WhatIfError(f"unknown kind '{kind}'")
            e = _get(m, kind, mod["id"])
            log(op, kind, e.id, {"in_service": e.in_service}, {"in_service": bool(mod["in_service"])})
            e.in_service = bool(mod["in_service"])
        elif op == "add_bus":
            bid = mod["id"]
            if any(b.id == bid for b in m.buses):
                raise WhatIfError(f"bus '{bid}' already exists")
            m.buses.append(Bus(bid, mod.get("name", bid), float(mod["vn_kv"]), mod.get("kind", "mv_bus"), proposed=True))
            mark("bus", bid)
            log(op, "bus", bid, None, {"vn_kv": float(mod["vn_kv"])}, True)
        elif op == "add_line":
            _get(m, "bus", mod["from_bus"]); _get(m, "bus", mod["to_bus"])
            c = _conductor(mod if ("r_ohm_per_km" in mod or "conductor" in mod) else {**mod, "conductor": "Dog"})
            lid = mod.get("id") or _unique_id(m, "line", "NEW-LN-")
            length = float(mod["length_km"])
            m.lines.append(Line(lid, mod["from_bus"], mod["to_bus"], length, c["r"], c["x"], c["c"], c["imax"],
                                feeder_id=mod.get("feeder_id"), conductor=c["name"], proposed=True,
                                r0_ohm_per_km=3 * c["r"], x0_ohm_per_km=3 * c["x"]))
            mark("line", lid)
            log(op, "line", lid, None, {"from_bus": mod["from_bus"], "to_bus": mod["to_bus"], "length_km": length,
                                        "conductor": c["name"]}, True, length_km=length)
        elif op == "add_dt":
            at = _get(m, "bus", mod["at_bus"])
            kva = float(mod["kva"])
            did = mod.get("id") or _unique_id(m, "trafo", "NEW-DT-")
            hv_bus = at.id
            if mod.get("line_length_km"):
                tap = f"BUS-{did}-TAP"
                m.buses.append(Bus(tap, tap, at.vn_kv, "tap", proposed=True, substation_id=at.substation_id))
                mark("bus", tap)
                c = _conductor({"conductor": mod.get("conductor", "Dog")})
                lid = f"LN-{did}"
                m.lines.append(Line(lid, at.id, tap, float(mod["line_length_km"]), c["r"], c["x"], c["c"], c["imax"],
                                    feeder_id=mod.get("feeder_id"), conductor=c["name"], proposed=True))
                mark("line", lid)
                log(op, "line", lid, None, {"from_bus": at.id, "to_bus": tap, "length_km": float(mod["line_length_km"])}, True,
                    length_km=float(mod["line_length_km"]))
                hv_bus = tap
            lv = f"BUS-{did}-LV"
            m.buses.append(Bus(lv, lv, 0.433, "lv_bus", proposed=True, substation_id=at.substation_id))
            mark("bus", lv)
            sn = kva / 1000.0
            vkr = 2.0 if kva <= 200 else (1.4 if kva <= 500 else 1.1)
            m.trafos.append(Trafo(did, hv_bus, lv, sn, at.vn_kv, 0.433, 4.5, vkr, pfe_kw=kva * 0.003, i0_percent=1.5, tap_pos=0,
                                  tap_min=-2, tap_max=2, tap_step_percent=2.5, kind="distribution", feeder_id=mod.get("feeder_id"),
                                  proposed=True, vector_group="Dyn", vk0_percent=4.5, vkr0_percent=vkr))
            mark("trafo", did)
            log(op, "trafo", did, None, {"hv_bus": hv_bus, "kva": kva}, True, capex_basis={"kva": kva})
            pf = float(mod.get("pf", 0.92))
            p = float(mod.get("load_kw", kva * 0.6)) / 1000.0
            q = p * math.tan(math.acos(pf))
            ld = f"LD-{did}"
            m.loads.append(Load(ld, lv, p, q, category=mod.get("category"), feeder_id=mod.get("feeder_id"), proposed=True))
            mark("load", ld)
            log(op, "load", ld, None, {"bus": lv, "p_mw": p}, True)
        elif op == "set_transformer_rating":
            t = _get(m, "trafo", mod["trafo"])
            before = {"sn_mva": t.sn_mva}
            t.sn_mva = float(mod["sn_mva"])
            log(op, "trafo", t.id, before, {"sn_mva": t.sn_mva}, capex_basis={"kva": t.sn_mva * 1000.0, "kind": t.kind})
        else:
            raise WhatIfError(f"unknown op '{op}'")
    out.proposed = prop
    issues = [i for i in m.validate() if i.level == "error"]
    for i in issues:
        out.warnings.append(f"[{i.code}] {i.message}")
    m.meta["whatif"] = {"proposed": prop, "n_changes": len(out.diff)}
    return out


def standard_sizes_above(current: float, kind: str = "distribution") -> List[float]:
    """Standard ratings (MVA) strictly above ``current``: DT 100 kVA ... 2.5 MVA, power transformers 3.15 ... 31.5 MVA."""
    sizes = [s / 1000.0 for s in DT_SIZES_KVA] + [1.6, 2.5] if kind == "distribution" else list(PT_SIZES_MVA) + [31.5]
    return [float(s) for s in sorted(sizes) if s > current + 1e-9]


def next_standard_size(current: float, kind: str = "distribution") -> Optional[float]:
    """Next larger standard rating (MVA), or None when already at the top of the range."""
    above = standard_sizes_above(current, kind)
    return above[0] if above else None
