"""What-if engine: modifications, comparison/cost, optimisers, restoration and overload relief (all verified with real load flows)."""
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import pytest  # noqa: E402

from app.engines.loadflow import run_ac_powerflow  # noqa: E402
from app.engines.network_model import build_sample_network, from_feeder_chain  # noqa: E402
from app.engines.whatif import (  # noqa: E402
    WhatIfError, apply_modifications, compare_results, der_hosting_capacity, estimate_cost, flisr_options,
    overload_relief_options, restoration_options, run_whatif, suggest_capacitor_placement, suggest_tap_setting,
)


def _trafo(res, tid):
    return next(t for t in res["trafo_results"] if t["trafo"] == tid)


def _dead(res):
    return {b["bus"] for b in res["bus_results"] if b["status"] == "de_energized"}


# --------------------------------------------------------------------------- modifications
def test_apply_modifications_never_touches_the_original_and_flags_proposed():
    m = build_sample_network(1)
    before = json.dumps(m.to_dict(), sort_keys=True)
    out = apply_modifications(m, [
        {"op": "add_dt", "at_bus": "BUS-FDR-SS01-02-T2", "kva": 200, "load_kw": 120, "line_length_km": 0.4, "feeder_id": "FDR-SS01-02"},
        {"op": "add_capacitor", "bus": "BUS-SS01-A", "q_mvar": 0.3},
        {"op": "add_der", "bus": "BUS-DT-0001-LV", "p_mw": 0.1, "kind": "solar"},
        {"op": "scale_load", "target": {"feeder_id": "FDR-SS01-01"}, "factor": 1.1},
        {"op": "set_tap", "trafo": "PTR-SS01-1", "tap_pos": -2},
        {"op": "change_conductor", "feeder_id": "FDR-SS01-03", "conductor": "Panther"},
    ])
    assert json.dumps(m.to_dict(), sort_keys=True) == before, "input model must be untouched"
    assert not any(getattr(e, "proposed", False) for coll in (m.buses, m.lines, m.trafos, m.loads, m.ders, m.shunts) for e in coll)
    nm = out.model
    assert set(out.proposed) >= {"bus", "line", "trafo", "load", "der", "shunt"}
    for kind, ids in out.proposed.items():
        coll = {"bus": nm.buses, "line": nm.lines, "trafo": nm.trafos, "load": nm.loads, "der": nm.ders, "shunt": nm.shunts}[kind]
        assert all(e.proposed for e in coll if e.id in ids) and len(ids) >= 1
    assert nm.get("trafo", "PTR-SS01-1").tap_pos == -2
    assert all(l.conductor == "Panther" for l in nm.lines if l.feeder_id == "FDR-SS01-03")
    ops = {d["op"] for d in out.diff}
    assert {"add_dt", "add_capacitor", "add_der", "scale_load", "set_tap", "change_conductor"} <= ops
    assert nm.is_valid and not out.warnings
    # results of the scenario differ and are computed on the copy only
    assert run_ac_powerflow(nm)["power_balance"]["load_mw"] > run_ac_powerflow(m)["power_balance"]["load_mw"]


def test_invalid_modifications_raise_clear_errors():
    m = from_feeder_chain(n_dt=2)
    for bad in ({"op": "nonsense"}, {"op": "set_tap", "trafo": "PTR-1", "tap_pos": 99}, {"op": "set_tap", "trafo": "NOPE", "tap_pos": 0},
                {"op": "add_load", "bus": "NOPE", "p_mw": 1}, {"op": "add_capacitor", "bus": "T1", "q_mvar": -1},
                {"op": "change_conductor", "line": "L1", "conductor": "Unobtainium"}, {"op": "scale_load", "target": "all", "factor": -2}):
        with pytest.raises(WhatIfError):
            apply_modifications(m, [bad])


def test_scale_load_worsens_voltage_and_losses_monotonically():
    m = from_feeder_chain(n_dt=4, dt_load_fraction=0.5)
    prev = None
    for f in (0.5, 1.0, 1.5):
        r = run_ac_powerflow(apply_modifications(m, [{"op": "scale_load", "target": "all", "factor": f}]).model)
        cur = (r["summary"]["min_vm_pu"], r["power_balance"]["losses_mw"])
        if prev:
            assert cur[0] < prev[0] and cur[1] > prev[1]
        prev = cur


