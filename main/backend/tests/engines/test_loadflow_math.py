"""Mathematical validation of the AC load-flow engine (pandapower) against closed-form / independent calculations."""
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import pytest  # noqa: E402

from app.engines.loadflow import (  # noqa: E402
    PFOptions, compare_cases, current_unbalance_pct, feeder_path, run_ac_powerflow, run_timeseries, voltage_profile,
    voltage_unbalance_factor_pct,
)
from app.engines.network_model import (  # noqa: E402
    Bus, Der, ExtGrid, Line, Load, NetworkModel, SwitchEl, Trafo, build_sample_network, from_feeder_chain,
)


# ----------------------------------------------------------------------------- helpers
def two_bus(p_mw=2.0, q_mvar=1.0, r=0.3, x=0.4, km=2.0, vm=1.0, vn=11.0):
    m = NetworkModel(name="2bus")
    m.buses = [Bus("B0", "B0", vn, "grid"), Bus("B1", "B1", vn, "mv_bus")]
    m.ext_grids = [ExtGrid("G", "B0", vm_pu=vm)]
    m.lines = [Line("L", "B0", "B1", km, r, x, 0.0, 1.0)]
    m.loads = [Load("LD", "B1", p_mw, q_mvar)]
    return m


def closed_form_two_bus(p_mw, q_mvar, r_ohm, x_ohm, v0_kv):
    """Exact solution of a 2-bus radial system (3-phase, line-line volts):
       V1^4 + (2(PR+QX) - V0^2) V1^2 + (P^2+Q^2)|Z|^2 = 0   -> take the larger root."""
    P, Q, V0 = p_mw * 1e6, q_mvar * 1e6, v0_kv * 1e3
    z2 = r_ohm ** 2 + x_ohm ** 2
    b = 2 * (P * r_ohm + Q * x_ohm) - V0 ** 2
    disc = b * b - 4 * (P * P + Q * Q) * z2
    v1_sq = (-b + math.sqrt(disc)) / 2
    v1 = math.sqrt(v1_sq)
    s = math.hypot(P, Q)
    i = s / (math.sqrt(3) * v1)
    ploss = r_ohm * (P * P + Q * Q) / v1_sq
    qloss = x_ohm * (P * P + Q * Q) / v1_sq
    return {"v1_kv": v1 / 1e3, "i_ka": i / 1e3, "ploss_mw": ploss / 1e6, "qloss_mvar": qloss / 1e6}


# ----------------------------------------------------------------------------- closed form
def test_two_bus_matches_closed_form():
    m = two_bus()
    res = run_ac_powerflow(m, PFOptions(tolerance_mva=1e-12, max_iteration=50))
    assert res["converged"], res["errors"]
    cf = closed_form_two_bus(2.0, 1.0, 0.3 * 2.0, 0.4 * 2.0, 11.0)
    b1 = next(b for b in res["bus_results"] if b["bus"] == "B1")
    ln = res["line_results"][0]
    assert b1["vm_kv"] == pytest.approx(cf["v1_kv"], rel=1e-6)
    assert ln["i_ka"] == pytest.approx(cf["i_ka"], rel=1e-5)
    assert ln["pl_mw"] == pytest.approx(cf["ploss_mw"], rel=1e-4)
    assert ln["ql_mvar"] == pytest.approx(cf["qloss_mvar"], rel=1e-4)
    # slack supplies load + losses exactly
    pb = res["power_balance"]
    assert pb["generation_mw"] == pytest.approx(2.0 + cf["ploss_mw"], rel=1e-6)
    assert abs(pb["mismatch_mw"]) < 1e-8 and abs(pb["mismatch_mvar"]) < 1e-8


@pytest.mark.parametrize("p,q", [(0.5, 0.2), (3.0, 1.5), (5.0, 0.0)])
def test_two_bus_closed_form_various_loads(p, q):
    res = run_ac_powerflow(two_bus(p, q), PFOptions(tolerance_mva=1e-12, max_iteration=50))
    cf = closed_form_two_bus(p, q, 0.6, 0.8, 11.0)
    b1 = next(b for b in res["bus_results"] if b["bus"] == "B1")
    assert b1["vm_kv"] == pytest.approx(cf["v1_kv"], rel=1e-6)
    assert res["line_results"][0]["pl_mw"] == pytest.approx(cf["ploss_mw"], rel=1e-4)


