"""Base-case voltages stay in band thanks to per-DT off-load taps + OLTC line-drop compensation, while physics and scenarios still work."""
from __future__ import annotations

import numpy as np

from app.network.grid import build_topology
from app.network.taps import STEPS, T_PEAK, measure
from app.physics.engine import Modifiers


def topo_base(rt):
    return build_topology(rt.grid, {sid: not rt.sw.get(sid, {}).get("normally_open", False) for sid in rt.grid.switch_ids})


def run_peak(rt, mods=None, t=T_PEAK):
    ts = t - 900.0 * np.arange(12, -1, -1)
    return rt.engine.compute(ts, rt.engine.new_state(7), topo_base(rt), mods or Modifiers.neutral(rt.grid), 900.0, warm=True, meter_t_idx=np.array([len(ts) - 1]))


def test_baseline_voltages_in_band_at_peak_and_night(rt):
    m = measure(rt.grid, rt.engine, topo_base(rt))
    pk, ng = m["peak"], m["night"]
    # evening peak: essentially no low-voltage locations (was 5 DTs / 151 meters below 0.95 pu without taps)
    assert pk["dt_low"] <= 3 and pk["meter_low"] <= 10 and pk["dt_high"] == 0 and pk["meter_high"] == 0, pk
    assert pk["meter_min"] >= 0.94 and pk["dt_min"] >= 0.95
    # night minimum load: only a handful of marginal high-voltage locations (taps are a peak/night compromise)
    assert ng["dt_high"] <= 5 and ng["meter_high"] <= 20 and ng["dt_low"] == 0 and ng["meter_low"] == 0, ng
    assert ng["meter_max"] < 1.08


def test_taps_are_realistic_and_correlate_with_position(rt):
    g = rt.grid
    assert set(np.unique(g.dt_tap)) <= set(STEPS) and (g.dt_tap != 0).sum() >= 30 and (g.dt_tap == 0).sum() >= 30
    head, tail = [], []
    for f in range(g.F):
        idx = np.where(g.dt_feeder == f)[0]
        head.append(g.dt_tap[idx[0]])
        tail.append(g.dt_tap[idx[-1]])
    assert np.mean(tail) > np.mean(head) + 0.5, "tail-end DTs need more boost than DTs near the substation"


def test_physical_correlations_survive(rt):
    g = rt.grid
    res = run_peak(rt)
    v_hv = res.blocks["distribution_transformer"]["v_hv_kv"][-1] / 11.0
    lower = sum(1 for f in range(g.F) if v_hv[np.where(g.dt_feeder == f)[0][-1]] < v_hv[np.where(g.dt_feeder == f)[0][0]])
    assert lower >= 0.9 * g.F, "primary voltage at the tail is still lower than at the head"
    heavy = Modifiers.neutral(g)
    heavy.meter_mult[:] = 1.4
    r2 = run_peak(rt, heavy)
    assert r2.blocks["smart_meter"]["v_pu"][0].mean() < res.blocks["smart_meter"]["v_pu"][0].mean() - 0.01, "voltage still falls with load"


def test_scenarios_still_push_voltages_out_of_band(rt):
    g = rt.grid
    base = run_peak(rt).blocks
    # low_voltage (substation, critical): upstream sag + OLTC blocked
    s = g.sub_idx["SS03"]
    mods = Modifiers.neutral(g)
    mods.grid_v_mult[0, s] = 0.86
    mods.oltc_blocked[0, g.ptr_sub == s] = True
    r = run_peak(rt, mods).blocks["distribution_transformer"]["v_pu"][-1]
    mine = g.dt_sub == s
    assert (r[mine] < 0.95).mean() > 0.5 and r[mine].mean() < base["distribution_transformer"]["v_pu"][-1][mine].mean() - 0.08
    # feeder_overload (critical 140 %) and sudden_load_increase (+90 %) on one feeder: its tail goes out of band / drops clearly
    f = g.fdr_idx["FDR-SS02-02"]
    idx = np.where(g.dt_feeder == f)[0]
    b_tail = base["distribution_transformer"]["v_pu"][-1][idx[-1]]
    m2 = Modifiers.neutral(g)
    m2.feeder_floor_pct[0, f] = 140.0
    t2 = run_peak(rt, m2).blocks["distribution_transformer"]["v_pu"][-1][idx[-1]]
    assert t2 < b_tail - 0.02
    m3 = Modifiers.neutral(g)
    m3.meter_mult[0, np.where(g.dt_feeder[g.m_dt] == f)[0]] *= 1.9
    t3 = run_peak(rt, m3).blocks["distribution_transformer"]["v_pu"][-1][idx]
    assert t3.min() < b_tail - 0.03 and (t3 < 0.95).any(), "a severe load surge pushes the feeder out of the 0.95 band"