def test_tie_reconfiguration_via_set_switch_moves_the_supply():
    m = build_sample_network(1)
    base = run_ac_powerflow(m)
    out = apply_modifications(m, [{"op": "set_switch", "switch": "SW-TIE-001", "closed": True},
                                  {"op": "set_switch", "switch": "CB-FDR-SS01-01", "closed": False}])
    r = run_ac_powerflow(out.model)
    assert r["converged"] and not _dead(r)
    # feeder 1 is now fed from PTR-2's section: PTR-1 relieved, PTR-2 loaded more
    assert _trafo(r, "PTR-SS01-1")["p_hv_mw"] < _trafo(base, "PTR-SS01-1")["p_hv_mw"]
    assert _trafo(r, "PTR-SS01-2")["p_hv_mw"] > _trafo(base, "PTR-SS01-2")["p_hv_mw"]
    # total supplied load unchanged
    assert r["power_balance"]["load_mw"] == pytest.approx(base["power_balance"]["load_mw"], rel=1e-9)


# --------------------------------------------------------------------------- comparison & cost
def test_compare_results_impact_cost_and_payback_are_consistent():
    m = from_feeder_chain(n_dt=6, dt_kva=630.0, dt_load_fraction=0.85, segment_km=2.0, conductor="Rabbit")
    res = run_whatif(m, [{"op": "add_capacitor", "bus": "T4", "q_mvar": 0.6}], energy_price_inr_per_kwh=7.0, loss_load_factor=0.35)
    imp, cost = res["impact"], res["cost"]
    assert res["base"]["converged"] and res["scenario"]["converged"]
    assert imp["loss_delta_mw"] < 0 and imp["min_voltage_delta_pu"] > 0
    expected_saving = -imp["loss_delta_mw"] * 8760 * 0.35 * 1000 * 7.0
    assert imp["annual_saving_inr"] == pytest.approx(expected_saving, rel=1e-9)
    assert cost["capex_inr"] == pytest.approx(0.6 * 1_500_000.0)
    assert cost["simple_payback_years"] == pytest.approx(cost["capex_inr"] / expected_saving)
    assert res["scenario_model"]["shunts"][0]["proposed"] is True
    assert res["comparison"]["labels"] == ["base", "scenario"] and res["data_class"] == "calculated"
    assert estimate_cost([], None)["capex_inr"] == 0


def test_cost_table_override_and_other_ops():
    m = from_feeder_chain(n_dt=2)
    out = apply_modifications(m, [{"op": "add_line", "from_bus": "T2", "to_bus": "T1", "length_km": 2.0, "conductor": "Dog"},
                                  {"op": "set_transformer_rating", "trafo": "DT1", "sn_mva": 0.63}])
    c = estimate_cost(out.diff, {"line_per_km": 1000.0, "transformer_upgrade_per_kva_distribution": 10.0})
    assert c["capex_inr"] == pytest.approx(2.0 * 1000.0 + (630 - 500) * 10.0)


# --------------------------------------------------------------------------- optimisers
def test_capacitor_placement_is_better_and_independently_verified():
    m = from_feeder_chain(n_dt=6, dt_kva=630.0, dt_load_fraction=0.85, segment_km=2.0, conductor="Rabbit")
    rec = suggest_capacitor_placement(m, max_banks=2, max_candidates=6, sizes_mvar=(0.2, 0.4, 0.6))
    assert rec["recommendations"] and rec["modifications"]
    assert rec["after"]["losses_mw"] < rec["before"]["losses_mw"]
    assert rec["after"]["min_vm_pu"] > rec["before"]["min_vm_pu"]
    assert rec["after"]["grid_q_mvar"] < rec["before"]["grid_q_mvar"]
    # re-apply through the public modification API and recompute independently
    check = run_ac_powerflow(apply_modifications(m, rec["modifications"]).model)
    assert check["power_balance"]["losses_mw"] == pytest.approx(rec["after"]["losses_mw"], rel=1e-9)
    assert check["summary"]["min_vm_pu"] == pytest.approx(rec["after"]["min_vm_pu"], abs=1e-9)
    total_q = sum(x["q_mvar"] for x in rec["recommendations"])
    assert rec["capex"]["capex_inr"] == pytest.approx(total_q * 1_500_000.0)
    # greedy: every accepted step improved the objective
    assert all(r["objective_after"] < r["objective_before"] for r in rec["recommendations"])
    # a network with no problem and no benefit yields no (or only helpful) recommendations - never a worse network
    light = from_feeder_chain(n_dt=2, dt_load_fraction=0.05)
    r2 = suggest_capacitor_placement(light, max_banks=1)
    assert r2["after"]["losses_mw"] <= r2["before"]["losses_mw"] + 1e-12