def test_voltage_drop_increases_with_load():
    vs = [next(b["vm_pu"] for b in run_ac_powerflow(two_bus(p, p * 0.4))["bus_results"] if b["bus"] == "B1") for p in (0.5, 1, 2, 4)]
    assert vs == sorted(vs, reverse=True)


# ----------------------------------------------------------------------------- balance on a 30-bus radial feeder
def test_power_balance_30_bus_radial_feeder():
    m = from_feeder_chain(n_dt=14)  # 33kV + 11kV + 14 taps + 14 LV = 30 buses
    assert len(m.buses) == 30
    assert m.is_valid
    res = run_ac_powerflow(m)
    assert res["converged"]
    pb = res["power_balance"]
    assert abs(pb["mismatch_mw"]) < 1e-6, pb
    assert abs(pb["mismatch_mvar"]) < 1e-6, pb
    # independent re-computation from raw element results: gen - load - sum(branch losses) = 0
    gen = sum(e["p_mw"] for e in res["ext_grid_results"])
    load = sum(l["p_mw"] for l in res["load_results"])
    loss = sum(r["pl_mw"] for r in res["line_results"]) + sum(r["pl_mw"] for r in res["trafo_results"])
    assert gen - load - loss == pytest.approx(0.0, abs=1e-6)
    assert load == pytest.approx(m.total_load_mw(), rel=1e-9)
    assert res["power_balance"]["losses_mw"] > 0
    # voltage monotonically falls along the trunk (no DER)
    trunk = [f"T{k}" for k in range(1, 15)]
    vm = {b["bus"]: b["vm_pu"] for b in res["bus_results"]}
    seq = [vm["B11"]] + [vm[t] for t in trunk]
    assert all(a > b for a, b in zip(seq, seq[1:]))


def test_power_balance_default_substation_with_three_trafos():
    m = build_sample_network(1)
    res = run_ac_powerflow(m)
    assert res["converged"]
    assert abs(res["power_balance"]["mismatch_mw"]) < 1e-6
    assert len(res["trafo_results"]) == 3 + 20
    # losses by feeder add up to total feeder-level (line + DT) losses
    by_f = sum(x["p_mw"] for x in res["losses"]["by_feeder"])
    pt = sum(x["p_mw"] for x in res["losses"]["by_trafo"] if x["kind"] == "power")
    # the only losses not attributed to a feeder / PT are the (open, charging-current-only) tie lines
    tie = sum(l["pl_mw"] for l in res["line_results"] if l["feeder_id"] is None)
    assert 0 <= tie < 1e-6
    assert by_f + pt + tie == pytest.approx(res["losses"]["total_p_mw"], rel=1e-9)


def test_results_are_json_serialisable_and_labelled():
    res = run_ac_powerflow(build_sample_network(1))
    s = json.dumps(res)  # raises on NaN-less / numpy leakage problems
    assert '"data_class": "calculated"' in s
    for k in ("bus_results", "line_results", "trafo_results", "source_contribution", "power_balance", "losses", "violations",
              "converged", "iterations", "runtime_ms", "warnings"):
        assert k in res
    assert res["iterations"] is None or res["iterations"] > 0


