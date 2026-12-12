"""Energy-balance consistency (ANALYTICS findings):
 (1) meter/DT/feeder registers must integrate ZERO while there is no supply (and p=0, i=0, supply_ok=false);
 (2) DT INPUT energy = output (sum of meters, physical) + iron loss (whenever energised, ~V^2) + copper loss ~I^2 -- the loss model of the power flow.
Documented tolerances: DT loss within +-1 % of the modelled iron(~V^2, from the STORED v_pu)+copper(~S^2, from the stored s_kva) + 0.5 kWh per 24 h (stored 3-decimal rounding). The HV-side power is derived as measured LV power + modelled loss; with two INDEPENDENT 0.3 % noises the scatter would be 3*0.0042*P/(L*sqrt(96)) ~ +-12 % of the loss, which is why the model derives it. The former 12 % nameplate bound failed for DTs running at 0.92 pu (iron ~V^2);
sum(meters)/DT output in [0.90, 1.0] (the shortfall is the simulated meter tampering = commercial loss); feeder - sum(DT input) = line losses in [0, 5 %]."""
from __future__ import annotations

import datetime as dt

import numpy as np
from sqlalchemy import text

from app.db import get_engine
from app.physics.engine import Modifiers
from tests.conftest import API, KEY, tick, val
from tests.test_registers import fresh_history


def test_registers_idle_and_zero_power_during_stored_outages(rt):
    fresh_history(rt, days=3)                       # guaranteed incidents: feeder outage + transformer failure
    g = rt.grid
    qualifying = 0
    with get_engine().connect() as c:
        outs = c.execute(text("SELECT asset_id, start_ts, end_ts FROM outages WHERE state='restored' AND end_ts - start_ts >= interval '135 minutes' "
                              "ORDER BY start_ts LIMIT 6")).all()
        assert outs, "history must contain an outage longer than 2 h"
        for dt_id, t0, t1 in outs:
            d = g.dt_idx[dt_id]
            meters = [g.met_ids[i] for i in range(g.m_starts[d], g.m_starts[d] + g.m_counts[d])]
            rows = c.execute(text("SELECT asset_id, ts, p_kw, i_avg_a, energy_kwh, supply_ok FROM telemetry_history WHERE asset_id = ANY(:a) AND ts >= :t0 AND ts < :t1 "
                                  "ORDER BY asset_id, ts"), {"a": meters, "t0": t0, "t1": t1}).all()
            assert rows, "meter rows inside the outage window"
            by = {}
            for a, ts, p, i, e, ok in rows:
                assert p == 0 and i == 0 and ok is False, (a, ts, p, i, ok)
                by.setdefault(a, []).append(e)
            for a, es in by.items():
                if len(es) >= 2:
                    qualifying += 1
                    assert max(es) - min(es) == 0, f"{a}: meter register moved during the outage ({es})"
            drows = c.execute(text("SELECT ts, p_kw, p_input_kw, i_avg_a, energy_kwh, energy_input_kwh FROM telemetry_history WHERE asset_id=:a AND ts >= :t0 AND ts < :t1 "
                                   "ORDER BY ts"), {"a": dt_id, "t0": t0, "t1": t1}).all()
            assert len(drows) >= 8 and all(r[1] == 0 and r[2] == 0 and r[3] == 0 for r in drows), "DT reports zero power/current without supply"
            assert max(r[4] for r in drows) - min(r[4] for r in drows) == 0 and max(r[5] for r in drows) - min(r[5] for r in drows) == 0
    assert qualifying >= 5


def test_live_registers_idle_during_outage(client, rt):
    g = rt.grid
    f = "FDR-SS04-02"
    dts = [d for d in g.dt_ids if g.asset_meta[d][2] == f]
    meters = [g.met_ids[i] for d in dts for i in range(g.m_starts[g.dt_idx[d]], g.m_starts[g.dt_idx[d]] + g.m_counts[g.dt_idx[d]])]
    tick(rt, 2, meters=True)
    pre = {m: val(rt, m, "energy_kwh") for m in meters[:10]}
    r = client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "feeder_outage", "target_asset_id": f, "severity": "high", "params": {"fault_segment": 0}})
    assert r.status_code == 200
    tick(rt, 2, meters=True)                         # breaker trips, supply lost
    e1 = {m: val(rt, m, "energy_kwh") for m in meters}
    d1 = {d: (val(rt, d, "energy_kwh"), val(rt, d, "energy_input_kwh")) for d in dts}
    f1 = val(rt, f, "energy_kwh")
    tick(rt, 4, meters=True)
    for m in meters:
        assert val(rt, m, "supply_ok") is False and val(rt, m, "p_kw") == 0 and val(rt, m, "i_avg_a") == 0
        assert val(rt, m, "energy_kwh") == e1[m], f"{m} register moved without supply"
    for d in dts:
        assert (val(rt, d, "energy_kwh"), val(rt, d, "energy_input_kwh")) == d1[d] and val(rt, d, "p_input_kw") == 0 and val(rt, d, "loss_kw") == 0
    assert val(rt, f, "energy_kwh") == f1
    assert all(pre[m] <= e1[m] for m in pre), "registers did advance while energised"