def test_tap_setting_improves_voltage_profile_and_is_idempotent():
    m = from_feeder_chain(n_dt=4, dt_kva=630.0, dt_load_fraction=0.9, pt_tap_pos=0, dt_tap_pos=0)
    before = run_ac_powerflow(m)
    assert before["summary"]["min_vm_pu"] < 0.95  # starts with an under-voltage problem
    rec = suggest_tap_setting(m)
    r = rec["recommendations"][0]
    assert r["trafo"] == "PTR-1" and r["changed"] and r["recommended_tap"] < r["current_tap"]  # hv-side tap down = boost
    assert r["after"]["min_vm_pu"] > r["before"]["min_vm_pu"]
    assert r["after"]["n_voltage_violations"] < r["before"]["n_voltage_violations"]
    check = run_ac_powerflow(apply_modifications(m, rec["modifications"]).model)
    assert check["summary"]["min_vm_pu"] == pytest.approx(r["after"]["min_vm_pu"], abs=1e-9)
    # applying the recommendation and re-asking changes nothing
    m2 = apply_modifications(m, rec["modifications"]).model
    assert suggest_tap_setting(m2)["recommendations"][0]["changed"] is False


def test_der_hosting_capacity_is_the_true_limit():
    m = from_feeder_chain(n_dt=4, dt_kva=500.0, dt_load_fraction=0.3, pt_tap_pos=-2)
    h = der_hosting_capacity(m, "LV4", max_mw=5.0, tolerance_mw=0.005)
    cap = h["hosting_capacity_mw"]
    assert 0 < cap < 5.0 and h["limiting_factor"]

    def violates(p):
        mm = apply_modifications(m, [{"op": "add_der", "bus": "LV4", "p_mw": p}]).model
        s = run_ac_powerflow(mm)["summary"]
        return s["max_vm_pu"] > 1.05 or s["max_line_loading_pct"] > 100 or s["max_trafo_loading_pct"] > 100
    assert not violates(cap) and violates(cap + 0.05)