# ----------------------------------------------------------------------------- transformer loading
def test_transformer_loading_equals_s_over_sn():
    m = from_feeder_chain(n_dt=1, dt_kva=500.0, dt_load_fraction=0.8, with_pt=False)
    res = run_ac_powerflow(m)
    tr = next(t for t in res["trafo_results"] if t["trafo"] == "DT1")
    s_lv = math.hypot(tr["p_lv_mw"], tr["q_lv_mvar"])  # MVA at LV terminals
    # Loading is CURRENT based and is the larger of the two sides:
    #   I / I_rated = (S / (sqrt3 V)) / (Sn / (sqrt3 Vn)) = (S/Sn) / V_pu     (tap neutral -> nominal ratio)
    vm = {b["bus"]: b["vm_pu"] for b in res["bus_results"]}
    assert 0.9 < vm["LV1"] < 1.0  # no-tap DT with a 4.5 % impedance drop
    s_hv = math.hypot(tr["p_hv_mw"], tr["q_hv_mvar"])  # includes magnetising + leakage VA, hence a bit larger
    expected = 100.0 * max((s_lv / tr["sn_mva"]) / vm["LV1"], (s_hv / tr["sn_mva"]) / vm["T1"])
    assert tr["loading_percent"] == pytest.approx(expected, rel=1e-3)
    assert 100.0 * s_lv / tr["sn_mva"] < tr["loading_percent"] < 100.0 * s_lv / tr["sn_mva"] + 6.0
    # and S/Sn itself is the 80 % that was requested
    assert 100.0 * s_lv / tr["sn_mva"] == pytest.approx(80.0, abs=1e-6)
    assert tr["level"] == "warning"  # 80-90 % band


def test_overloaded_transformer_flagged_critical():
    m = from_feeder_chain(n_dt=2, dt_kva=500.0, dt_load_fraction=1.15, with_pt=False)
    res = run_ac_powerflow(m)
    crit = [v for v in res["violations"] if v["level"] == "critical" and v["element_kind"] == "trafo"]
    assert {v["element"] for v in crit} == {"DT1", "DT2"}
    assert all(v["type"] == "overload" and v["value"] > 100.0 for v in crit)


# ----------------------------------------------------------------------------- DER / reverse flow / source tracing
def _chain_with_solar(p_solar):
    m = from_feeder_chain(n_dt=4, dt_kva=500.0, dt_load_fraction=0.4)
    m.ders.append(Der("SOL-1", "LV4", p_solar, 0.0, "solar", feeder_id="FDR-1"))
    return m


def test_der_reverse_flow_shows_negative_feeder_power():
    base = run_ac_powerflow(_chain_with_solar(0.0))
    rev = run_ac_powerflow(_chain_with_solar(1.2))  # far more than total feeder load (~0.74 MW)
    assert base["converged"] and rev["converged"]
    l1_base = next(l for l in base["line_results"] if l["line"] == "L1")
    l1_rev = next(l for l in rev["line_results"] if l["line"] == "L1")
    assert l1_base["p_from_mw"] > 0
    assert l1_rev["p_from_mw"] < 0, "feeder head must export when DER > local load"
    assert sum(e["p_mw"] for e in rev["ext_grid_results"]) < 0
    # DER raises the voltage at its bus
    v = lambda r, b: next(x["vm_pu"] for x in r["bus_results"] if x["bus"] == b)
    assert v(rev, "LV4") > v(base, "LV4")
    assert abs(rev["power_balance"]["mismatch_mw"]) < 1e-6


def test_source_wise_contribution_and_attribution():
    m = _chain_with_solar(0.3)
    res = run_ac_powerflow(m)
    sc = {s["source"]: s for s in res["source_contribution"]}
    assert set(sc) == {"GRID", "SOL-1"}
    assert sc["SOL-1"]["p_mw"] == pytest.approx(0.3, abs=1e-9)
    assert sc["GRID"]["p_mw"] + sc["SOL-1"]["p_mw"] == pytest.approx(
        res["power_balance"]["load_mw"] + res["power_balance"]["losses_mw"], abs=1e-6)
    assert sum(s["share_pct"] for s in sc.values()) == pytest.approx(100.0, abs=1e-6)
    # each source: generation = served load + attributed losses
    for s in res["source_tracing"]:
        assert abs(s["residual_mw"]) < 1e-6, s
    # the load at the DER's own bus is mostly served by the DER (it sits right there)
    la = {l["load"]: l for l in res["load_attribution"]}
    ld4 = {x["source"]: x["share_pct"] for x in la["LD4"]["sources"]}
    assert ld4.get("SOL-1", 0) > 50.0
    # loads electrically far from the DER get a (smaller) share of it
    ld1 = {x["source"]: x["share_pct"] for x in la["LD1"]["sources"]}
    assert ld1.get("GRID", 0) > ld4.get("GRID", 0)
    # every load's shares sum to 100 %
    for l in res["load_attribution"]:
        assert sum(x["share_pct"] for x in l["sources"]) == pytest.approx(100.0, abs=1e-4)
    # bus-level shares
    assert res["bus_source_shares"]["B11"]


