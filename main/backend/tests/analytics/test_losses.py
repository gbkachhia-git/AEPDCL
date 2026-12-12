"""Loss analytics: every number is recomputed here by hand from the fixture constants (conftest.py), independent of the implementation."""
from __future__ import annotations

import math
from datetime import timedelta

import numpy as np
import pytest

from tests.analytics.conftest import (BASE, DT_FEEDER, LOSS, METER_DT, METER_KW, Q_FACTOR, V_DT, V_FEEDER, expected_powers)

HRS = 24  # window: BASE+5h .. BASE+29h


def S(p):
    return math.hypot(p, Q_FACTOR * p)


def line_kw(p, r, v):
    return (p ** 2 + (Q_FACTOR * p) ** 2) * r / (v ** 2 * 1000.0)


def bundle(db, rng="24h"):
    from app.modules.analytics import losses as L
    return L.get_bundle(db, None, rng)


def test_window_is_whole_hours_and_clamped_to_data(db, mini):
    mini()
    b = bundle(db)
    assert b.window.hours == HRS
    assert b.window.t1 == BASE + timedelta(hours=29) and b.window.t0 == BASE + timedelta(hours=5)
    assert b.window.coverage_pct == 100.0
    b30 = bundle(db, "7d")                      # asks 168 h, only ~28 h exist -> reported, never silently extended
    assert b30.window.hours < 30 and b30.window.coverage_pct < 25
    assert any("covered by stored telemetry" in w for w in b30.window.warnings)


def test_interpolation_is_exact_between_samples(db, mini):
    from app.modules.analytics import windows as W
    p = mini()
    w = W.resolve_window(db, "24h", None, None, ("feeder", "smart_meter"))
    regs = W.interpolate_registers(db, ["FDR-A", "MTR-1"], w.boundaries, "energy_kwh", 3.0)
    for k, bt in enumerate(w.boundaries):
        h = (bt - BASE).total_seconds() / 3600
        assert regs.loc["FDR-A", k] == pytest.approx(p["p_f"]["FDR-A"] * h, rel=1e-9)     # boundaries are NOT on sample times
        assert regs.loc["MTR-1", k] == pytest.approx(METER_KW["MTR-1"] * h, rel=1e-9)
    e = W.hourly_energy(regs)
    assert np.allclose(e.loc["FDR-A"].to_numpy(), p["p_f"]["FDR-A"])


def test_energy_balance_matches_hand_calculation(db, mini):
    p = mini(ratios={"MTR-1": 0.90})
    b = bundle(db)
    n = b.analysis.nodes
    p_dt, p_f, p_sub = p["p_dt"], p["p_f"], p["p_sub"]
    # ---- measured energies
    assert n["SS-T"].input_kwh == pytest.approx(p_sub * HRS, rel=1e-9)
    for f in ("FDR-A", "FDR-B"):
        assert n[f].input_kwh == pytest.approx(p_f[f] * HRS, rel=1e-9)
    for d in p_dt:
        assert n[d].input_kwh == pytest.approx(p_dt[d] * HRS, rel=1e-9)
        assert n[d].output_kwh == pytest.approx(sum(METER_KW[m] for m in METER_DT if METER_DT[m] == d) * HRS, rel=1e-9)
    # ---- billed = metered x ratio
    billed = sum(METER_KW[m] * HRS * (0.90 if m == "MTR-1" else 1.0) for m in METER_KW)
    assert n["NETWORK"].billed_kwh == pytest.approx(billed, rel=1e-9)
    # ---- technical (nameplate / section I2R / PTR), hours = 24
    tech_dt = {d: 1.0 * HRS + 5.0 * (S(p_dt[d]) / 500.0) ** 2 * HRS for d in p_dt}
    for d in p_dt:
        assert n[d].technical_own_kwh == pytest.approx(tech_dt[d], rel=1e-9)
    pa_dt1, pa_dt2, pb = p_dt["DT-A1"], p_dt["DT-A2"], p_dt["DT-B1"]
    v1, v2, vb = (V_FEEDER + V_DT) / 2, V_DT, (V_FEEDER + V_DT) / 2
    line_a = (line_kw(pa_dt1 + pa_dt2, 2.0 * 0.5, v1) + line_kw(pa_dt2, 3.0 * 0.5, v2)) * HRS
    line_b = line_kw(pb, 1.0 * 0.5, vb) * HRS
    assert n["FDR-A"].technical_own_kwh == pytest.approx(line_a, rel=1e-9)
    assert n["FDR-B"].technical_own_kwh == pytest.approx(line_b, rel=1e-9)
    p_ptr = sum(p_f.values())
    tech_ptr = 8.0 * HRS + 44.0 * (S(p_ptr) / 8000.0) ** 2 * HRS
    assert n["SS-T"].technical_own_kwh == pytest.approx(tech_ptr, rel=1e-9)
    tech_total = sum(tech_dt.values()) + line_a + line_b + tech_ptr
    net = n["NETWORK"]
    assert net.technical_cum_kwh == pytest.approx(tech_total, rel=1e-9)
    # ---- derived
    total_loss = p_sub * HRS - billed
    assert net.cumulative_loss_kwh == pytest.approx(total_loss, rel=1e-9)
    assert net.commercial_loss_kwh == pytest.approx(total_loss - tech_total, rel=1e-9)
    assert net.atc_loss_pct == pytest.approx((1 - billed / (p_sub * HRS)) * 100, rel=1e-9)
    assert net.cumulative_loss_kwh == pytest.approx(net.technical_cum_kwh + net.commercial_loss_kwh, rel=1e-12)   # engine identity
    # measured stage losses
    assert n["SS-T"].stage_loss_kwh == pytest.approx((p_sub - sum(p_f.values())) * HRS, rel=1e-9)
    assert n["FDR-A"].stage_loss_kwh == pytest.approx((p_f["FDR-A"] - pa_dt1 - pa_dt2) * HRS, rel=1e-9)
    # ---- validation block reports estimator vs measured honestly
    assert b.validation["ptr_stage"]["measured_kwh"] == pytest.approx((p_sub - p_ptr) * HRS, abs=0.1)
    assert b.validation["transformer_loss_data"]["nameplate"] == 4


