"""Physics: electrical consistency & correlations (no random independent values). Uses the engine directly with the seeded network."""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pytest

from app.physics.engine import Modifiers

SQRT3 = math.sqrt(3.0)


def _epoch(h_ist: float, day: dt.date = dt.date(2026, 3, 4)) -> float:
    """Epoch of a given IST wall-clock hour on a (weekday, mild-season) date."""
    base = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    return (base + dt.timedelta(hours=h_ist)).timestamp()


@pytest.fixture(scope="module")
def eng(rt):
    return rt.engine, rt.grid


def run(rt, eng_g, hours, mods=None, topo=None, state=None, warm=True, dt_s=900.0, meters=True):
    eng, g = eng_g
    t = np.array([_epoch(h) for h in hours])
    st = state or eng.new_state(11)
    mods = mods or Modifiers.neutral(g)
    topo = topo or rt.switching.topo()
    return eng.compute(t, st, topo, mods, dt_s, warm=warm, meter_t_idx=np.arange(len(t)) if meters else np.array([], dtype=int))


def test_flow_relations_hold_exactly(rt, eng):
    """I = S/(√3·V), S = √(P²+Q²), pf = |P|/S for DT, feeder, PTR and meters — computed from the reported values."""
    res = run(rt, eng, [20.5])
    for atype, vkey in (("distribution_transformer", "v_ll_kv"), ("feeder", "v_ll_kv"), ("power_transformer", "v_ll_kv"), ("smart_meter", "v_ll_kv")):
        b = res.blocks[atype]
        s = np.hypot(b["p_kw"][0], b["q_kvar"][0])
        np.testing.assert_allclose(b["s_kva"][0], s, rtol=1e-9, atol=1e-6, err_msg=atype)
        v = b[vkey][0]
        ok = v > 0.05
        np.testing.assert_allclose(b["i_avg_a"][0][ok], b["s_kva"][0][ok] / (SQRT3 * v[ok]), rtol=1e-6, err_msg=atype)
        np.testing.assert_allclose(b["pf"][0][ok & (s > 1)], (np.abs(b["p_kw"][0]) / np.maximum(s, 1e-9))[ok & (s > 1)], rtol=1e-6, err_msg=atype)
    # per-phase currents average to the reported mean current
    f = res.blocks["feeder"]
    np.testing.assert_allclose((f["i_r"][0] + f["i_y"][0] + f["i_b"][0]) / 3, f["i_avg_a"][0], rtol=1e-6)


def test_bottom_up_energy_chain(rt, eng):
    """meters -> DT -> feeder -> substation: each level carries the level below plus positive losses."""
    res = run(rt, eng, [20.5])
    g = rt.grid
    p_meter_phys = res.extra["p_demand_kw"][0]
    dt_p = res.blocks["distribution_transformer"]["p_kw"][0].sum()
    f_p = res.blocks["feeder"]["p_kw"][0].sum()
    ploss = res.blocks["feeder"]["loss_kw"][0].sum()
    assert dt_p > 0.9 * p_meter_phys                      # voltage-dependent loads are slightly relieved by sub-nominal voltage, never magically larger
    assert f_p > dt_p                                      # feeder head carries DT demand + line + DT losses
    assert 0.5 < ploss / f_p * 100 < 9.0                   # technical loss plausible for 11 kV radial feeders
    sub = res.blocks["substation"]["p_kw"][0].sum()
    bess = res.extra["p_bess_kw"][0]
    assert sub == pytest.approx(f_p - bess, rel=0.03)      # substation = feeders − BESS discharge + transformer losses (≈ +1-2 %)
    assert (res.blocks["feeder"]["loss_kw"][0] >= 0).all()


def test_voltage_falls_with_load(rt, eng):
    """Heavier load ⇒ lower tail-end voltage (same OLTC/grid conditions)."""
    g = rt.grid
    lo = Modifiers.neutral(g)
    lo.meter_mult[:] = 0.5
    hi = Modifiers.neutral(g)
    hi.meter_mult[:] = 1.5
    r_lo = run(rt, eng, [20.5], mods=lo)
    r_hi = run(rt, eng, [20.5], mods=hi)
    vmin_lo = r_lo.blocks["feeder"]["v_min_pu"][0]
    vmin_hi = r_hi.blocks["feeder"]["v_min_pu"][0]
    assert (vmin_hi < vmin_lo).mean() > 0.95
    assert (vmin_lo - vmin_hi).mean() > 0.02
    dt_lo = r_lo.blocks["distribution_transformer"]["v_pu"][0]
    dt_hi = r_hi.blocks["distribution_transformer"]["v_pu"][0]
    assert dt_hi.mean() < dt_lo.mean() - 0.02
    assert r_hi.blocks["feeder"]["i_avg_a"][0].sum() > 2.5 * r_lo.blocks["feeder"]["i_avg_a"][0].sum()   # current follows power


