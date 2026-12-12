"""Regression for the restoration-voltage defect (docs/04 §12 MISMATCH #2).

Root causes that were fixed: (1) SW-TIE-025 was a 37.7 km "tie" (R = 20 Ω) — ties are now capped at 6.5 km and re-planned so that every
restoration path is realistic; (2) the radial sweep did not converge for stressed feeders and silently returned an arbitrary iterate —
it now iterates to a tolerance, carries voltages between passes and treats very-low-voltage load as constant impedance.
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pytest

from app.network.grid import build_topology
from app.physics.engine import Modifiers
from tests.conftest import API, KEY, tick, val

SQRT3 = math.sqrt(3.0)
T_EVENING = dt.datetime(2026, 11, 11, 21, 0, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30))).timestamp()


def tie_of(client, fdr):
    paths = client.get(f"{API}/switching/alternate-paths?feeder_id={fdr}", headers=KEY).json()["paths"]
    assert paths, f"{fdr} has no alternate path"
    return min(paths, key=lambda p: -p["spare_capacity_kva"])


def baseline_closed(rt):
    return {sid: not rt.sw.get(sid, {}).get("normally_open", False) for sid in rt.grid.switch_ids}


def compute(rt, topo, mods=None, max_outer=None):
    eng = rt.engine
    old = eng.max_outer
    if max_outer:
        eng.max_outer = max_outer
    try:
        return eng.compute(np.array([T_EVENING]), eng.new_state(5), topo, mods or Modifiers.neutral(rt.grid), 900.0, warm=True,
                           meter_t_idx=np.array([], dtype=int))
    finally:
        eng.max_outer = old


def series_drop_bounds(rt, topo, res, far_dt):
    """Independent bounds on the head→far_dt voltage drop (pu of 11 kV) from conductor R/X, length and flow.

    drop_seg ≈ (R·P + X·Q)/V  with P,Q = reported flow downstream of the segment:
      * LOWER bound: P,Q = reported DT loads (no losses) at V = 11 kV (current can only be larger at lower voltage);
      * UPPER bound: P,Q inflated for DT/line losses, V = lowest voltage seen on the path (current can only be smaller at higher voltage).
    """
    g = rt.grid
    b = res.blocks["distribution_transformer"]
    p, q = b["p_kw"][0] * 1000.0, b["q_kvar"][0] * 1000.0        # W, var at DT LV terminals
    vpu = b["v_hv_kv"][0] / 11.0
    children: dict[int, list[int]] = {}
    for d in topo.order:
        children.setdefault(int(topo.par[d]), []).append(d)

    def subtree(d):
        out, stack = [], [d]
        while stack:
            x = stack.pop()
            out.append(x)
            stack.extend(children.get(x, []))
        return out

    path = []
    d = far_dt
    while d >= 0:
        path.append(d)
        d = int(topo.par[d])
    lo = hi = 0.0
    v_min = min(vpu[x] for x in path)
    for d in path:
        sub = subtree(d)
        P, Q = p[sub].sum(), q[sub].sum()
        R, X = topo.seg_r[d], topo.seg_x[d]
        # ΔV_LL = (R·P + X·Q)/V_LL ; expressed in pu of 11 kV:  /(11 000 · V_LL)
        lo += (R * P + X * Q) / (11000.0 * 11000.0)
        hi += (R * P * 1.07 + X * Q * 1.40) / (11000.0 * 11000.0 * v_min)
    return lo, hi, path, v_min


@pytest.mark.parametrize("fdr", ["FDR-SS01-01", "FDR-SS01-02", "FDR-SS03-01"])
def test_restore_via_tie_is_physically_plausible(client, rt, fdr):
    g = rt.grid
    path = tie_of(client, fdr)
    tie, nb = path["tie_switch_id"], path["neighbour_feeder_id"]
    closed = baseline_closed(rt)
    base = compute(rt, build_topology(g, closed))
    closed[g.fdr_cb[g.fdr_idx[fdr]]] = False
    closed[tie] = True
    topo = build_topology(g, closed)
    res = compute(rt, topo)
    assert res.extra["solver"]["converged"], res.extra["solver"]

    dts = [d for d in range(g.D) if g.dt_feeder[d] == g.fdr_idx[fdr]]
    assert all(topo.energized[d] for d in dts), "all DTs of the outaged feeder are back-fed"
    assert {g.fdr_ids[int(topo.src[d])] for d in dts} == {nb}
    b, bb = res.blocks["distribution_transformer"], base.blocks["distribution_transformer"]
    v_hv = b["v_hv_kv"][0] / 11.0
    v_lv = b["v_pu"][0]
    # (1) low-but-plausible voltages, not a collapse (was ≈ 0.587 pu)
    assert v_hv[dts].min() > 0.88 and v_hv[dts].max() < 1.02, v_hv[dts]
    assert v_lv[dts].min() > 0.86, v_lv[dts]
    assert v_hv[dts].min() < 0.995, "back-feeding over the tie must cost some voltage"
    fh, bf = res.blocks["feeder"], base.blocks["feeder"]
    nbi = g.fdr_idx[nb]
    assert 0.88 < fh["v_min_pu"][0][nbi] < 1.0
    # (2) neighbour current / loading rises by the transferred load:  ΔI ≈ S_restored / (√3·V)
    s_restored = float(b["s_kva"][0][dts].sum()) * 1.03                      # + ≈3 % DT/line losses on the way
    v_head = fh["v_ll_kv"][0][nbi]
    d_i_expected = s_restored / (SQRT3 * v_head)
    d_i_actual = float(fh["i_avg_a"][0][nbi] - bf["i_avg_a"][0][nbi])
    assert d_i_actual == pytest.approx(d_i_expected, rel=0.15), (d_i_actual, d_i_expected)
    d_load_expected = d_i_expected / g.fdr_rated_a[nbi] * 100.0
    assert fh["loading_pct"][0][nbi] - bf["loading_pct"][0][nbi] == pytest.approx(d_load_expected, rel=0.2)
    # the dead feeder itself reads zero (breaker open) while its DTs are supplied by the neighbour
    assert fh["p_kw"][0][g.fdr_idx[fdr]] == 0 and fh["v_ll_kv"][0][g.fdr_idx[fdr]] == 0
    # (3) independent series-impedance bounds (R/X, length, flow) bracket the solver's far-end voltage
    far = max(dts, key=lambda d: sum(topo.seg_len[x] for x in _path(topo, d)))        # electrically farthest restored DT
    lo, hi, _p, _vmin = series_drop_bounds(rt, topo, res, far)
    v_head_pu = fh["v_pu"][0][nbi]
    drop_actual = v_head_pu - v_hv[far]
    assert drop_actual >= lo - 0.01, f"solver drop {drop_actual:.4f} below the physical minimum {lo:.4f}"
    assert drop_actual <= hi + 0.01, f"solver drop {drop_actual:.4f} above the physical maximum {hi:.4f}"


def _path(topo, d):
    out = []
    while d >= 0:
        out.append(d)
        d = int(topo.par[d])
    return out


def test_live_restoration_through_api_matches(client, rt):
    """D3 flow on the live runtime: open breaker, close the tie → restored DT voltages plausible, neighbour loaded."""
    fdr = "FDR-SS01-01"
    path = tie_of(client, fdr)
    tie, nb = path["tie_switch_id"], path["neighbour_feeder_id"]
    tick(rt, 3)
    dts = [d for d in rt.grid.dt_ids if rt.grid.asset_meta[d][2] == fdr]
    nb_before = val(rt, nb, "loading_pct")
    assert client.post(f"{API}/switching/command", headers=KEY, json={"asset_id": "CB-SS01-01", "action": "open", "requested_by": "pytest"}).json()["status"] == "executed"
    r = client.post(f"{API}/switching/command", headers=KEY, json={"asset_id": tie, "action": "close", "requested_by": "pytest"}).json()
    assert r["status"] == "executed" and sorted(r["restored_assets"]) == sorted(dts)
    tick(rt, 4)
    for d in dts:
        assert 0.88 < val(rt, d, "v_hv_kv") / 11.0 < 1.02, (d, val(rt, d, "v_hv_kv"))
        assert val(rt, d, "v_pu") > 0.86 and val(rt, d, "loading_pct") > 10
    assert val(rt, nb, "loading_pct") > nb_before + 20
    assert val(rt, nb, "v_min_pu") > 0.88
    # stable (not drifting) a few seconds later
    v1 = val(rt, dts[0], "v_hv_kv")
    tick(rt, 3)
    assert abs(val(rt, dts[0], "v_hv_kv") - v1) / 11.0 < 0.02          # one OLTC tap step is 1.25 %


@pytest.mark.parametrize("r_mult,floor_pct", [(6.5, 0.0), (1.0, 140.0), (3.0, 110.0)])
def test_solver_converges_and_is_budget_independent_under_stress(rt, r_mult, floor_pct):
    """Severe-but-realistic stress (scenario presets: conductor R ×6.5, 140 % feeder overload, combinations) must converge to a unique answer —
    a larger iteration budget must not change it (the old solver diverged / returned an arbitrary iterate)."""
    g = rt.grid
    f = g.fdr_idx["FDR-SS02-02"]
    rmult = np.ones(g.D)
    rmult[g.dt_feeder == f] = r_mult
    topo = build_topology(g, baseline_closed(rt), r_mult=rmult)
    mods = Modifiers.neutral(g)
    mods.feeder_floor_pct[0, f] = floor_pct
    a = compute(rt, topo, mods, max_outer=40)
    b = compute(rt, topo, mods, max_outer=150)
    assert a.extra["solver"]["converged"] and b.extra["solver"]["converged"], (a.extra["solver"], b.extra["solver"])
    va = a.blocks["distribution_transformer"]["v_hv_kv"][0]
    vb = b.blocks["distribution_transformer"]["v_hv_kv"][0]
    np.testing.assert_allclose(va, vb, atol=2e-3)
    idx = np.where(g.dt_feeder == f)[0]
    assert np.all(np.diff(va[idx]) <= 1e-9), "monotonic voltage profile along the feeder"
    assert a.blocks["feeder"]["i_avg_a"][0][f] > 0 and np.all(np.isfinite(va))


def test_beyond_voltage_collapse_stays_bounded_and_flagged(rt):
    """Absurd stress (R ×12 AND 140 % load) has no valid operating point: results must stay finite/bounded and be flagged, never garbage."""
    g = rt.grid
    f = g.fdr_idx["FDR-SS02-02"]
    rmult = np.ones(g.D)
    rmult[g.dt_feeder == f] = 12.0
    topo = build_topology(g, baseline_closed(rt), r_mult=rmult)
    mods = Modifiers.neutral(g)
    mods.feeder_floor_pct[0, f] = 140.0
    r = compute(rt, topo, mods)
    v = r.blocks["distribution_transformer"]["v_hv_kv"][0] / 11.0
    assert np.all(np.isfinite(v)) and v.max() < 1.35 and v.min() >= 0.0
    for blk in ("feeder", "distribution_transformer", "power_transformer", "substation"):
        for k, arr in r.blocks[blk].items():
            if not k.startswith("_"):
                assert np.all(np.isfinite(arr)), (blk, k)
    assert r.blocks["feeder"]["i_avg_a"][0][f] < 6 * g.fdr_rated_a[f]


def test_normal_operation_converges_fast(rt):
    res = compute(rt, build_topology(rt.grid, baseline_closed(rt)))
    s = res.extra["solver"]
    assert s["converged"] and s["outer_iterations"] <= 8, s


# ------------------------------------------------------------------------------------------------ tie planning
def test_default_ties_are_realistic(client, rt):
    ties = client.get(f"{API}/switching/switches?type=switch&limit=2000", headers=KEY).json()["items"]
    ties = [t for t in ties if t["asset_id"].startswith("SW-TIE")]
    assert len(ties) == 25
    lengths, feeders = [], set()
    for t in ties:
        a = client.get(f"{API}/network/assets/{t['asset_id']}", headers=KEY).json()
        lengths.append(a["attrs"]["length_km"])
        feeders.update((a["attrs"]["feeder_a"], a["attrs"]["feeder_b"]))
        assert a["attrs"]["feeder_a"] != a["attrs"]["feeder_b"]
    assert max(lengths) <= 5.0, f"tie longer than the cap: {max(lengths)}"
    assert len(feeders) >= 45 and "FDR-SS01-01" in feeders, "(almost) every feeder has an alternate source, including the default demo feeder"


def test_retie_is_noop_on_good_network_and_repairs_a_bad_one():
    """`retie_network` removes over-long ties, keeps good ones (same IDs), adds realistic replacements with NEW ids, never touches other data."""
    from sqlalchemy import create_engine, select, text
    from sqlalchemy.orm import sessionmaker
    from app import db, models as m
    from app.network.generator import build_network, persist_network
    from app.network.ties import retie_network
    url = "postgresql+psycopg://postgres@127.0.0.1:55432/discom_sim_test_retie"
    db.drop_database(url)
    db.ensure_database_exists(url)
    eng = create_engine(url)
    m.Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng, expire_on_commit=False)
    try:
        with S() as s:
            persist_network(s, build_network({"seed": 20261111}))
            n_assets = s.execute(text("SELECT count(*) FROM assets")).scalar()
            noop = retie_network(s)
            assert noop["removed"] == [] and noop["added"] == [] and len(noop["kept"]) == 25
            # make SW-TIE-007 pathological (37.7 km) as the legacy generator produced
            s.execute(text("UPDATE connections SET length_km = 37.7 WHERE via_switch_id = 'SW-TIE-007'"))
            s.commit()
            r = retie_network(s)
            assert [x["asset_id"] for x in r["removed"]] == ["SW-TIE-007"] and r["removed"][0]["length_km"] == 37.7
            assert len(r["added"]) == 1 and r["added"][0]["asset_id"] == "SW-TIE-026", "new ID — never re-use an old one"
            lens = [c for (c,) in s.execute(text("SELECT length_km FROM connections WHERE conn_type='tie'"))]
            assert len(lens) == 25 and max(lens) <= 5.0
            ids = [a for (a,) in s.execute(text("SELECT asset_id FROM assets WHERE asset_id LIKE 'SW-TIE-%'"))]
            sw = [a for (a,) in s.execute(text("SELECT asset_id FROM switch_state WHERE asset_id LIKE 'SW-TIE-%'"))]
            assert sorted(ids) == sorted(sw) and len(ids) == 25 and "SW-TIE-007" not in ids
            assert s.execute(text("SELECT count(*) FROM assets")).scalar() == n_assets, "only the tie switches changed"
    finally:
        eng.dispose()
        db.drop_database(url)


PARTNER_LOADING_LIMIT_PCT = 160.0   # documented limit: back-feeding must not push a partner beyond 160 % of its rated current at evening peak


def test_every_tie_restores_with_plausible_voltages_and_bounded_partner_loading(client, rt):
    """For EVERY feeder that has a tie (both directions of every tie): back-feed it through the tie with its breaker open and check, at evening peak,
    that the solver converges, all its DTs are energised, voltages respect the independent series-impedance bound and a floor, and the partner feeder is not
    pushed beyond the documented loading limit (above 100 % it is simply an overload the operator is told about via alternate-paths `would_overload`)."""
    g = rt.grid
    ties = [t for t in client.get(f"{API}/switching/switches?type=switch&limit=2000", headers=KEY).json()["items"] if t["asset_id"].startswith("SW-TIE")]
    assert len(ties) == 25
    base = compute(rt, build_topology(g, baseline_closed(rt)))
    covered, problems, overloads, worst_v = set(), [], [], 1.0
    for t in ties:
        at = client.get(f"{API}/network/assets/{t['asset_id']}", headers=KEY).json()["attrs"]
        assert at["length_km"] <= 5.0
        for fdr, partner in ((at["feeder_a"], at["feeder_b"]), (at["feeder_b"], at["feeder_a"])):
            closed = baseline_closed(rt)
            closed[g.fdr_cb[g.fdr_idx[fdr]]] = False
            closed[t["asset_id"]] = True
            topo = build_topology(g, closed)
            res = compute(rt, topo)
            dts = [d for d in range(g.D) if g.dt_feeder[d] == g.fdr_idx[fdr]]
            tag = f"{fdr} via {t['asset_id']} from {partner}"
            if not res.extra["solver"]["converged"]:
                problems.append(f"{tag}: not converged")
            if not all(topo.energized[d] for d in dts):
                problems.append(f"{tag}: not all DTs energised")
                continue
            covered.add(fdr)
            b_ = res.blocks["distribution_transformer"]
            v = b_["v_hv_kv"][0] / 11.0
            worst_v = min(worst_v, float(v[dts].min()))
            if v[dts].min() < 0.80:   # documented floor; < 0.95 is a voltage violation the operator is warned about
                problems.append(f"{tag}: min DT voltage {v[dts].min():.3f} pu")
            far = max(dts, key=lambda d: sum(topo.seg_len[x] for x in _path(topo, d)))
            _lo, hi, _p, _vm = series_drop_bounds(rt, topo, res, far)
            head_pu = float(res.blocks["feeder"]["v_pu"][0][g.fdr_idx[g.fdr_ids[int(topo.src[far])]]])
            if head_pu - v[far] > hi + 0.01:
                problems.append(f"{tag}: far-end drop {head_pu - v[far]:.3f} exceeds physical bound {hi:.3f}")
            pl = float(res.blocks["feeder"]["loading_pct"][0][g.fdr_idx[partner]])
            if pl > PARTNER_LOADING_LIMIT_PCT:
                problems.append(f"{tag}: partner loading {pl:.0f} % > {PARTNER_LOADING_LIMIT_PCT:.0f} %")
            if pl > 100:
                overloads.append((tag, round(pl)))
    assert not problems, "\n".join(problems)
    assert len(covered) >= 45, f"only {len(covered)} feeders restorable through a tie"
    assert worst_v > 0.80
    print(f"\n{len(covered)} feeders restorable; worst DT voltage {worst_v:.3f} pu; {len(overloads)} restorations overload the partner (>100 %): {overloads}")
