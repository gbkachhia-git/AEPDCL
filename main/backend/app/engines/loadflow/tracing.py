"""
Source-wise power attribution ("who supplies which asset") by proportional flow sharing.

Given a solved load flow we build the directed active-power flow graph (branch sending end -> receiving end) and
solve, for every bus n and every source s (ext. grids and DER with P>0):

    inflow_n * f[n, s]  =  sum_{branches b into n} recv_b * f[from(b), s]  +  gen_s(n)

where f[n, s] is the fraction of the power arriving at bus n that originates from source s.  Then

    load served to load L at bus n from s  = P_L * f[n, s]
    loss in branch b attributed to s       = (send_b - recv_b) * f[from(b), s]

so that   generation_s = served_load_s + attributed_losses_s   (up to solver tolerance).
The linear system is solved with numpy (works for radial networks and meshed flow patterns alike).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import numpy as np

EPS = 1e-9


def _share_list(names: Sequence[str], values: np.ndarray, total: float, min_share_pct: float = 0.01) -> List[Dict[str, Any]]:
    out = []
    for nme, v in zip(names, values):
        if total <= EPS:
            continue
        pct = 100.0 * float(v) / total
        if abs(pct) >= min_share_pct:
            out.append({"source": nme, "p_mw": float(v), "share_pct": pct})
    out.sort(key=lambda d: -abs(d["p_mw"]))
    return out


def trace_sources(
    buses: Sequence[str],
    branches: Sequence[Dict[str, Any]],
    loads: Sequence[Dict[str, Any]],
    sources: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    buses     : energised bus ids
    branches  : {id, kind, from_bus, to_bus, p_from_mw, p_to_mw, asset_id}   (pandapower convention: power ENTERING each end)
    loads     : {id, asset_id, bus, p_mw}   served active power (>0 consumption)
    sources   : {id, kind, bus, p_mw}       generation (>0 injects).  Entries with p_mw <= 0 are ignored here.
    """
    src = [s for s in sources if s["p_mw"] > EPS and s["bus"] in set(buses)]
    names = [s["id"] for s in src]
    n = len(buses)
    ns = len(src)
    if n == 0 or ns == 0:
        return {"load_attribution": [], "branch_attribution": [], "bus_source_shares": {}, "per_source": []}
    bidx = {b: i for i, b in enumerate(buses)}

    # ---- directed flows
    dbr: List[Dict[str, Any]] = []
    for br in branches:
        pf, pt = br.get("p_from_mw"), br.get("p_to_mw")
        if pf is None or pt is None:
            continue
        if br["from_bus"] not in bidx or br["to_bus"] not in bidx:
            continue
        if pf >= 0:
            dbr.append({**br, "src": br["from_bus"], "dst": br["to_bus"], "send": pf, "recv": -pt})
        else:
            dbr.append({**br, "src": br["to_bus"], "dst": br["from_bus"], "send": pt, "recv": -pf})

    inflow = np.zeros(n)
    G = np.zeros((n, ns))
    for j, s in enumerate(src):
        G[bidx[s["bus"]], j] += s["p_mw"]
        inflow[bidx[s["bus"]]] += s["p_mw"]
    for b in dbr:
        inflow[bidx[b["dst"]]] += max(b["recv"], 0.0)

    A = np.zeros((n, n))
    for i in range(n):
        A[i, i] = inflow[i] if inflow[i] > EPS else 1.0
    for b in dbr:
        if b["recv"] > 0 and inflow[bidx[b["dst"]]] > EPS:
            A[bidx[b["dst"]], bidx[b["src"]]] -= b["recv"]
    rhs = G.copy()
    rhs[inflow <= EPS, :] = 0.0
    try:
        F = np.linalg.solve(A, rhs)
    except np.linalg.LinAlgError:
        F = np.linalg.lstsq(A, rhs, rcond=None)[0]
    F = np.clip(F, 0.0, 1.0)

    # ---- load attribution
    load_attr: List[Dict[str, Any]] = []
    served_by_src = np.zeros(ns)
    for ld in loads:
        i = bidx.get(ld["bus"])
        if i is None:
            continue
        p = float(ld["p_mw"])
        contrib = F[i, :] * p
        served_by_src += contrib
        load_attr.append({
            "load": ld["id"], "asset_id": ld.get("asset_id"), "bus": ld["bus"], "p_mw": p,
            "sources": _share_list(names, contrib, p),
        })

    # ---- branch attribution & loss allocation
    loss_by_src = np.zeros(ns)
    branch_attr: List[Dict[str, Any]] = []
    for b in dbr:
        f_from = F[bidx[b["src"]], :]
        loss = max(b["send"] - b["recv"], 0.0)
        loss_by_src += loss * f_from
        branch_attr.append({
            "branch": b["id"], "kind": b["kind"], "asset_id": b.get("asset_id"),
            "from_bus": b["src"], "to_bus": b["dst"], "p_mw": float(b["send"]),
            "sources": _share_list(names, f_from * b["send"], b["send"]),
        })

    bus_shares = {}
    for b, i in bidx.items():
        if inflow[i] > EPS:
            row = [{"source": nm, "share_pct": float(100.0 * F[i, j])} for j, nm in enumerate(names) if F[i, j] * 100.0 >= 0.01]
            row.sort(key=lambda d: -d["share_pct"])
            bus_shares[b] = row

    per_source = []
    for j, s in enumerate(src):
        per_source.append({
            "source": s["id"], "kind": s["kind"], "generation_mw": float(s["p_mw"]),
            "served_load_mw": float(served_by_src[j]), "attributed_loss_mw": float(loss_by_src[j]),
            "residual_mw": float(s["p_mw"] - served_by_src[j] - loss_by_src[j]),
        })
    return {"load_attribution": load_attr, "branch_attribution": branch_attr, "bus_source_shares": bus_shares,
            "per_source": per_source}