def test_voltage_profile_decreases_along_feeder(rt, eng):
    res = run(rt, eng, [20.5])
    g = rt.grid
    v = res.blocks["distribution_transformer"]["v_hv_kv"][0]
    drops = 0
    for f in range(g.F):
        idx = np.where(g.dt_feeder == f)[0]            # DT ids grow along the feeder
        seq = v[idx]
        drops += int(np.all(np.diff(seq) <= 1e-9))
    assert drops >= 0.9 * g.F, "primary voltage must be non-increasing from head to tail (no reverse flow in this case)"


def test_load_profiles_time_of_day(rt, eng):
    res = run(rt, eng, [3.5, 8.0, 14.0, 20.5], meters=False)
    p = res.blocks["substation"]["p_kw"].sum(axis=1)
    assert p[3] > 1.5 * p[0]                      # evening peak vs night trough
    assert p[3] == max(p)
    assert p[1] > p[0] and p[2] > p[0]
    # category shapes on meters (hourly)
    res = run(rt, eng, [3.0, 13.0, 20.5])
    g = rt.grid
    pm = res.blocks["smart_meter"]["p_kw"]
    com = pm[:, g.cat_members[1]].sum(axis=1)
    resid = pm[:, g.cat_members[0]].sum(axis=1)
    assert com[1] > 1.8 * com[0]                  # commercial: daytime >> night
    assert resid[2] > resid[1]                    # residential: evening peak > afternoon


def test_agri_irrigation_window_and_weekend_effect():
    from app.physics import profiles as pf
    h = np.array([2.0, 7.0, 15.0, 21.0])
    z = np.zeros(4, dtype=bool)
    day = pf.agricultural(h, z, np.full(4, 60.0), np.zeros(4, dtype=int))       # day-supply group: window 05:30–12:30
    night = pf.agricultural(h, z, np.full(4, 60.0), np.ones(4, dtype=int))      # night-supply group wraps midnight
    assert day[1] > 5 * day[0] and day[1] > 5 * day[3]
    assert night[3] > 5 * night[1] and night[0] > 5 * night[2]
    monsoon = pf.agricultural(np.array([7.0]), np.array([False]), np.array([215.0]), np.array([0]))
    assert monsoon[0] < 0.7 * day[1]                                           # seasonal pattern
    ind_day = pf.industrial(np.array([12.0, 2.0]), np.array([False, False]), np.zeros(2), np.array([2, 2]))
    assert ind_day[0] > 2 * ind_day[1]                                         # day-shift industry


def test_energy_registers_monotonic_and_integrate_power(rt, eng):
    hours = list(np.arange(10.0, 14.0, 0.25))
    res = run(rt, eng, hours)
    for atype in ("substation", "feeder", "distribution_transformer", "smart_meter", "power_transformer"):
        e = res.blocks[atype]["energy_kwh"]
        assert (np.diff(e, axis=0) >= -1e-9).all(), atype
    f = res.blocks["feeder"]
    inc = f["energy_kwh"][-1] - f["energy_kwh"][0]
    expect = (np.maximum(f["p_kw"][1:], 0) * 0.25).sum(axis=0)
    np.testing.assert_allclose(inc, expect, rtol=1e-6)                         # register = ∫ P dt in sim time


def test_thermal_response_to_loading(rt, eng):
    g = rt.grid
    d = 5
    mods = Modifiers.neutral(g).expand(24)
    mods.dt_floor_pct[:12, d] = 130.0                                          # 3 h overload (15-min steps)
    res = run(rt, eng, list(np.arange(12.0, 18.0, 0.25)), mods=mods, warm=False)   # cold start (45 °C) so the lag is visible
    temp = res.blocks["distribution_transformer"]["temp_c"][:, d]
    load = res.blocks["distribution_transformer"]["loading_pct"][:, d]
    assert load[:12].min() > 115 and load[14:].max() < 100   # 130 % floor at nominal V, relieved a little by the voltage-dependent load
    assert temp[11] > temp[0] + 10                                              # heats up under overload (first-order lag, not instant)
    assert temp[11] > temp[2]
    assert temp[-1] < temp[11] - 3                                              # cools after load returns to normal
    # never random: temperature is a smooth function of history
    assert np.abs(np.diff(temp)).max() < 6.0