# --------------------------------------------------------------------------- restoration
def test_restoration_via_tie_is_consistent_with_independent_load_flow():
    m = build_sample_network(1)
    m = apply_modifications(m, [{"op": "set_transformer_rating", "trafo": "PTR-SS01-2", "sn_mva": 20.0}]).model  # ample headroom
    base = run_ac_powerflow(m)
    r = restoration_options(m, "LN-FDR-SS01-01-01")
    assert r["outage"] and r["n_affected_buses"] == 8 and len(r["affected_loads"]) == 4
    # independent: taking the line out of service de-energises exactly those buses
    faulted = run_ac_powerflow(apply_modifications(m, [{"op": "set_in_service", "kind": "line", "id": "LN-FDR-SS01-01-01", "in_service": False}]).model)
    assert _dead(faulted) == set(r["affected_buses"])
    assert r["affected_load_mw"] == pytest.approx(sum(l["requested_p_mw"] for l in faulted["load_results"] if not l["served"]))
    best = r["options"][0]
    assert best["switch"] == "SW-TIE-001" and best["tie"] and best["restores_all"] and best["restored_pct"] == pytest.approx(100.0)
    assert best["feasible"] and best["metrics"]["new_critical"] == []
    # independent recomputation of the restored state
    after = run_ac_powerflow(apply_modifications(m, [
        {"op": "set_in_service", "kind": "line", "id": "LN-FDR-SS01-01-01", "in_service": False},
        {"op": "set_switch", "switch": "SW-TIE-001", "closed": True}]).model)
    assert not _dead(after)
    assert best["metrics"]["min_vm_pu"] == pytest.approx(after["summary"]["min_vm_pu"], abs=1e-9)
    assert best["metrics"]["losses_mw"] == pytest.approx(after["power_balance"]["losses_mw"], rel=1e-9)
    # the alternate source (PTR-2) picks up the restored load (+ DT/line losses): P grows by restored..restored*1.12
    d_p = _trafo(after, "PTR-SS01-2")["p_hv_mw"] - _trafo(base, "PTR-SS01-2")["p_hv_mw"]
    assert best["restored_load_mw"] <= d_p <= best["restored_load_mw"] * 1.12
    # plan = isolation step then tie closure, needs human approval, nothing executed here
    plan = r["recommended_plan"]
    assert [s["action"] for s in plan["steps"]] == ["open", "close"] and plan["steps"][1]["switch"] == "SW-TIE-001"
    assert plan["feasible"] and plan["restored_pct"] == pytest.approx(100.0) and plan["requires_human_approval"]
    assert set(r["affected_asset_ids"]) == {l.asset_id for l in m.loads if l.feeder_id == "FDR-SS01-01"}


def test_restoration_flags_overload_of_the_alternate_source_as_infeasible():
    m = build_sample_network(1)
    b = run_ac_powerflow(m)
    # make PTR-2 just big enough for its own load (80 % loaded) -> absorbing feeder 1 must overload it
    pt2 = _trafo(b, "PTR-SS01-2")
    m = apply_modifications(m, [{"op": "set_transformer_rating", "trafo": "PTR-SS01-2", "sn_mva": pt2["sn_mva"] * pt2["loading_percent"] / 80.0}]).model
    r = restoration_options(m, "LN-FDR-SS01-01-01")
    opt = next(o for o in r["options"] if o["switch"] == "SW-TIE-001")
    assert not opt["feasible"] and any(c.startswith("PTR-SS01-2|") for c in opt["metrics"]["new_critical"])
    assert opt["estimated_load_shed_mw_to_clear_overload"] > 0
    assert any("PTR-SS01-2" in w for w in opt["warnings"])
    assert opt["restored_pct"] == pytest.approx(100.0)  # restoration itself works, it is the loading that blocks it


def test_restoration_downstream_section_and_partial_fault_cases():
    m = build_sample_network(1)
    # fault on the LAST section of feeder 1: only DT-4 of that feeder is lost
    r = restoration_options(m, "LN-FDR-SS01-01-04")
    assert r["n_affected_buses"] == 2 and len(r["affected_loads"]) == 1
    assert r["options"][0]["switch"] in ("SW-TIE-001",)
    # faulting the tie line itself causes no outage
    n = restoration_options(m, "LN-TIE-001")
    assert n["outage"] is False and n["options"] == []
    # breaker trip (switch opened) = whole feeder lost
    s = restoration_options(m, {"kind": "switch", "id": "CB-FDR-SS01-03"})
    assert s["n_affected_buses"] == 8
    # unrestorable: feeder 5 has no tie inside this one-substation model
    u = restoration_options(m, "LN-FDR-SS01-05-01")
    assert u["outage"] and u["options"] == [] and u["recommended_plan"] is None
    with pytest.raises(ValueError):
        restoration_options(m, {"kind": "alien", "id": "x"})


def test_power_transformer_failure_options_shift_section_to_neighbours():
    m = build_sample_network(1)
    r = restoration_options(m, {"kind": "trafo", "id": "PTR-SS01-1"})
    assert r["outage"]
    # section A carries feeders 1 and 4; ties 1-2 and 3-4 are the paths back
    assert len(r["affected_loads"]) == 8
    assert {o["switch"] for o in r["options"]} == {"SW-TIE-001", "SW-TIE-002"}
    assert r["recommended_plan"]["restored_pct"] == pytest.approx(100.0)  # greedy two-tie plan restores both feeders


