"""Forecast / overload / anomaly / health: synthetic seasonal data relative to 'now'; honest limited-history behaviour."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

UTC = timezone.utc


def hour_now():
    return datetime.now(UTC).replace(minute=0, second=0, microsecond=0)


def seasonal(n_hours, base=1000.0, amp=0.35, noise=0.01, seed=0, weekend=0.9):
    """Daily double-ish profile in IST + weekend dip + small noise; index = hours ending at the last full hour."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(end=hour_now() - timedelta(hours=1), periods=n_hours, freq="1h", tz=UTC)
    loc = idx.tz_convert("Asia/Kolkata")
    shape = 1 + amp * np.sin(2 * np.pi * (loc.hour - 8) / 24) + 0.15 * np.sin(4 * np.pi * (loc.hour - 3) / 24)
    wk = np.where(loc.dayofweek >= 5, weekend, 1.0)
    return pd.Series(base * shape * wk * (1 + rng.normal(0, noise, n_hours)), index=idx)


@pytest.fixture()
def world(db):
    """Assets for the forecast tests; telemetry is added per test through `put`."""
    from app.models.assets import Asset, OrgUnit
    from app.modules.telemetry import repository as repo

    z = OrgUnit(unit_id="ZF", name="Zone F", level="zone")
    db.add(z); db.flush()
    A = lambda aid, t, **kw: Asset(asset_id=aid, asset_type=t, name=aid, org_unit_id=z.id, substation_id="SS-F", **kw)
    db.add_all([A("SS-F", "substation", attrs={"zone": "ZF"}), A("FDR-F1", "feeder", feeder_id="FDR-F1", rated_a=400),
                A("FDR-F2", "feeder", feeder_id="FDR-F2", rated_a=400), A("FDR-F3", "feeder", feeder_id="FDR-F3", rated_a=400),
                A("DT-F1", "distribution_transformer", feeder_id="FDR-F1", rated_kva=500, attrs={"n_consumers": 10}),
                A("DT-F2", "distribution_transformer", feeder_id="FDR-F1", rated_kva=500, attrs={"n_consumers": 40}),
                A("PTR-F1", "power_transformer", rated_kva=8000, attrs={"section": "A"})])
    db.commit()

    def put(aid, atype, series: pd.Series, **fields):
        rows = []
        for t, v in series.items():
            r = {"asset_id": aid, "asset_type": atype, "ts": t.to_pydatetime(), "quality": "good", "origin": "test"}
            for k, f in fields.items():
                r[k] = f(t, v) if callable(f) else f
            rows.append(r)
        assert repo.bulk_insert(db, rows) == len(rows)

    return put


def test_limited_history_uses_labelled_fallback(db, world):
    from app.modules.analytics import forecasting as FC
    world("SS-F", "substation", seasonal(5 * 24), p_kw=lambda t, v: v, loading_pct=50.0)
    r = FC.run_forecast(db, None, "network", "p_kw", 24)
    assert r["method"] == "seasonal_profile_projection" and r["validated"] is False and r["confidence"] == "low"
    assert any("Limited history" in w for w in r["warnings"])
    assert r["train_window"]["days"] == pytest.approx(5.0, abs=0.2)
    pts = r["points"]
    assert len(pts) == 24 and all(math.isfinite(p["yhat"]) and p["lower"] <= p["yhat"] <= p["upper"] for p in pts)
    assert r["metrics"]["basis"] == "leave-one-day-out" and r["metrics"]["mape_pct"] < 8
    assert r["scope"]["label"] and r["history"] and r["data_class"] == "forecast"


def test_fallback_holdout_accuracy_and_interval_coverage():
    """Out-of-sample: fit on 6 days, predict the 7th; seasonal data with 1 % noise."""
    from app.modules.analytics.forecasting import profile_forecast
    s = seasonal(8 * 24, noise=0.01, weekend=1.0)
    train, test = s.iloc[: 7 * 24], s.iloc[7 * 24: 8 * 24]
    f = profile_forecast(train, 24)
    y = np.array([p["yhat"] for p in f["points"]])
    lo = np.array([p["lower"] for p in f["points"]]); hi = np.array([p["upper"] for p in f["points"]])
    mape = float(np.mean(np.abs(y - test.to_numpy()) / test.to_numpy()) * 100)
    assert mape < 4.0
    assert float(np.mean((test.to_numpy() >= lo) & (test.to_numpy() <= hi))) >= 0.8


def test_too_little_history_is_refused(db, world):
    from app.core.errors import ApiError
    from app.modules.analytics import forecasting as FC
    world("SS-F", "substation", seasonal(30), p_kw=lambda t, v: v)
    with pytest.raises(ApiError) as e:
        FC.run_forecast(db, None, "network", "p_kw", 24)
    assert e.value.code == "insufficient_history"