def test_solar_zero_at_night_and_follows_irradiance(rt, eng):
    res = run(rt, eng, [0.5, 3.0, 12.0, 16.5, 19.5], meters=False)
    s = res.blocks["solar_pv"]
    assert s["p_kw"][0].sum() == 0 and s["p_kw"][1].sum() == 0 and s["irradiance_wm2"][1].max() == 0
    assert s["p_kw"][2].sum() > 100                                             # noon production
    assert s["p_kw"][2].sum() > s["p_kw"][3].sum() > s["p_kw"][4].sum()
    ratio = s["p_kw"][2] / np.maximum(s["irradiance_wm2"][2], 1e-9)
    assert (s["module_temp_c"][2] > s["ambient_temp_c"][2]).all()
    assert (ratio > 0).all() and (s["p_kw"][2] <= rt.grid.sol_rated * 1.02).all()
    # P follows the PV model exactly from the REPORTED irradiance and module temperature (independent of the random cloud draw)
    g = rt.grid
    expect = g.sol_rated * (s["irradiance_wm2"][2] / 1000.0) * (1.0 + g.sol_gamma * (s["module_temp_c"][2] - 25.0)) * g.sol_derate * g.sol_eff
    np.testing.assert_allclose(s["p_kw"][2], expect, rtol=0.02)


def test_solar_reverse_flow_possible_on_feeder_or_dt(rt, eng):
    """Midday surplus solar can drive net DT power negative (reverse flow)."""
    g = rt.grid
    mods = Modifiers.neutral(g)
    mods.meter_mult[:] = 0.25
    res = run(rt, eng, [12.5], mods=mods, meters=False)
    p = res.blocks["distribution_transformer"]["p_kw"][0]
    assert (p < 0).any(), "with light load and PV, at least one DT should export"


def test_frequency_correlates_with_demand_imbalance(rt, eng):
    g = rt.grid
    base = run(rt, eng, [20.5]).freq[0]
    up = Modifiers.neutral(g)
    up.meter_mult[:] = 1.12
    dn = Modifiers.neutral(g)
    dn.meter_mult[:] = 0.88
    f_hi_demand = np.mean([run(rt, eng, [20.5], mods=up).freq[0] for _ in range(1)])
    f_lo_demand = np.mean([run(rt, eng, [20.5], mods=dn).freq[0] for _ in range(1)])
    assert f_hi_demand < f_lo_demand                                            # demand above forecast -> frequency sags
    assert 49.6 < base < 50.4


def test_oltc_regulates_and_ldc(rt, eng):
    """11 kV bus voltage stays inside the OLTC deadband over a full day while taps move."""
    res = run(rt, eng, list(np.arange(0.0, 24.0, 0.25)), meters=False)
    v = res.blocks["power_transformer"]["v_pu"]
    tap = res.blocks["power_transformer"]["tap_pos"]
    assert 0.975 < v.min() and v.max() < 1.04
    assert tap.max() > tap.min()                                                # taps actually move with load
    assert np.abs(np.diff(tap, axis=0)).max() <= 4                              # rate-limited


def test_voltage_dependent_load_and_unbalance(rt, eng):
    res = run(rt, eng, [20.5])
    dt_b = res.blocks["distribution_transformer"]
    assert 1.0 < dt_b["i_unbalance_pct"][0].mean() < 12.0                       # realistic 2–8 % imbalance
    assert (dt_b["thd_i_pct"][0] > dt_b["thd_v_pct"][0]).all()
    iu = np.stack([dt_b["i_r"][0], dt_b["i_y"][0], dt_b["i_b"][0]])
    assert not np.allclose(iu[0], iu[1])


def test_tamper_creates_supply_vs_metered_gap(rt, eng):
    """Meters report physical demand × tamper factor ⇒ DT input energy exceeds Σ metered energy (loss analytics need this)."""
    g = rt.grid
    assert (g.m_tamper < 1.0).sum() > 40
    res = run(rt, eng, [20.5])
    metered = res.blocks["smart_meter"]["p_kw"][0].sum()
    physical = res.extra["p_demand_kw"][0]
    assert metered < 0.99 * physical, "tampered meters must under-register vs the physical load feeding the DT"
    assert metered > 0.9 * physical