def test_dt_energy_balance_24h_and_feeder_balance(rt):
    fresh_history(rt, days=3)
    g = rt.grid
    with get_engine().connect() as c:
        t1 = c.execute(text("SELECT date_trunc('hour', max(ts)) FROM telemetry_history")).scalar()
        t0 = t1 - dt.timedelta(hours=24)

        def snap(types, cols):
            return {(r[0], r[1]): r[2:] for r in c.execute(text(f"SELECT asset_id, ts, {cols} FROM telemetry_history WHERE asset_type = ANY(:t) AND ts IN (:a, :b)"),
                                                           {"t": types, "a": t0, "b": t1})}
        dt_s = snap(["distribution_transformer"], "energy_kwh, energy_input_kwh")
        mt_s = snap(["smart_meter"], "energy_kwh")
        f_s = snap(["feeder"], "energy_kwh")
        agg = {r[0]: (r[1], r[2], r[3]) for r in c.execute(text(
            "SELECT asset_id, count(*), sum(CASE WHEN p_input_kw > 0 THEN power(v_pu, 2) ELSE 0 END), sum(power(s_kva, 2)) FROM telemetry_history "
            "WHERE asset_type='distribution_transformer' AND ts > :a AND ts <= :b GROUP BY asset_id"), {"a": t0, "b": t1})}
    solar_dt = {int(d) for d in g.sol_dt}
    solar_f = {int(g.dt_feeder[d]) for d in g.sol_dt}
    checked, e_out_tot, e_met_tot, bad = 0, 0.0, 0.0, []
    f_in: dict[int, float] = {}
    for d, did in enumerate(g.dt_ids):
        if d in solar_dt or did not in agg or agg[did][0] < 96:
            continue
        (e0o, e0i), (e1o, e1i) = dt_s[(did, t0)], dt_s[(did, t1)]
        e_out, e_in = e1o - e0o, e1i - e0i
        n, v2_supplied, s2 = agg[did]              # v2_supplied = sum of V_pu^2 over the supplied 15-min rows
        rating = g.dt_rating[d]
        modelled = g.dt_pfe[d] * float(v2_supplied) * 0.25 + g.dt_pcu[d] * float(s2) / rating ** 2 * 0.25   # iron loss is ~V^2 (the physics' Pl)
        loss = e_in - e_out
        if abs(loss - modelled) > 0.01 * modelled + 0.5:
            bad.append((did, round(loss, 1), round(modelled, 1)))
        mets = [g.met_ids[i] for i in range(g.m_starts[d], g.m_starts[d] + g.m_counts[d])]
        e_met = sum(mt_s[(m, t1)][0] - mt_s[(m, t0)][0] for m in mets)
        assert e_met <= e_out * 1.01 + 1, (did, e_met, e_out)             # meters never exceed what the DT delivered
        e_out_tot += e_out
        e_met_tot += e_met
        f_in[int(g.dt_feeder[d])] = f_in.get(int(g.dt_feeder[d]), 0.0) + e_in
        checked += 1
    assert checked >= 150, checked
    assert not bad, f"DT loss != iron(V^2)+copper(I^2) (+-1 % +0.5 kWh): {bad[:6]}"
    assert 0.90 <= e_met_tot / e_out_tot <= 1.0, e_met_tot / e_out_tot        # shortfall = simulated tampering (commercial loss)
    nf = 0
    for f, e_in_sum in f_in.items():
        fid = g.fdr_ids[f]
        members = [d for d in range(g.D) if g.dt_feeder[d] == f]
        if f in solar_f or len(members) != 4 or any(g.dt_ids[d] not in agg or agg[g.dt_ids[d]][0] < 96 for d in members) or (fid, t0) not in f_s:
            continue
        e_f = f_s[(fid, t1)][0] - f_s[(fid, t0)][0]
        line = e_f - e_in_sum
        assert 0 <= line <= 0.05 * e_f, (fid, e_f, e_in_sum, line)           # feeder input - sum(DT input) = line losses (0-5 %)
        nf += 1
    assert nf >= 25, nf


def test_dt_loss_model_identity_in_engine(rt):
    """Input - output equals the modelled loss, and iron loss is always present while energised."""
    t = dt.datetime(2026, 3, 4, 20, 30, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30))).timestamp()
    g = rt.grid
    res = rt.engine.compute(np.array([t]), rt.engine.new_state(3), rt.switching.topo(), Modifiers.neutral(g), 900.0, warm=True, meter_t_idx=np.array([], dtype=int))
    b = res.blocks["distribution_transformer"]
    keep = np.ones(g.D, bool)
    keep[g.sol_dt] = False
    diff = (b["p_input_kw"][0] - b["p_kw"][0])[keep].sum()
    assert abs(diff - b["loss_kw"][0][keep].sum()) <= 0.05 * b["loss_kw"][0][keep].sum()
    assert (b["loss_kw"][0][keep] >= 0.75 * g.dt_pfe[keep]).all(), "no-load iron loss is always present while energised"
    assert (b["loss_kw"][0][keep] > g.dt_pfe[keep] * 1.3).mean() > 0.9, "copper loss adds on top at evening peak"
