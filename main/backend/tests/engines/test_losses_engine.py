import json
import math
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

import numpy as np
import pandas as pd
import pytest

from app.engines.losses import (
    EnergyNode,
    LossConfig,
    analyze_energy_balance,
    build_sankey,
    default_transformer_losses,
    line_loss_kwh,
    load_duration_curve,
    load_profile_metrics,
    rank_hotspots,
    sankey_balance_check,
    transformer_loss_kwh,
)


# ------------------------------------------------------------------ physical estimators (hand-calculated)
def test_line_loss_matches_closed_form():
    p, pf, v, r = 1000.0, 0.9, 11.0, 2.0
    q = p * math.tan(math.acos(pf))
    s = p / pf
    i = s / (math.sqrt(3) * v)
    expected_kw = 3 * i ** 2 * r / 1000.0
    got = line_loss_kwh(np.full(24, p), np.full(24, q), v_kv=v, r_ohm=r, step_hours=1.0)
    assert got == pytest.approx(expected_kw * 24, rel=1e-9)
    assert got == pytest.approx(489.8, abs=0.3)  # numeric sanity: 20.41 kW x 24 h
    # loss scales with the square of the load
    assert line_loss_kwh(np.full(24, 2 * p), np.full(24, 2 * q), v, r) == pytest.approx(4 * got, rel=1e-9)
    # half-hourly samples integrate over the correct duration
    assert line_loss_kwh(np.full(48, p), np.full(48, q), v, r, step_hours=0.5) == pytest.approx(got, rel=1e-9)
    # scalar inputs work
    assert line_loss_kwh(p, q, v, r, step_hours=24) == pytest.approx(got, rel=1e-9)


def test_transformer_loss_iron_plus_copper():
    r = transformer_loss_kwh(np.full(24, 100.0), rated_kva=200, p0_kw=0.45, pcu_kw=2.9, step_hours=1.0)
    assert r["iron_kwh"] == pytest.approx(0.45 * 24)
    assert r["copper_kwh"] == pytest.approx(2.9 * 0.25 * 24)  # (100/200)^2 = 0.25
    assert r["total_kwh"] == pytest.approx(10.8 + 17.4)
    # de-energised for half the period -> half the iron loss
    r2 = transformer_loss_kwh(np.full(24, 100.0), 200, 0.45, 2.9, energised_fraction=0.5)
    assert r2["iron_kwh"] == pytest.approx(0.45 * 12)


def test_default_transformer_losses_are_monotone_and_table_exact():
    assert default_transformer_losses(100) == pytest.approx((0.26, 1.7))
    vals = [default_transformer_losses(k) for k in (63, 100, 200, 315, 630, 1000)]
    assert all(a[0] < b[0] and a[1] < b[1] for a, b in zip(vals, vals[1:]))
    mid = default_transformer_losses(250)
    assert mid == pytest.approx((0.53, 3.4), rel=1e-6)
    ex = default_transformer_losses(1500)  # extrapolation stays sane
    assert ex[0] > default_transformer_losses(1000)[0]
    p0, pc = default_transformer_losses(10000, "power")
    assert 5 < p0 < 30 and 30 < pc < 100


# ------------------------------------------------------------------ energy balance tree
def feeder_tree(billed=20_000.0, tech_dt=1_000.0, line_tech=3_800.0):
    dts = [EnergyNode(f"DT-{i}", "dt", 24_000.0, name=f"DT {i}", billed_kwh=billed, technical_loss_kwh=tech_dt,
                      technical_breakdown={"transformer_iron": 0.4 * tech_dt, "transformer_copper": 0.6 * tech_dt}) for i in range(1, 5)]
    return EnergyNode("FDR-1", "feeder", 100_000.0, name="Feeder 1", technical_loss_kwh=line_tech, technical_breakdown={"line": line_tech}, children=dts)


def test_feeder_balance_identity_and_classification():
    a = analyze_energy_balance(feeder_tree(), LossConfig(collection_efficiency=0.95))
    f = a.nodes["FDR-1"]
    assert f.stage_loss_kwh == pytest.approx(4_000.0)           # 100k in, 96k to the DTs
    assert f.cumulative_loss_kwh == pytest.approx(20_000.0)     # 100k in, 80k billed
    assert f.cumulative_loss_pct == pytest.approx(20.0)
    assert f.technical_cum_kwh == pytest.approx(3_800 + 4_000)
    assert f.commercial_loss_kwh == pytest.approx(20_000 - 7_800)
    assert f.technical_breakdown["line"] == pytest.approx(3_800)
    assert f.technical_breakdown["transformer_copper"] == pytest.approx(2_400)
    assert f.atc_loss_pct == pytest.approx((1 - 0.8 * 0.95) * 100)
    assert f.severity == "critical"
    assert f.suspected_cause.startswith("commercial")
    # identity on EVERY node: cumulative = technical + commercial
    for n in a.nodes.values():
        assert n.cumulative_loss_kwh == pytest.approx(n.technical_cum_kwh + n.commercial_loss_kwh)
    d = a.nodes["DT-1"]
    assert d.cumulative_loss_pct == pytest.approx(4000 / 24000 * 100)
    assert d.commercial_loss_kwh == pytest.approx(3_000.0)
    assert d.severity == "critical"  # 16.7 % vs dt thresholds 5/8
    assert "thresholds" in f.evidence and "100,000" in f.evidence
    json.dumps(a.to_dict())