def test_attribution_with_multiple_grids_matches_substations():
    m = build_sample_network(2, with_ties=False)
    res = run_ac_powerflow(m)
    # without ties the two substations are independent: every SS01 load is 100 % from GRID-SS01
    for l in res["load_attribution"]:
        ss = "SS01" if "SS01" in l["bus"] or l["asset_id"] and int(l["asset_id"][3:]) <= 20 else "SS02"
        top = l["sources"][0]
        assert top["share_pct"] == pytest.approx(100.0, abs=1e-6)
        assert top["source"] == f"GRID-{ss}"


# ----------------------------------------------------------------------------- capacitor (shunt) support
def test_capacitor_raises_voltage_and_cuts_losses():
    m = from_feeder_chain(n_dt=6, dt_kva=630.0, dt_load_fraction=0.85, segment_km=2.0, conductor="Rabbit")
    base = run_ac_powerflow(m)
    m2 = m.copy()
    from app.engines.network_model import Shunt
    m2.shunts.append(Shunt("CAP1", "T4", 0.6))
    cap = run_ac_powerflow(m2)
    assert base["converged"] and cap["converged"]
    assert cap["summary"]["min_vm_pu"] > base["summary"]["min_vm_pu"]
    assert cap["power_balance"]["losses_mw"] < base["power_balance"]["losses_mw"]
    # reactive power drawn from the grid falls by roughly the bank size (V^2 effect <10 %)
    q_base = sum(e["q_mvar"] for e in base["ext_grid_results"])
    q_cap = sum(e["q_mvar"] for e in cap["ext_grid_results"])
    assert 0.5 < (q_base - q_cap) < 0.7
    assert cap["shunt_results"][0]["q_inj_mvar"] == pytest.approx(0.6 * cap["bus_results"][[b["bus"] for b in cap["bus_results"]].index("T4")]["vm_pu"] ** 2, rel=1e-6)


# ----------------------------------------------------------------------------- islands / switches
def test_open_line_de_energises_downstream_and_flags_it():
    m = from_feeder_chain(n_dt=4)
    m.lines[1].in_service = False  # L2 out -> T2..T4 + their LV buses dead
    res = run_ac_powerflow(m)
    assert res["converged"]
    dead = {b["bus"] for b in res["bus_results"] if b["status"] == "de_energized"}
    assert dead == {"T2", "LV2", "T3", "LV3", "T4", "LV4"}
    assert res["summary"]["n_de_energized_buses"] == 6
    unserved = {l["load"] for l in res["load_results"] if not l["served"]}
    assert unserved == {"LD2", "LD3", "LD4"}
    assert res["power_balance"]["unserved_load_mw"] == pytest.approx(sum(l.p_mw for l in m.loads if l.id in unserved))
    assert abs(res["power_balance"]["mismatch_mw"]) < 1e-6  # served part still balances
    assert any(v["type"] == "unserved_load" for v in res["violations"])
    assert any("de-energised" in w for w in res["warnings"])


def test_open_switch_equals_out_of_service_line():
    a = from_feeder_chain(n_dt=3)
    a.switches.append(SwitchEl("S-L2", "T1", "line", "L2", False))
    b = from_feeder_chain(n_dt=3)
    b.lines[1].in_service = False
    ra, rb = run_ac_powerflow(a), run_ac_powerflow(b)
    assert {x["bus"] for x in ra["bus_results"] if x["status"] == "de_energized"} == {x["bus"] for x in rb["bus_results"] if x["status"] == "de_energized"}
    assert ra["power_balance"]["generation_mw"] == pytest.approx(rb["power_balance"]["generation_mw"], rel=1e-6)


def test_missing_slack_and_unknown_bus_give_clear_errors():
    m = from_feeder_chain(n_dt=2)
    m.ext_grids.clear()
    r = run_ac_powerflow(m)
    assert not r["converged"] and r["errors"][0]["code"] == "missing_slack"
    m2 = from_feeder_chain(n_dt=2)
    m2.loads.append(Load("BAD", "NOPE", 0.1))
    r2 = run_ac_powerflow(m2)
    assert not r2["converged"] and r2["errors"][0]["code"] == "unknown_bus"
    assert r2["diagnostics"]["validation"]


