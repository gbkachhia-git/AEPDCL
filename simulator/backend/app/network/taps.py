"""Off-load tap selection for distribution transformers (what a planner does when commissioning a DT).

Without taps every 11/0.42 kV DT sees the full primary drop of its feeder, so tail-end DTs and meters sit at 0.90–0.95 pu at peak. A DT's off-load tap
(±5 % / ±2.5 % steps, here up to +10 %) is chosen once from the BASE-CASE load flow: the smallest tap that keeps the WORST METER of that DT ≥ `low` pu at
evening peak, limited so the DT does not exceed `high` pu at the night minimum (a compromise minimising the weighted violation when both cannot be met).
Physical correlations are preserved: the tail is still lower than the head, voltage still falls with load, and scenarios push voltages out of band.
IDs are untouched — the tap is just a DT attribute (`tap_pct`), applied in place by `python -m app.cli calibrate-taps`.
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from ..physics.engine import Modifiers, PhysicsEngine
from .catalog import default_sim_config
from .grid import Grid, build_topology

STEPS = [-5.0, -2.5, 0.0, 2.5, 5.0, 7.5, 10.0]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T_PEAK = dt.datetime(2026, 3, 4, 20, 30, tzinfo=IST).timestamp()     # mild-season weekday evening peak (the generator's sizing reference)
T_NIGHT = dt.datetime(2026, 3, 4, 3, 30, tzinfo=IST).timestamp()


def _run(eng: PhysicsEngine, g: Grid, topo, t_end: float) -> dict:
    ts = t_end - 900.0 * np.arange(12, -1, -1)                         # 3 h run-in so the OLTC has settled
    res = eng.compute(ts, eng.new_state(7), topo, Modifiers.neutral(g), 900.0, warm=True, meter_t_idx=np.array([len(ts) - 1]))
    dtb, mt = res.blocks["distribution_transformer"], res.blocks["smart_meter"]
    return {"dt_v": dtb["v_pu"][-1], "meter_v": mt["v_pu"][0], "meter_min": np.minimum.reduceat(mt["v_pu"][0], g.m_starts), "res": res}


def measure(g: Grid, eng: PhysicsEngine, topo=None, lo: float = 0.95, hi: float = 1.05) -> dict:
    """Counts of DT-secondary / meter voltages outside [lo, hi] at evening peak and at night (neutral base case)."""
    topo = topo or build_topology(g, {sid: True for sid in g.switch_ids if not sid.startswith("SW-TIE")})
    out = {}
    for name, t in (("peak", T_PEAK), ("night", T_NIGHT)):
        r = _run(eng, g, topo, t)
        out[name] = {"dt_low": int((r["dt_v"] < lo).sum()), "dt_high": int((r["dt_v"] > hi).sum()), "meter_low": int((r["meter_v"] < lo).sum()),
                     "meter_high": int((r["meter_v"] > hi).sum()), "dt_min": round(float(r["dt_v"].min()), 3), "dt_max": round(float(r["dt_v"].max()), 3),
                     "meter_min": round(float(r["meter_v"].min()), 3), "meter_max": round(float(r["meter_v"].max()), 3)}
    return out


def choose_taps(g: Grid, eng: PhysicsEngine, topo=None, low: float = 0.96, high: float = 1.045, iterations: int = 3) -> np.ndarray:
    topo = topo or build_topology(g, {sid: True for sid in g.switch_ids if not sid.startswith("SW-TIE")})
    tap = np.zeros(g.D)
    steps = np.array(STEPS)
    for _ in range(iterations):
        g.dt_tap = tap.copy()
        peak, night = _run(eng, g, topo, T_PEAK), _run(eng, g, topo, T_NIGHT)
        f = 1.0 + tap / 100.0
        v0_low, v0_high = peak["meter_min"] / f, night["dt_v"] / f          # tap-free voltages: worst meter at peak, DT at night
        sf = 1.0 + steps[None, :] / 100.0
        viol = np.maximum(low - v0_low[:, None] * sf, 0.0) * 1.0 + np.maximum(v0_high[:, None] * sf - high, 0.0) * 0.6
        tap = steps[np.argmin(viol + 1e-6 * np.arange(len(steps))[None, :], axis=1)]     # ties -> smaller tap
    g.dt_tap = tap.copy()
    return tap


def calibrate_taps(db: Session, low: float = 0.96, high: float = 1.045) -> dict:
    """Choose and STORE `tap_pct` on every DT of the network in `db` (attrs only; no ID/topology change). Returns a before/after report."""
    g = Grid.load(db)
    nrow = db.get(m.SimConfig, "sim_config")
    cfg = {**default_sim_config(), **(nrow.value if nrow else {})}
    eng = PhysicsEngine(g, cfg)
    topo = build_topology(g, {sid: True for sid in g.switch_ids if not sid.startswith("SW-TIE")})
    g.dt_tap = np.zeros(g.D)
    before = measure(g, eng, topo)
    tap = choose_taps(g, eng, topo, low, high)
    after = measure(g, eng, topo)
    by_id = {a.asset_id: a for a in db.execute(select(m.Asset).where(m.Asset.asset_type == "distribution_transformer")).scalars()}
    for i, did in enumerate(g.dt_ids):
        by_id[did].attrs = {**by_id[did].attrs, "tap_pct": float(tap[i])}
    db.commit()
    hist = {str(k): int((tap == k).sum()) for k in STEPS}
    return {"before": before, "after": after, "tap_histogram": hist}
