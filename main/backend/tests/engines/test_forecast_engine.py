import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

import numpy as np
import pandas as pd
import pytest

from app.engines.forecast import ForecastConfig, InsufficientDataError, forecast_load, predict_overload

TZ = "Asia/Kolkata"


def make_load(days=56, seed=1, peak=800.0, noise=0.03, trend_per_day=0.0004, start="2026-08-03", temp=None, freq="1h"):
    """Residential/commercial feeder-like load: morning + evening peaks, weekend dip, slow trend, AR(1) noise."""
    rng = np.random.default_rng(seed)
    n = days * 24 if freq == "1h" else days * 96
    idx = pd.date_range(start, periods=n, freq=freq, tz=TZ).tz_convert("UTC")
    loc = idx.tz_convert(TZ)
    h = loc.hour.values + loc.minute.values / 60
    shape = 0.45 + 0.25 * np.exp(-0.5 * ((h - 8.5) / 1.8) ** 2) + 0.55 * np.exp(-0.5 * ((h - 20) / 2.2) ** 2) + 0.12 * np.exp(-0.5 * ((h - 13) / 2.5) ** 2)
    shape = shape / shape.max()
    wk = np.where(loc.day_of_week.values >= 5, 0.88, 1.0)
    trend = 1 + trend_per_day * (np.arange(n) / (24 if freq == "1h" else 96))
    eps = np.zeros(n)
    for i in range(1, n):
        eps[i] = 0.6 * eps[i - 1] + rng.normal(0, noise)
    y = peak * shape * wk * trend * (1 + eps)
    if temp is not None:
        y = y + temp(idx)
    return pd.Series(y, index=idx, name="p_kw")


def test_forecast_accuracy_and_calibration():
    s = make_load(days=56)
    res = forecast_load(s, ForecastConfig(horizon_h=24))
    d = res.to_dict()
    assert d["data_class"] == "forecast"
    assert len(d["points"]) == 24
    assert d["train_window"]["points"] == 56 * 24
    assert d["method"] and d["model"]
    m = d["metrics"]
    # out-of-sample back-test on held-out block, noise is 3 % AR(1) -> well under 8 %
    assert m["mape_pct"] < 8.0, m
    assert 75 <= m["interval_coverage_pct"] <= 99.5, m  # nominal 90 %
    assert "baseline_same_hour_yesterday" in m
    for p in d["points"]:
        assert p["lower"] <= p["yhat"] <= p["upper"]
    # factors are normalised shares
    assert abs(sum(f["importance_pct"] for f in d["contributing_factors"]) - 100) < 1.0
    assert d["contributing_factors"][0]["importance_pct"] >= d["contributing_factors"][-1]["importance_pct"]
    assert any("calibrated" in w for w in d["warnings"])
    # forecast starts immediately after the last observation
    assert pd.Timestamp(d["points"][0]["ts"]) == s.index[-1] + pd.Timedelta(hours=1)


def test_forecast_beats_or_matches_naive_on_noisy_data():
    s = make_load(days=60, noise=0.06, seed=7)
    res = forecast_load(s, ForecastConfig(horizon_h=24))
    m = res.metrics
    # a regression on calendar+lags must not be materially worse than the naive baseline (it is normally better)
    assert m["wape_pct"] <= m["baseline_same_hour_yesterday"]["wape_pct"] * 1.05, m


def test_peak_hour_is_evening():
    s = make_load(days=42)
    res = forecast_load(s, ForecastConfig(horizon_h=24, method="ridge"))
    f = res.to_frame()
    peak_hour = f["yhat"].idxmax().tz_convert(TZ).hour
    assert 19 <= peak_hour <= 21
    trough_hour = f["yhat"].idxmin().tz_convert(TZ).hour
    assert 0 <= trough_hour <= 6


def test_48h_horizon_recursive_and_bucketed_metrics():
    s = make_load(days=50)
    res = forecast_load(s, ForecastConfig(horizon_h=48, method="ridge"))
    assert len(res.points) == 48
    assert set(res.metrics["by_horizon"]) == {"1-6h", "7-24h", "25-48h"}
    assert res.metrics["mape_pct"] < 10.0
    # intervals should not shrink for later horizons (calibrated per bucket)
    w = [p.upper - p.lower for p in res.points]
    assert np.mean(w[24:]) >= np.mean(w[:6]) * 0.8


def test_gbr_and_auto_selection():
    s = make_load(days=45)
    r1 = forecast_load(s, ForecastConfig(horizon_h=24, method="gbr"))
    assert r1.model.startswith("HistGradient")
    r2 = forecast_load(s, ForecastConfig(horizon_h=24, method="auto"))
    assert set(r2.train_window["model_selection"]) == {"ridge", "gbr"}


def test_insufficient_history_raises():
    s = make_load(days=7)
    with pytest.raises(InsufficientDataError):
        forecast_load(s, ForecastConfig(horizon_h=24))