def test_non_convergence_reports_diagnostics_not_garbage():
    m = two_bus(p_mw=5000.0, q_mvar=2000.0)  # absurd load -> voltage collapse
    r = run_ac_powerflow(m, PFOptions(max_iteration=15))
    assert r["converged"] is False
    assert r["errors"] and r["errors"][0]["code"] == "not_converged"
    assert r["diagnostics"]["total_load_mw"] == 5000.0
    assert r["bus_results"] == []


# ----------------------------------------------------------------------------- validation
def test_model_validation_catches_structural_problems():
    m = from_feeder_chain(n_dt=2)
    assert m.is_valid
    m.lines.append(Line("Lbad", "B11", "LV1", 1.0, 0.3, 0.4))  # joins 11 kV to 0.433 kV without a transformer
    m.lines.append(Line("Lzero", "T1", "T2", 0.0, 0.3, 0.4))
    m.buses.append(Bus("ISO", "ISO", 11.0))
    codes = {i.code for i in m.validate()}
    assert {"voltage_mismatch", "zero_length", "dangling_bus"} <= codes
    assert not m.is_valid
    # un-supplied island detection
    m2 = from_feeder_chain(n_dt=2)
    m2.lines[0].in_service = False
    assert "unsupplied_island" in {i.code for i in m2.validate()}
    assert m2.unsupplied_buses() == {"T1", "LV1", "T2", "LV2"}


def test_model_roundtrip_dict_json():
    m = build_sample_network(2, n_solar=3)
    d = json.loads(json.dumps(m.to_dict()))
    m2 = NetworkModel.from_dict(d)
    assert m2.to_dict() == m.to_dict()
    assert m2.summary() == m.summary()
    r1, r2 = run_ac_powerflow(m), run_ac_powerflow(m2)
    assert r1["power_balance"]["generation_mw"] == pytest.approx(r2["power_balance"]["generation_mw"], rel=1e-12)


# ----------------------------------------------------------------------------- time series
def test_timeseries_equals_individual_snapshots():
    m = from_feeder_chain(n_dt=4)
    m.ders.append(Der("SOL-1", "LV3", 0.0, 0.0, "solar", feeder_id="FDR-1"))
    scale = [0.5, 0.8, 1.0, 1.3, 0.9]
    solar = [0.0, 0.15, 0.3, 0.2, 0.0]
    ts = run_timeseries(m, [f"2026-11-11T{h:02d}:00:00Z" for h in range(5)], load_scale=scale, der_vectors={"SOL-1": solar})
    assert ts["all_converged"] and ts["steps"] == 5
    for k in range(5):
        mk = m.copy()
        for l in mk.loads:
            l.p_mw *= scale[k]
            l.q_mvar *= scale[k]
        mk.ders[0].p_mw = solar[k]
        single = run_ac_powerflow(mk)
        s = ts["series"]
        assert s["losses_mw"][k] == pytest.approx(single["power_balance"]["losses_mw"], rel=1e-5, abs=1e-8)
        assert s["min_vm_pu"][k] == pytest.approx(single["summary"]["min_vm_pu"], abs=1e-6)
        assert s["generation_mw"][k] == pytest.approx(single["power_balance"]["generation_mw"], abs=1e-6)
        assert s["trafo_loading_pct"]["DT3"][k] == pytest.approx(
            next(t["loading_percent"] for t in single["trafo_results"] if t["trafo"] == "DT3"), abs=1e-4)
        assert s["source_p_mw"]["SOL-1"][k] == pytest.approx(solar[k], abs=1e-9)
    # load follows the scale
    assert ts["series"]["load_mw"][3] > ts["series"]["load_mw"][0]