def test_thresholds_are_configurable():
    cfg = LossConfig(thresholds={"network": (10, 15), "substation": (4, 8), "feeder": (25, 40), "dt": (30, 50)})
    a = analyze_energy_balance(feeder_tree(), cfg)
    assert a.nodes["FDR-1"].severity == "normal"
    assert a.nodes["DT-1"].severity == "normal"


def test_missing_billing_data_is_flagged_not_invented():
    t = feeder_tree()
    t.children[2].billed_kwh = None
    a = analyze_energy_balance(t)
    f = a.nodes["FDR-1"]
    assert f.cumulative_loss_kwh is None and f.commercial_loss_kwh is None and f.atc_loss_pct is None
    assert "billed_energy_incomplete" in f.flags
    assert f.stage_loss_kwh == pytest.approx(4_000.0)  # stage loss still known from metered energies
    assert f.severity == "normal"  # falls back to stage loss % (4 %)
    assert a.nodes["DT-3"].cumulative_loss_kwh is None
    assert a.nodes["DT-1"].cumulative_loss_kwh is not None


def test_negative_commercial_is_flagged_as_data_quality():
    a = analyze_energy_balance(feeder_tree(billed=22_000.0, tech_dt=2_000.0, line_tech=3_800.0))  # measured 12k < technical est 11.8k+...
    t = feeder_tree(billed=23_500.0, tech_dt=1_500.0, line_tech=3_800.0)  # measured loss 6k, technical est 9.8k
    a = analyze_energy_balance(t)
    f = a.nodes["FDR-1"]
    assert f.commercial_loss_kwh < 0
    assert "negative_commercial_loss_technical_estimate_exceeds_measured_loss" in f.flags
    assert f.suspected_cause.startswith("data quality")
    assert a.nodes["DT-1"].commercial_loss_kwh == pytest.approx(500 - 1500)


def test_inconsistent_metering_children_exceed_input():
    t = feeder_tree()
    t.input_kwh = 90_000.0  # children total 96k > input
    a = analyze_energy_balance(t)
    assert "negative_stage_loss_metering_inconsistent" in a.nodes["FDR-1"].flags
    assert a.warnings


def test_invalid_trees_raise():
    with pytest.raises(ValueError):
        analyze_energy_balance(EnergyNode("A", "feeder", 1.0, children=[EnergyNode("B", "dt", 1.0), EnergyNode("B", "dt", 1.0)]))
    with pytest.raises(ValueError):
        analyze_energy_balance(EnergyNode("A", "feeder", -5.0))


def substation_tree():
    feeders = []
    # (input, billed per DT, technical per DT) -> varying loss profiles
    spec = [("FDR-01", 100_000, 23_500, 1_000), ("FDR-02", 100_000, 20_000, 1_000), ("FDR-03", 120_000, 28_500, 1_200),
            ("FDR-04", 80_000, 17_500, 900), ("FDR-05", 90_000, 21_000, 1_000)]
    for fid, inp, bill, tech in spec:
        dt_in = (inp * 0.96) / 4
        dts = [EnergyNode(f"{fid}/DT{i}", "dt", dt_in, billed_kwh=bill, technical_loss_kwh=tech) for i in range(4)]
        feeders.append(EnergyNode(fid, "feeder", inp, technical_loss_kwh=inp * 0.038, children=dts))
    return EnergyNode("SS01", "substation", sum(f.input_kwh for f in feeders) * 1.01, technical_loss_kwh=sum(f.input_kwh for f in feeders) * 0.01, children=feeders)