def test_vectorised_line_loss_equals_engine_function():
    from app.engines.losses import line_loss_kwh
    from app.modules.analytics.losses import section_loss_kwh_per_hour
    rng = np.random.default_rng(1)
    P, Q = rng.uniform(100, 900, 24), rng.uniform(10, 400, 24)
    mine = float(section_loss_kwh_per_hour(P, Q, 2.3, 11.0).sum())
    assert mine == pytest.approx(line_loss_kwh(P, Q, 11.0, 2.3, 1.0), rel=1e-12)


def test_sankey_conserves_energy(db, mini):
    from app.engines.losses import sankey_balance_check
    from app.modules.analytics import losses as L
    mini(ratios={"MTR-1": 0.9})
    b = bundle(db)
    for scope, depth in ((None, 1), (None, 2), ("zone:Z1", 2), ("substation:SS-T", 3), ("feeder:FDR-A", 1)):
        sk = L.sankey_for(b, scope, depth)
        assert sankey_balance_check(sk) == []
        root_in = {None: b.analysis.nodes["NETWORK"].input_kwh, "zone:Z1": b.analysis.nodes["NETWORK"].input_kwh}.get(scope)
        if root_in:
            sinks = {l["target"] for l in sk["links"]} - {l["source"] for l in sk["links"]}
            assert sum(l["value"] for l in sk["links"] if l["target"] in sinks) == pytest.approx(root_in, rel=1e-3)


def test_missing_billing_is_unknown_not_invented(db, mini):
    mini(billing=False)
    b = bundle(db)
    net = b.analysis.nodes["NETWORK"]
    assert net.billed_kwh is None and net.commercial_loss_kwh is None and net.atc_loss_pct is None
    assert net.technical_cum_kwh is not None                      # technical estimate still available
    assert any("billing" in w.lower() for w in b.warnings)
    assert net.severity == "unknown"


def test_register_reset_degrades_instead_of_faking(db, mini):
    mini(reset_meter="MTR-4")                                     # a meter counter restarts inside the window
    b = bundle(db)
    n = b.analysis.nodes
    assert n["DT-B1"].output_kwh is None and "some_meters_missing_energy" in b.nodes["DT-B1"].meta["flags"]
    assert n["NETWORK"].billed_kwh is None                        # billed is unknown as soon as one meter is, never a partial sum