def test_irregular_resolution_with_gaps():
    s15 = make_load(days=40, freq="15min")
    rng = np.random.default_rng(3)
    keep = rng.random(len(s15)) > 0.04
    s15 = s15[keep]
    res = forecast_load(s15, ForecastConfig(horizon_h=24, method="ridge"))
    assert res.metrics["mape_pct"] < 10
    assert len(res.points) == 24


def test_naive_timestamps_are_treated_as_utc():
    s = make_load(days=30)
    s_naive = s.copy()
    s_naive.index = s_naive.index.tz_localize(None)
    a = forecast_load(s, ForecastConfig(horizon_h=24, method="ridge"))
    b = forecast_load(s_naive, ForecastConfig(horizon_h=24, method="ridge"))
    assert a.points[0].ts == b.points[0].ts
    assert abs(a.points[5].yhat - b.points[5].yhat) < 1e-6


def test_exogenous_temperature_improves_forecast():
    rng = np.random.default_rng(11)
    days = 50
    idx = pd.date_range("2026-04-01", periods=(days + 2) * 24, freq="1h", tz="UTC")
    loc = idx.tz_convert(TZ)
    # temperature: seasonal-ish daily cycle + multi-day weather swings (not predictable from calendar)
    swing = np.repeat(rng.normal(0, 4, (days + 2) + 1), 24)[: len(idx)]
    temp = 32 + 6 * np.sin(2 * np.pi * (loc.hour.values - 9) / 24) + swing
    base = make_load(days=days + 2, seed=5, start="2026-04-01", noise=0.01)
    base.index = idx
    y_all = base + 14.0 * np.clip(temp - 30, 0, None)  # cooling load: strongly temperature dependent
    hist, fut = y_all.iloc[: days * 24], y_all.iloc[days * 24:]
    ex = pd.DataFrame({"temp_c": temp}, index=idx)
    cfg = ForecastConfig(horizon_h=24, method="ridge")
    with_ex = forecast_load(hist, cfg, exog=ex.iloc[: days * 24], exog_future=ex.iloc[days * 24: days * 24 + 24])
    without = forecast_load(hist, cfg)
    assert any(f["factor"] == "exog:temp_c" for f in with_ex.contributing_factors)
    # evaluate the real next-24h
    act = fut.iloc[:24].values
    rm_with = float(np.sqrt(np.mean((np.array([p.yhat for p in with_ex.points]) - act) ** 2)))
    rm_wo = float(np.sqrt(np.mean((np.array([p.yhat for p in without.points]) - act) ** 2)))
    assert with_ex.metrics["rmse"] < without.metrics["rmse"], (with_ex.metrics["rmse"], without.metrics["rmse"])
    assert rm_with < rm_wo


def test_exog_requires_future():
    s = make_load(days=30)
    with pytest.raises(ValueError):
        forecast_load(s, ForecastConfig(), exog=pd.DataFrame({"t": 1.0}, index=s.index))


# ------------------------------------------------------------------ overload prediction
def _expected_peak(series):
    last_week = series.iloc[-24 * 7:]
    return float(last_week.groupby(last_week.index.tz_convert(TZ).hour).mean().max())


def test_predict_overload_flags_exceedance_at_evening_peak():
    s = make_load(days=56, peak=800)
    fc = forecast_load(s, ForecastConfig(horizon_h=24, method="ridge"))
    pk = max(p.yhat for p in fc.points)
    rating = pk * 0.9  # transformer rated 10 % below the coming peak
    o = predict_overload(fc, rating, horizon_h=24)
    assert o.will_exceed_point_forecast and o.risk_level == "high"
    assert o.first_crossing_ts is not None
    h = pd.Timestamp(o.first_crossing_ts).tz_convert(TZ).hour
    assert 17 <= h <= 21
    assert o.peak_probability > 0.9
    assert o.margin_pct < 0
    assert o.data_class == "forecast"


def test_predict_overload_no_risk_when_rating_has_headroom():
    s = make_load(days=56, peak=800)
    o = predict_overload(s, rating=1500.0, horizon_h=24)
    assert not o.will_exceed_point_forecast
    assert o.risk_level == "none"
    assert o.first_crossing_ts is None and o.first_risk_ts is None
    assert o.peak_probability < 0.05
    assert o.margin_pct > 40


def test_predict_overload_probabilistic_band():
    s = make_load(days=56, peak=800, noise=0.05, seed=9)
    fc = forecast_load(s, ForecastConfig(horizon_h=24, method="ridge"))
    pk = max(p.yhat for p in fc.points)
    o = predict_overload(fc, rating=pk * 1.04)  # just above the point forecast peak
    assert not o.will_exceed_point_forecast
    assert 0.02 < o.peak_probability < 0.6
    assert o.risk_level in ("low", "medium")
    # monotone: lower limit -> higher probability
    o2 = predict_overload(fc, rating=pk * 0.98)
    assert o2.peak_probability > o.peak_probability