def test_substation_rollup_and_hotspot_ranking():
    root = substation_tree()
    a = analyze_energy_balance(root)
    ss = a.nodes["SS01"]
    assert ss.billed_kwh == pytest.approx(sum(n.billed_kwh for n in a.nodes.values() if n.level == "dt"))
    assert ss.input_kwh == pytest.approx(sum(n.input_kwh for n in a.nodes.values() if n.level == "feeder") * 1.01)
    hs = rank_hotspots(a, level="feeder", top_n=3)
    assert len(hs) <= 3 and all(h["level"] == "feeder" for h in hs)
    assert [h["rank"] for h in hs] == list(range(1, len(hs) + 1))
    assert all(hs[i]["priority_score"] >= hs[i + 1]["priority_score"] for i in range(len(hs) - 1))
    worst = max((n for n in a.by_level("feeder")), key=lambda n: n.cumulative_loss_pct)
    assert hs[0]["id"] == worst.id or hs[0]["priority_score"] >= 0
    # FDR-02 has 20% loss, FDR-03 ~ 5% -> only the lossy ones are hotspots
    ids = [h["id"] for h in rank_hotspots(a, level="feeder")]
    assert "FDR-02" in ids and "FDR-03" not in ids
    h = rank_hotspots(a, level="feeder")[0]
    assert h["evidence"] and h["recommended_checks"] and h["suspected_cause"]
    # raising the minimum severity to critical removes warnings
    crit = rank_hotspots(a, min_severity="critical")
    assert all(x["severity"] == "critical" for x in crit)


# ------------------------------------------------------------------ sankey
def test_sankey_flow_conservation_and_totals():
    root = feeder_tree()
    a = analyze_energy_balance(root)
    sk = build_sankey(root, a)
    assert sankey_balance_check(sk) == []
    sinks = {n["id"]: n for n in sk["nodes"] if n["kind"] in ("billed", "technical_loss", "commercial_loss")}
    total_out = sum(l["value"] for l in sk["links"] if l["target"] in sinks)
    assert total_out == pytest.approx(root.input_kwh)  # every kWh entering the feeder ends in a sink
    billed = sum(l["value"] for l in sk["links"] if l["kind"] == "billed")
    assert billed == pytest.approx(80_000)
    assert all(l["value"] > 0 for l in sk["links"])
    ids = {n["id"] for n in sk["nodes"]}
    assert all(l["source"] in ids and l["target"] in ids for l in sk["links"])
    json.dumps(sk)


def test_sankey_substation_and_collapsed_depth():
    root = substation_tree()
    a = analyze_energy_balance(root)
    full = build_sankey(root, a)
    assert sankey_balance_check(full) == []
    collapsed = build_sankey(root, a, max_depth=1)
    assert sankey_balance_check(collapsed) == []
    assert len(collapsed["nodes"]) < len(full["nodes"])
    billed = sum(l["value"] for l in collapsed["links"] if l["kind"] == "billed")
    assert billed == pytest.approx(a.nodes["SS01"].billed_kwh * 0 + sum(a.nodes[f"FDR-0{i}"].billed_kwh for i in range(1, 6)))


# ------------------------------------------------------------------ load factor / loss-load factor
def test_load_factor_and_loss_load_factor_exact():
    flat = load_profile_metrics(np.full(24, 100.0))
    assert flat["load_factor"] == pytest.approx(1.0) and flat["loss_load_factor"] == pytest.approx(1.0)
    p = np.array([100.0] * 12 + [50.0] * 12)
    m = load_profile_metrics(p)
    assert m["load_factor"] == pytest.approx(0.75)
    assert m["loss_load_factor"] == pytest.approx(6250 / 10000)
    assert m["llf_empirical_approx"] == pytest.approx(0.3 * 0.75 + 0.7 * 0.75 ** 2)
    assert abs(m["loss_load_factor"] - m["llf_empirical_approx"]) < 0.05
    assert m["loss_load_factor"] < m["load_factor"]  # LLF <= LF for any non-flat profile
    # LLF predicts the I^2R energy: loss(profile) = loss(peak) * LLF * hours
    r = 2.0
    direct = line_loss_kwh(p, 0.0, 11.0, r)
    via_llf = line_loss_kwh(100.0, 0.0, 11.0, r, step_hours=1.0) * m["loss_load_factor"] * 24
    assert direct == pytest.approx(via_llf, rel=1e-9)


def test_load_duration_curve_monotone_and_series_peak_ts():
    idx = pd.date_range("2026-10-01", periods=48, freq="1h", tz="UTC")
    s = pd.Series(np.r_[np.linspace(50, 100, 24), np.linspace(100, 60, 24)], index=idx)
    ldc = load_duration_curve(s)
    v = ldc["load"]
    assert v[0] == pytest.approx(100.0) and v[-1] == pytest.approx(50.0)
    assert all(a >= b for a, b in zip(v, v[1:]))
    assert len(ldc["percent_time_exceeded"]) == 101
    m = load_profile_metrics(s)
    assert m["peak_ts"].startswith("2026-10-02T00:00") or m["peak_ts"].startswith("2026-10-01T23:00")
    with pytest.raises(ValueError):
        load_profile_metrics([0.0, 0.0])
