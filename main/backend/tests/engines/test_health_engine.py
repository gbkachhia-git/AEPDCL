import json
import math
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

import numpy as np
import pandas as pd
import pytest

from app.engines.health import (
    HealthConfig,
    ThermalParams,
    TransformerHealthInput,
    assess_transformer,
    faa,
    feqa,
    hot_spot_series,
    rank_assets,
    steady_state_hot_spot,
)

TZ = "Asia/Kolkata"


def loading_profile(days=14, peak_pct=70.0, base_pct=35.0, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-10-01", periods=days * 24, freq="1h", tz="UTC")
    h = idx.tz_convert(TZ).hour.values
    shape = 0.5 + 0.5 * np.exp(-0.5 * ((h - 20) / 2.5) ** 2)
    y = base_pct + (peak_pct - base_pct) * (shape - shape.min()) / (shape.max() - shape.min())
    return pd.Series(y + rng.normal(0, 1.0, len(idx)), index=idx)


def test_faa_matches_ieee_formula_reference_points():
    assert faa(110.0) == pytest.approx(1.0, abs=1e-12)
    assert faa(98.0) == pytest.approx(math.exp(15000 / 383 - 15000 / 371), rel=1e-12)
    assert faa(98.0) < 0.3 < faa(110.0) < 2 < faa(120.0)
    assert faa(140.0) == pytest.approx(17.2, rel=0.02)
    # monotonic
    t = np.arange(60, 160, 5.0)
    assert np.all(np.diff(faa(t)) > 0)


def test_steady_state_hot_spot_at_rated_load_is_110_at_30c_ambient():
    top, hot = steady_state_hot_spot(1.0, 30.0)
    assert float(top) == pytest.approx(85.0)
    assert float(hot) == pytest.approx(110.0)
    # 130% load: hotter, ageing much faster
    _, hot13 = steady_state_hot_spot(1.3, 30.0)
    assert float(hot13) > 125
    assert float(faa(hot13)) > 5
    # monotone in loading and ambient
    _, h1 = steady_state_hot_spot(0.6, 30.0)
    _, h2 = steady_state_hot_spot(0.6, 40.0)
    assert float(h2) - float(h1) == pytest.approx(10.0)


def test_hot_spot_series_lags_step_change_in_load():
    idx = pd.date_range("2026-10-01", periods=48, freq="1h", tz="UTC")
    load = pd.Series(50.0, index=idx)
    load.iloc[10:] = 120.0
    tr = hot_spot_series(load, 30.0, ThermalParams(tau_to_h=3.0))
    ss = steady_state_hot_spot(1.2, 30.0)[0]
    assert tr["top_oil_c"].iloc[10] < float(ss) - 5  # has not yet reached steady state right after the step
    assert tr["top_oil_c"].iloc[-1] == pytest.approx(float(ss), abs=0.5)  # converges
    tr0 = hot_spot_series(load, 30.0, ThermalParams(tau_to_h=0))
    assert tr0["top_oil_c"].iloc[10] == pytest.approx(float(ss), abs=1e-6)


def test_feqa_is_time_weighted():
    idx = pd.date_range("2026-10-01", periods=24, freq="1h", tz="UTC")
    hs = pd.Series(98.0, index=idx)
    hs.iloc[:12] = 110.0  # half the time at FAA=1, half at FAA(98)
    r = feqa(hs)
    assert r["feqa"] == pytest.approx(0.5 * 1.0 + 0.5 * float(faa(98.0)), rel=0.05)
    assert r["loss_of_life_h"] == pytest.approx(r["feqa"] * r["period_h"])


def test_healthy_transformer_scores_high_and_low_risk():
    inp = TransformerHealthInput("DT-0001", 315, age_years=6, loading_pct=loading_profile(peak_pct=65), ambient_c=30.0,
                                 outage_count_12m=0, fault_count_12m=0)
    r = assess_transformer(inp)
    assert r.data_class == "calculated"
    assert r.score >= 85 and r.risk_class == "low"
    assert r.feqa < 0.5
    assert r.remaining_life["indicative"] is True and r.remaining_life["years"] > 15
    assert r.data_completeness_pct >= 80
    json.dumps(r.to_dict())


def test_stressed_old_transformer_is_critical_with_explanations():
    ld = loading_profile(peak_pct=138, base_pct=70, seed=2)
    oil = pd.Series(70 + 0.25 * (ld.values - 70) + 12, index=ld.index)  # measured oil temp tracking load
    inp = TransformerHealthInput("DT-0042", 200, age_years=29, loading_pct=ld, oil_temp_c=oil, ambient_c=38.0,
                                 outage_count_12m=4, fault_count_12m=1, consumers_affected=480, criticality=1.5)
    r = assess_transformer(inp)
    assert r.risk_class in ("critical", "high") and r.score < 50
    # hot-spot ~140 degC at the evening peak (FAA ~17) but ~96 degC for most hours (FAA ~0.2) -> time-weighted FEQA ~2.7
    assert 2.0 < r.feqa < 5.0
    assert r.remaining_life["years"] < 1.5  # already beyond the 25-year design life
    drivers = [d["component"] for d in r.drivers]
    assert "thermal_ageing" in drivers or "loading_stress" in drivers
    assert any("Reduce loading" in x for x in r.recommendations)
    assert any("oil sampling" in x for x in r.recommendations)
    assert len(r.drivers) <= 3 and all(d["explanation"] for d in r.drivers)


def test_score_decreases_monotonically_with_loading():
    scores = []
    for pk in (50, 80, 100, 120, 140):
        r = assess_transformer(TransformerHealthInput("X", 500, 10, loading_pct=loading_profile(peak_pct=pk, base_pct=pk * 0.5), ambient_c=32.0))
        scores.append(r.score)
    assert all(a > b for a, b in zip(scores, scores[1:])), scores


def test_measured_winding_temp_overrides_model():
    ld = loading_profile(peak_pct=60)
    wind = pd.Series(130.0, index=ld.index)  # measured hot-spot far hotter than loading suggests
    a = assess_transformer(TransformerHealthInput("A", 500, 8, loading_pct=ld, ambient_c=30.0))
    b = assess_transformer(TransformerHealthInput("A", 500, 8, loading_pct=ld, winding_temp_c=wind, ambient_c=30.0))
    assert b.feqa > 6 * a.feqa
    comp = {c.name: c for c in b.components}["thermal_ageing"]
    assert "measured winding" in comp.metrics["source"]


def test_partial_data_reports_completeness_and_still_scores():
    r = assess_transformer(TransformerHealthInput("DT-9", 100, age_years=22))
    assert r.score > 0 and r.data_completeness_pct < 60
    assert r.feqa is None and r.remaining_life["confidence"] == "low"
    assert any("low confidence" in w for w in r.warnings)
    with pytest.raises(ValueError):
        assess_transformer(TransformerHealthInput("none", 100, age_years=None))  # type: ignore[arg-type]


def test_single_catastrophic_component_forces_high_risk():
    ld = loading_profile(peak_pct=45, base_pct=25)
    inp = TransformerHealthInput("PT", 8000, age_years=2, kind="power", loading_pct=ld, ambient_c=25.0,
                                 outage_count_12m=0, fault_count_12m=4)  # new, lightly loaded - but 4 faults
    cfg = HealthConfig()
    r = assess_transformer(inp, cfg)
    rel = {c.name: c for c in r.components}["reliability"]
    assert rel.score < 25
    assert r.risk_class in ("high", "critical")
    assert any("risk raised" in w for w in r.warnings) or r.risk_class == "critical"


def test_power_transformer_tap_changer_component():
    ld = loading_profile(days=10, peak_pct=70)
    busy = assess_transformer(TransformerHealthInput("P1", 10000, 12, kind="power", loading_pct=ld, ambient_c=30, tap_changer_operations=1500))
    quiet = assess_transformer(TransformerHealthInput("P2", 10000, 12, kind="power", loading_pct=ld, ambient_c=30, tap_changer_operations=60))
    tc = lambda r: {c.name: c for c in r.components}["tap_changer"].score
    assert tc(busy) < tc(quiet)
    # distribution transformers never get a tap-changer component
    d = assess_transformer(TransformerHealthInput("D", 200, 5, loading_pct=ld, tap_changer_operations=500))
    assert "tap_changer" not in {c.name for c in d.components}


def test_weights_renormalise_to_one():
    r = assess_transformer(TransformerHealthInput("W", 200, 10, loading_pct=loading_profile(), ambient_c=30.0, outage_count_12m=1, fault_count_12m=0))
    assert sum(c.weight for c in r.components) == pytest.approx(1.0, abs=1e-3)


def test_rank_assets_orders_by_priority_and_criticality():
    mk = lambda i, pk, age, crit: assess_transformer(TransformerHealthInput(i, 315, age, loading_pct=loading_profile(peak_pct=pk, base_pct=pk * .5, seed=hash(i) % 7),
                                                                              ambient_c=33.0, criticality=crit, consumers_affected=int(crit * 100)))
    rs = [mk("DT-A", 60, 5, 1.0), mk("DT-B", 130, 28, 1.0), mk("DT-C", 100, 18, 1.0)]
    ranked = rank_assets(rs)
    assert [r["asset_id"] for r in ranked] == ["DT-B", "DT-C", "DT-A"]
    assert [r["rank"] for r in ranked] == [1, 2, 3]
    assert ranked[0]["priority_index"] > ranked[2]["priority_index"]
    # a heavily-critical but mildly unhealthy asset can outrank a worse low-criticality one
    rs2 = [mk("DT-D", 105, 20, 1.0), mk("DT-E", 100, 18, 6.0)]
    assert rank_assets(rs2)[0]["asset_id"] == "DT-E"
    assert rank_assets(rs2, use_criticality=False)[0]["asset_id"] == "DT-D"