def test_validated_engine_is_used_with_14_plus_days(db, world):
    from app.modules.analytics import forecasting as FC
    world("SS-F", "substation", seasonal(16 * 24, seed=3), p_kw=lambda t, v: v)
    r = FC.run_forecast(db, None, "network", "p_kw", 24)
    assert r["validated"] is True and r["method"] != "seasonal_profile_projection"
    assert r["metrics"] and len(r["points"]) == 24 and all(math.isfinite(p["yhat"]) for p in r["points"])


def test_overload_screen_flags_predicted_crossing_and_ignores_healthy(db, world):
    from app.modules.analytics import forecasting as FC
    n = 5 * 24
    base = seasonal(n, base=60.0, amp=0.5, noise=0.005, weekend=1.0)          # peaks ~ 90 % of the time-profile maximum
    hot = base * (112.0 / base.max())                                          # DT-F2 peaks ~112 % of rating every evening
    cool = base * (55.0 / base.max())
    world("DT-F1", "distribution_transformer", cool, loading_pct=lambda t, v: v, p_kw=50.0)
    world("DT-F2", "distribution_transformer", hot, loading_pct=lambda t, v: v, p_kw=90.0)
    r = FC.overload_screen(db, None, 24)
    ids = {i["asset_id"]: i for i in r["items"]}
    assert "DT-F2" in ids and ids["DT-F2"]["risk_level"] == "high" and ids["DT-F2"]["first_crossing_ts"]
    assert "DT-F1" not in ids
    assert ids["DT-F2"]["validated"] is False and ids["DT-F2"]["confidence"] == "low"
    assert any("Limited history" in w for w in r["warnings"])
    assert r["closest_to_limit"][0]["asset_id"] == "DT-F2"
    assert ids["DT-F2"]["recommended_action"] and ids["DT-F2"]["data_class"] == "forecast"


def test_anomaly_scan_flags_voltage_step_and_not_stable(db, world):
    from app.modules.analytics import forecasting as FC
    n = 5 * 24
    stable = seasonal(n, base=1.0, amp=0.01, noise=0.001, weekend=1.0)
    step = stable.copy()
    step.iloc[-12:] -= 0.09                                                    # sustained 0.09 pu sag over the last 12 h
    world("FDR-F2", "feeder", stable, v_pu=lambda t, v: v)
    world("FDR-F3", "feeder", step, v_pu=lambda t, v: v)
    r = FC.anomaly_scan(db, None, "voltage")
    flagged = {i["asset_id"]: i for i in r["items"]}
    assert "FDR-F3" in flagged and "FDR-F2" not in flagged
    assert flagged["FDR-F3"]["data_class"] == "ai_inferred" and flagged["FDR-F3"]["explanation"]
    assert flagged["FDR-F3"]["confidence"] == "low" and any("Limited history" in w for w in r["warnings"])


def test_health_ranks_hot_overloaded_transformer_worse(db, world):
    from app.modules.analytics import forecasting as FC
    n = 5 * 24
    world("DT-F1", "distribution_transformer", seasonal(n, base=40.0, amp=0.2, weekend=1.0), loading_pct=lambda t, v: v, temp_c=60.0, winding_temp_c=70.0)
    world("DT-F2", "distribution_transformer", seasonal(n, base=130.0, amp=0.1, weekend=1.0), loading_pct=lambda t, v: v, temp_c=108.0, winding_temp_c=140.0)
    r = FC.health_scan(db, None, "distribution")
    by = {i["asset_id"]: i for i in r["items"]}
    assert by["DT-F2"]["score"] < by["DT-F1"]["score"] - 15
    assert by["DT-F2"]["risk_class"] in ("medium", "high", "critical") and by["DT-F1"]["risk_class"] == "low"
    assert r["items"][0]["asset_id"] == "DT-F2"                                # ranked first (most urgent)
    d = r["details"]["DT-F2"]
    assert {c["name"] for c in d["components"]} >= {"thermal_ageing", "loading_stress", "temperature"} and d["remaining_life"]["indicative"] is True
    assert any("age assumed" in w for w in by["DT-F1"]["warnings"] + r["warnings"])        # unknown install date is disclosed
    assert any("heuristics" in w for w in r["warnings"])


def test_network_scope_sums_substations(db, world):
    from app.models.assets import Asset
    from app.modules.analytics import forecasting as FC
    from app.modules.analytics.network import load_net
    org = db.query(Asset).filter_by(asset_id="SS-F").one().org_unit_id
    db.add(Asset(asset_id="SS-G", asset_type="substation", name="SS-G", org_unit_id=org, attrs={"zone": "ZF"}))
    db.commit()
    a, b = seasonal(3 * 24, base=500.0, noise=0), seasonal(3 * 24, base=300.0, noise=0)
    world("SS-F", "substation", a, p_kw=lambda t, v: v)
    world("SS-G", "substation", b, p_kw=lambda t, v: v)
    t1 = hour_now()
    s, meta = FC.scope_series(db, load_net(db, None), "network", "p_kw", t1 - timedelta(days=3), t1)
    assert np.allclose(s.to_numpy(), (a + b).to_numpy()[-len(s):], rtol=1e-9) and meta["n_assets"] == 2