def test_flisr_enumerates_fault_sections():
    m = build_sample_network(1)
    f = flisr_options(m, "FDR-SS01-01")
    secs = f["sections"]
    assert [s["faulted_line"] for s in secs] == [f"LN-FDR-SS01-01-0{k}" for k in range(1, 5)]
    aff = [s["affected_load_mw"] for s in secs]
    assert aff == sorted(aff, reverse=True) and aff[0] > aff[-1] > 0  # later fault -> fewer customers lost
    assert all(s["best_plan"] is not None for s in secs)
    with pytest.raises(ValueError):
        flisr_options(m, "FDR-NOPE")


# --------------------------------------------------------------------------- overload relief
def _overloaded_ptr1():
    m = build_sample_network(1)
    b = run_ac_powerflow(m)
    l1 = _trafo(b, "PTR-SS01-1")
    return apply_modifications(m, [
        {"op": "set_transformer_rating", "trafo": "PTR-SS01-1", "sn_mva": l1["sn_mva"] * l1["loading_percent"] / 115.0},
        {"op": "set_transformer_rating", "trafo": "PTR-SS01-2", "sn_mva": 20.0},
        {"op": "scale_load", "target": {"feeder_id": "FDR-SS01-02"}, "factor": 0.3},
        {"op": "scale_load", "target": {"feeder_id": "FDR-SS01-05"}, "factor": 0.3}]).model


def test_overload_relief_options_are_verified_and_ranked():
    m = _overloaded_ptr1()
    o = overload_relief_options(m, "PTR-SS01-1")
    assert o["overloaded"] and o["requires_human_approval"]
    # the reported loading is exactly what an independent load flow says (current based, ~115-120 % by construction)
    assert o["loading_percent"] == pytest.approx(_trafo(run_ac_powerflow(m), "PTR-SS01-1")["loading_percent"], abs=1e-9)
    assert 110.0 < o["loading_percent"] < 125.0
    types = [x["type"] for x in o["options"]]
    assert "load_transfer" in types and "capacity_upgrade" in types and types[-1] != "x" and "load_shedding" in types
    first = o["options"][0]
    assert first["feasible"] and first["type"] == "load_transfer"
    assert [s["action"] for s in first["steps"]] == ["close", "open"]
    # independent verification of the best transfer
    mods = [{"op": "set_switch", "switch": s["switch"], "closed": s["action"] == "close"} for s in first["steps"]]
    r = run_ac_powerflow(apply_modifications(m, mods).model)
    assert _trafo(r, "PTR-SS01-1")["loading_percent"] == pytest.approx(first["trafo_loading_after_pct"], abs=1e-9)
    assert first["trafo_loading_after_pct"] < 100.0 < o["loading_percent"]
    assert not _dead(r)
    # the option that dumps load on an already-busy PTR-3 is reported infeasible
    bad = [x for x in o["options"] if x["type"] == "load_transfer" and not x["feasible"]]
    assert bad and any("PTR-SS01-3" in c for x in bad for c in x["metrics"]["new_critical"])
    # capacity upgrade verified independently
    up = next(x for x in o["options"] if x["type"] == "capacity_upgrade")
    r2 = run_ac_powerflow(apply_modifications(m, [{"op": "set_transformer_rating", "trafo": "PTR-SS01-1", "sn_mva": up["new_rating_mva"]}]).model)
    assert _trafo(r2, "PTR-SS01-1")["loading_percent"] == pytest.approx(up["trafo_loading_after_pct"], abs=1e-9)
    shed = next(x for x in o["options"] if x["type"] == "load_shedding")
    p0 = _trafo(run_ac_powerflow(m), "PTR-SS01-1")["p_hv_mw"]
    assert shed["load_shed_mw"] == pytest.approx(p0 * (1 - 100.0 / o["loading_percent"]))
    assert all(x["rank"] == i for i, x in enumerate(o["options"], start=1))
    # feasible options come first
    flags = [x["feasible"] for x in o["options"]]
    assert flags == sorted(flags, reverse=True)