def test_timeseries_load_vectors_and_validation_of_lengths():
    m = from_feeder_chain(n_dt=2)
    ts = run_timeseries(m, ["a", "b", "c"], load_vectors={"LD1": [0.1, 0.2, 0.3]})
    base = m.loads[0].p_mw
    assert ts["series"]["load_mw"][1] - ts["series"]["load_mw"][0] == pytest.approx(0.1, abs=1e-9)
    assert base > 0
    with pytest.raises(ValueError):
        run_timeseries(m, ["a", "b"], load_vectors={"LD1": [0.1]})


# ----------------------------------------------------------------------------- compare / profile / unbalance
def test_compare_cases_and_voltage_profile():
    m = from_feeder_chain(n_dt=4)
    a = run_ac_powerflow(m)
    m2 = m.copy()
    for l in m2.loads:
        l.p_mw *= 1.6
        l.q_mvar *= 1.6
    b = run_ac_powerflow(m2)
    c = compare_cases(a, b, ("normal", "overloaded"))
    assert c["comparable"] and c["labels"] == ["normal", "overloaded"]
    assert c["losses"]["delta_mw"] > 0 and c["losses"]["delta_pct"] > 0
    assert all(d["delta_pu"] < 0 for d in c["bus_deltas"] if d["bus"] not in ("B33",))
    assert c["violations"]["new"], "1.6x load must create violations (DT overload)"
    assert {v["element"] for v in c["violations"]["new"]} >= {"DT1"}
    path = feeder_path(m, "T4")
    prof = voltage_profile(b, path, m)
    assert [p["bus"] for p in prof] == ["B11", "T1", "T2", "T3", "T4"]
    assert prof[0]["distance_km"] == 0 and prof[-1]["distance_km"] == pytest.approx(4 * 1.5)
    assert [p["vm_pu"] for p in prof] == sorted([p["vm_pu"] for p in prof], reverse=True)
    # non-converged case is reported, not crashed on
    bad = run_ac_powerflow(two_bus(5000, 2000))
    assert compare_cases(a, bad)["comparable"] is False


def test_unbalance_indicators():
    assert current_unbalance_pct(100, 100, 100) == 0
    assert current_unbalance_pct(120, 100, 80) == pytest.approx(20.0)
    assert voltage_unbalance_factor_pct(415, 415, 415) == pytest.approx(0.0, abs=1e-6)
    assert voltage_unbalance_factor_pct(425, 415, 405) > 0.5


# ----------------------------------------------------------------------------- default network scale + performance
def test_default_network_scale_converges_under_five_seconds():
    m = build_sample_network(10)  # 10 substations / 50 feeders / 200 DTs
    assert len(m.loads) == 200 and len([t for t in m.trafos if t.kind == "power"]) == 30
    assert len([l for l in m.lines if l.feeder_id]) == 200 and len(m.ext_grids) == 10
    t0 = time.perf_counter()
    res = run_ac_powerflow(m)
    elapsed = time.perf_counter() - t0
    assert res["converged"], res["errors"]
    assert elapsed < 5.0, f"snapshot took {elapsed:.2f}s"
    assert abs(res["power_balance"]["mismatch_mw"]) < 1e-5
    s = res["summary"]
    assert s["n_buses"] == 440 and s["n_de_energized_buses"] == 0
    assert 0.9 < s["min_vm_pu"] < 1.1 and 0.9 < s["max_vm_pu"] < 1.1
    # source tracing on 10 independent substations: every substation grid serves only its own loads
    served = {src["source"]: src["served_load_mw"] for src in res["source_contribution"] if src["kind"] == "grid"}
    assert len(served) == 10 and all(v > 0 for v in served.values())
    assert sum(served.values()) == pytest.approx(res["power_balance"]["load_mw"], rel=1e-6)


def test_limits_applied_to_results_are_configurable():
    from app.engines.limits import Limits
    m = from_feeder_chain(n_dt=1, dt_kva=500.0, dt_load_fraction=0.85, with_pt=False)
    tight = run_ac_powerflow(m, limits=Limits(loading_normal_max=50, loading_warning_max=60, loading_high_max=70))
    lax = run_ac_powerflow(m)
    assert next(t for t in tight["trafo_results"] if t["trafo"] == "DT1")["level"] == "critical"
    assert next(t for t in lax["trafo_results"] if t["trafo"] == "DT1")["level"] in ("warning", "high")