def test_supply_interruption_caps_billing_and_excludes_theft_flag(db, mini):
    from app.modules.analytics.screens import theft_screens
    p = mini(outage_dt="DT-A2", outage_hours=(10, 16))            # DT dead 6 h; its meter register keeps counting
    b = bundle(db)
    ex = b.extra["DT-A2"]
    assert ex["dead_hours"] == 6 and ex["capped_to_supply"] is True
    assert ex["meters_raw_kwh"] > b.analysis.nodes["DT-A2"].input_kwh
    assert b.analysis.nodes["DT-A2"].billed_kwh <= b.analysis.nodes["DT-A2"].input_kwh + 1e-6
    assert any("capped at the energy supplied" in w for w in b.warnings)
    sc = theft_screens(b)
    assert any(x["dt_id"] == "DT-A2" for x in sc["dt_interrupted"])
    assert not any(x["dt_id"] == "DT-A2" for x in sc["dt_unexplained"])


def test_theft_screens_flag_billing_shortfall_and_low_consumption(db, mini):
    from app.modules.analytics.screens import theft_screens
    mini(ratios={"MTR-1": 0.85})
    from app.models.assets import Consumer
    db.query(Consumer).filter_by(meter_id="MTR-2").update({"connected_load_kw": 5000.0})      # 50 kW avg on 5 MW connected = 1 %
    db.commit()
    from app.modules.analytics import losses as L
    L.clear_bundles()
    sc = theft_screens(bundle(db))
    short = {x["meter_id"]: x for x in sc["billing_shortfall"]}
    assert set(short) == {"MTR-1"}
    assert short["MTR-1"]["unbilled_kwh_window"] == pytest.approx(METER_KW["MTR-1"] * HRS * 0.15, rel=1e-6)
    low = {x["meter_id"] for x in sc["low_consumption"]}
    assert "MTR-2" in low and "MTR-1" not in low
    assert sc["data_class"] == "ai_inferred" and "not proof" in sc["caveat"]


def test_regions_hotspots_and_ranking_math(db, mini):
    from app.engines.losses import rank_hotspots
    from app.modules.analytics import losses as L
    mini(ratios={"MTR-4": 0.70})                                   # 30 % billing gap on feeder B only
    b = bundle(db)
    z = L.regions(b, "zone")
    assert len(z) == 1 and z[0]["id"] == "Z1"
    assert z[0]["input_kwh"] == pytest.approx(b.analysis.nodes["SS-T"].input_kwh)
    fb, fa = b.analysis.nodes["FDR-B"], b.analysis.nodes["FDR-A"]
    assert fb.cumulative_loss_pct > 25 and fa.cumulative_loss_pct < 6
    hs = rank_hotspots(b.analysis, level="feeder", top_n=5)
    assert hs and hs[0]["id"] == "FDR-B" and hs[0]["severity"] == "critical"


def test_load_factor_matches_hand_calculation(db, mini):
    from app.modules.analytics import losses as L
    p = mini()
    b = bundle(db)
    lf = L.load_factor(db, b, "network")
    # constant load -> load factor 1, loss-load factor 1
    assert lf["metrics"]["load_factor"] == pytest.approx(1.0, rel=1e-9)
    assert lf["metrics"]["loss_load_factor"] == pytest.approx(1.0, rel=1e-9)
    assert lf["metrics"]["peak"] == pytest.approx(p["p_sub"], rel=1e-9)


def test_trend_balances_per_hour(db, mini):
    from app.modules.analytics import losses as L
    p = mini(ratios={"MTR-1": 0.9})
    t = L.trend(bundle(db), "hour")
    assert len(t["points"]) == HRS and t["assets_included"] == {"substations": 1, "feeders": 2, "dts": 3, "meters": 4}
    pt = t["points"][3]
    delivered = sum(METER_KW.values())
    assert pt["input_kwh"] == pytest.approx(p["p_sub"], rel=1e-9)
    assert pt["delivered_kwh"] == pytest.approx(delivered, rel=1e-9)
    assert pt["loss_kwh"] == pytest.approx(p["p_sub"] - delivered, rel=1e-9)
    assert pt["ptr_stage_kwh"] + pt["ht_line_stage_kwh"] + pt["dt_lt_stage_kwh"] == pytest.approx(pt["loss_kwh"], rel=1e-9)
    day = L.trend(bundle(db), "day")
    assert sum(x["input_kwh"] for x in day["points"]) == pytest.approx(p["p_sub"] * HRS, rel=1e-9)