def test_overload_relief_for_non_overloaded_and_distribution_transformer():
    m = build_sample_network(1)
    assert overload_relief_options(m, "PTR-SS01-1")["overloaded"] is False
    # overloaded DT: no LV tie exists -> upgrade / shedding only
    dt = next(t for t in m.trafos if t.kind == "distribution")
    m2 = apply_modifications(m, [{"op": "scale_load", "target": {"ids": [f"LD-{dt.id}"]}, "factor": 2.5}]).model
    o = overload_relief_options(m2, dt.id)
    assert o["overloaded"] and {x["type"] for x in o["options"]} == {"capacity_upgrade", "load_shedding"}
    up = next(x for x in o["options"] if x["type"] == "capacity_upgrade")
    assert up["new_rating_mva"] > dt.sn_mva and up["feasible"] and up["trafo_loading_after_pct"] <= 100.0
    # it is the SMALLEST adequate standard size: the one below (if above the old rating) would not have cleared it
    from app.engines.whatif.modifications import standard_sizes_above
    sizes = standard_sizes_above(dt.sn_mva, "distribution")
    i = sizes.index(up["new_rating_mva"])
    if i > 0:
        smaller = apply_modifications(m2, [{"op": "set_transformer_rating", "trafo": dt.id, "sn_mva": sizes[i - 1]}]).model
        assert _trafo(run_ac_powerflow(smaller), dt.id)["loading_percent"] > 100.0


def test_equivalent_load_balances_present_value_of_losses():
    import math

    from app.engines.whatif import apply_equivalent_load, equivalent_load_factor, load_growth_trajectory
    assert equivalent_load_factor(0.0, 0.1, 5) == pytest.approx(1.0)
    assert equivalent_load_factor(0.05, 0.1, 1) == pytest.approx(1.0)  # one year: no growth yet
    ks = [equivalent_load_factor(0.06, 0.10, n) for n in (2, 5, 10)]
    assert 1.0 < ks[0] < ks[1] < ks[2]
    # definition: PV(losses of growing load) == PV(losses of constant equivalent load)   (losses ~ L^2)
    g, d, n = 0.06, 0.10, 5
    k = equivalent_load_factor(g, d, n)
    traj = load_growth_trajectory(g, n)
    pv_growing = sum(traj[t - 1] ** 2 / (1 + d) ** t for t in range(1, n + 1))
    pv_const = sum(k ** 2 / (1 + d) ** t for t in range(1, n + 1))
    assert pv_growing == pytest.approx(pv_const, rel=1e-12)
    # higher discounting weighs early (lower) loads more -> smaller equivalent load
    assert equivalent_load_factor(0.06, 0.25, 5) < equivalent_load_factor(0.06, 0.05, 5)
    m = from_feeder_chain(n_dt=3)
    eq = apply_equivalent_load(m, g, d, n)
    assert eq["model"].total_load_mw() == pytest.approx(m.total_load_mw() * k)
    with pytest.raises(ValueError):
        equivalent_load_factor(0.05, 0.1, 0)


def test_run_whatif_keeps_analysis_mode_isolated_from_actual_network():
    m = build_sample_network(1)
    snapshot = json.dumps(m.to_dict(), sort_keys=True)
    res = run_whatif(m, [{"op": "add_der", "bus": "BUS-DT-0001-LV", "p_mw": 0.4, "kind": "solar"},
                         {"op": "add_dt", "at_bus": "BUS-FDR-SS01-02-T1", "kva": 315, "load_kw": 200, "line_length_km": 0.3}])
    assert json.dumps(m.to_dict(), sort_keys=True) == snapshot
    assert res["scenario"]["converged"] and res["comparison"]["comparable"]
    new_ids = [b["bus"] for b in res["scenario"]["bus_results"] if b["proposed"]]
    assert new_ids and all(b not in {x.id for x in m.buses} for b in new_ids)
    assert any(s["kind"] == "solar" for s in res["scenario"]["source_contribution"])
    json.dumps(res)  # whole payload is JSON serialisable
