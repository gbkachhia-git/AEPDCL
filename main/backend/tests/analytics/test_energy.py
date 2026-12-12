"""Source-wise energy analytics: hand-computed expectations from the deterministic mini network."""
from __future__ import annotations

import pytest

from tests.analytics.conftest import BASE, METER_KW

HRS = 24


def mix(db, **kw):
    from app.modules.analytics import energy as EN
    return EN.source_mix(db, None, kw.pop("rng", "24h"), None, None, kw.pop("scope", None))


def test_source_mix_totals_and_cost_hand_calculation(db, mini):
    p = mini(solar=True)
    m = mix(db)
    t = m["totals"]
    grid, solar, dis, chg = p["p_sub"] * HRS, 50.0 * HRS, 20.0 * HRS, 10.0 * HRS
    assert t["grid_kwh"] == pytest.approx(grid, rel=1e-9)
    assert t["solar_kwh"] == pytest.approx(solar, rel=1e-9)
    assert t["bess_discharge_kwh"] == pytest.approx(dis, rel=1e-9) and t["bess_charge_kwh"] == pytest.approx(chg, rel=1e-9)
    assert t["demand_served_kwh"] == pytest.approx(grid + solar + dis - chg, rel=1e-9)
    gross = grid + solar + dis
    assert sum(x["share_pct"] for x in m["mix"]) == pytest.approx(100.0, rel=1e-9)
    assert m["mix"][1]["share_pct"] == pytest.approx(solar / gross * 100, rel=1e-9)
    cost = grid * 5.5 + solar * 3.2 + dis * 6.0                 # default ASSUMED tariffs
    assert m["cost"]["total_rs"] == pytest.approx(cost, rel=1e-9)
    assert m["cost"]["blended_rs_per_kwh"] == pytest.approx(cost / gross, rel=1e-9)
    assert any("ASSUMPTIONS" in w for w in m["warnings"])        # tariffs are labelled as assumptions
    # timeline and hourly profile re-add to the totals
    assert sum(x["grid"] for x in m["timeline"]["points"]) == pytest.approx(grid, rel=1e-9)
    assert sum(x["solar"] for x in m["timeline"]["points"]) == pytest.approx(solar, rel=1e-9)
    assert len(m["hourly_profile_ist"]) == 24
    assert sum(x["grid"] for x in m["hourly_profile_ist"]) == pytest.approx(grid / HRS * 24, rel=1e-9)


def test_tariffs_are_configurable(db, mini, monkeypatch):
    from app.modules.analytics import energy as EN
    mini(solar=True)
    real = EN.ss.get_setting
    monkeypatch.setattr(EN.ss, "get_setting", lambda k, d=None: 7.0 if k == "energy.tariff.grid_rs_per_kwh" else real(k, d))
    m = mix(db)
    assert m["cost"]["tariffs_assumed"]["grid"] == 7.0
    assert m["cost"]["total_rs"] == pytest.approx(m["totals"]["grid_kwh"] * 7.0 + 1200 * 3.2 + 480 * 6.0, rel=1e-9)


def test_scopes_feeder_zone_substation(db, mini):
    p = mini(solar=True)
    f = mix(db, scope="feeder:FDR-A")
    assert f["totals"]["grid_kwh"] == pytest.approx(p["p_f"]["FDR-A"] * HRS, rel=1e-9)
    assert f["totals"]["solar_kwh"] == pytest.approx(50 * HRS, rel=1e-9)         # solar is hosted on FDR-A
    assert f["totals"]["bess_discharge_kwh"] == 0                              # BESS sits at the substation, not on the feeder
    fb = mix(db, scope="feeder:FDR-B")
    assert fb["totals"]["solar_kwh"] == 0
    z, s, n = mix(db, scope="zone:Z1"), mix(db, scope="substation:SS-T"), mix(db)
    for k in ("grid_kwh", "solar_kwh", "bess_discharge_kwh"):
        assert z["totals"][k] == pytest.approx(n["totals"][k]) == pytest.approx(s["totals"][k])


def test_unknown_scope_rejected(db, mini):
    from app.core.errors import ApiError
    mini()
    with pytest.raises(ApiError) as e:
        mix(db, scope="substation:NOPE")
    assert e.value.code == "unknown_scope"


def test_period_table_never_claims_more_history_than_exists(db, mini):
    from app.modules.analytics import energy as EN
    mini(solar=True)
    t = EN.period_table(db, None)
    by = {x["period"]: x for x in t["periods"]}
    assert by["24h"]["window"]["coverage_pct"] == 100.0
    assert by["7d"]["window"]["hours"] == 24 + 4 or by["7d"]["window"]["hours"] < 30        # only ~28 h exist
    assert by["7d"]["window"]["coverage_pct"] < 25
    assert any("covered by stored telemetry" in w for w in by["7d"]["warnings"])
    assert by["ytd"]["window"]["coverage_pct"] < 2


def test_der_performance_and_reverse_flow(db, mini):
    from app.modules.analytics import energy as EN
    mini(solar=True)
    d = EN.der_performance(db, None, "24h", None, None, None)
    sol = next(i for i in d["items"] if i["asset_id"] == "SOL-T")
    assert sol["energy_kwh"] == pytest.approx(50 * HRS, rel=1e-9)
    assert sol["capacity_factor_pct"] == pytest.approx(50 * HRS / (100.0 * HRS) * 100, rel=1e-9)         # 50 kW on 100 kW
    assert d["reverse_flow"][0]["feeder_id"] == "FDR-A" and d["reverse_flow"][0]["reverse_hours"] == 0   # P > 0 always
    assert sol["self_consumption_lower_bound_kwh"] == pytest.approx(sol["energy_kwh"])


def test_consumption_by_category_from_billing(db, mini):
    from app.modules.analytics import energy as EN
    mini(ratios={"MTR-1": 0.8})
    c = EN.consumption_by_category(db, None, None)
    assert c["totals"]["metered_kwh"] == pytest.approx(4000.0) and c["totals"]["billed_kwh"] == pytest.approx(3800.0)
    res = next(x for x in c["by_category"] if x["category"] == "residential")
    assert res["consumers"] == 4 and res["billing_efficiency_pct"] == pytest.approx(95.0)


def test_missing_register_types_are_reported(db, mini):
    from app.core.errors import ApiError
    from app.modules.analytics import windows as W
    mini()
    with pytest.raises(ApiError) as e:
        W.resolve_window(db, "24h", None, None, ("substation", "wind"))
    assert e.value.code == "no_energy_data"
