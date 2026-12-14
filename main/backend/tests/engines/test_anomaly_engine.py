import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

import numpy as np
import pandas as pd

from app.engines.anomaly import AnomalyConfig, detect_anomalies, score_series

TZ = "Asia/Kolkata"


def _idx(days=30, start="2026-08-03"):
    return pd.date_range(start, periods=days * 24, freq="1h", tz=TZ).tz_convert("UTC")


def voltage_series(days=30, seed=1, noise=0.004):
    rng = np.random.default_rng(seed)
    idx = _idx(days)
    h = idx.tz_convert(TZ).hour.values
    # feeder-end voltage sags at the evening peak (load-correlated), recovers at night
    v = 1.015 - 0.025 * np.exp(-0.5 * ((h - 20) / 2.5) ** 2) - 0.010 * np.exp(-0.5 * ((h - 9) / 2) ** 2)
    return pd.Series(v + rng.normal(0, noise, len(idx)), index=idx)


def loading_series(days=30, seed=2, noise=2.0):
    rng = np.random.default_rng(seed)
    idx = _idx(days)
    h = idx.tz_convert(TZ).hour.values
    base = 35 + 40 * np.exp(-0.5 * ((h - 20) / 2.2) ** 2) + 10 * np.exp(-0.5 * ((h - 9) / 2) ** 2)
    return pd.Series(base + rng.normal(0, noise, len(idx)), index=idx)


def test_clean_series_has_few_false_positives():
    rep = detect_anomalies(voltage_series(days=45), kind="voltage")
    assert rep.data_class == "ai_inferred"
    assert rep.n_flagged_points / rep.n_points < 0.005
    assert not rep.intervals


def test_overvoltage_event_detected_at_night():
    v = voltage_series()
    t0 = v.index[20 * 24 + 2]  # 02:00 IST (series starts at local midnight) - a low-load hour
    v.loc[t0: t0 + pd.Timedelta(hours=3)] += 0.06  # +0.06 pu for 4 readings
    rep = detect_anomalies(v, kind="voltage")
    assert len(rep.intervals) == 1
    iv = rep.intervals[0]
    assert iv.direction == "high" and iv.severity in ("major", "critical")
    assert iv.n_points == 4
    assert pd.Timestamp(iv.start) <= t0 + pd.Timedelta(hours=1) <= pd.Timestamp(iv.end)
    assert iv.peak_value - iv.expected_at_peak > 0.05
    assert iv.anomaly_score >= 50
    assert "robust sigma" in iv.explanation
    assert any(f["factor"] == "magnitude" for f in iv.contributing_factors)
    assert any(f["factor"] == "abrupt_onset" for f in iv.contributing_factors)
    json.dumps(rep.to_dict(include_points=True))  # fully JSON-serialisable


def test_seasonal_baseline_does_not_flag_normal_evening_peak():
    s = loading_series()
    # a global z-score WOULD flag the evening peak (value ~75 vs mean ~45, sd ~16)
    g = (s - s.mean()) / s.std()
    assert (g > 1.5).sum() > 0
    rep = detect_anomalies(s, kind="loading")
    assert not rep.intervals
    # ... but the same level at 03:00 is anomalous
    t = s.index[15 * 24 + 3]
    assert t.tz_convert(TZ).hour == 3
    s2 = s.copy()
    s2.loc[t: t + pd.Timedelta(hours=2)] = 78.0
    rep2 = detect_anomalies(s2, kind="loading")
    assert len(rep2.intervals) == 1
    assert rep2.intervals[0].direction == "high"


def test_cusum_detects_slow_drift_below_point_threshold():
    v = voltage_series(days=40, noise=0.003)
    n_drift = 14 * 24
    start = 20 * 24
    ramp = np.linspace(0, -0.035, n_drift)  # slow sag, reaches only ~-0.035 pu
    v.iloc[start: start + n_drift] += ramp
    v.iloc[start + n_drift:] += -0.035
    # Slow, sustained drift must be judged against a CLEAN reference window (the first 20 days), otherwise the
    # drifted data would contaminate the seasonal median baseline. Strict point threshold on purpose.
    rep = detect_anomalies(v, kind="voltage", z_threshold=6.0, reference_points=len(v) - start)
    assert rep.drift_events, "CUSUM must flag the sustained drift"
    d = rep.drift_events[0]
    assert d["direction"] == "low"
    # detected soon after the drift begins - long before it is fully developed
    alarm = pd.Timestamp(d["alarm_ts"])
    assert alarm < v.index[start + n_drift // 2]
    assert alarm > v.index[start]
    assert "Persistent low drift" in d["explanation"]


def test_rate_of_change_step_detected():
    v = voltage_series()
    t = v.index[22 * 24 + 5]
    v.loc[t:] -= 0.05  # abrupt step (e.g. tap changer or supply change)
    rep = detect_anomalies(v, kind="voltage")
    assert any(abs(pd.Timestamp(e["ts"]) - t) <= pd.Timedelta(hours=1) and e["change"] < 0 for e in rep.rate_of_change_events)
    assert rep.drift_events or rep.intervals


def test_losses_kind_flags_only_high_direction():
    rng = np.random.default_rng(4)
    idx = _idx(30)
    s = pd.Series(8 + rng.normal(0, 0.4, len(idx)), index=idx)
    s.iloc[300:304] = 3.0  # drop - losses falling is not an alarm
    s.iloc[500:504] = 16.0  # spike
    rep = detect_anomalies(s, kind="losses")
    assert len(rep.intervals) == 1 and rep.intervals[0].direction == "high"


def test_live_mode_evaluates_only_recent_points_against_history():
    s = loading_series(days=30)
    s.iloc[-3:] = s.iloc[-3:] + 45  # fresh anomaly in last 3 readings
    rep = detect_anomalies(s, kind="loading", reference_points=6)
    assert rep.evaluated_window["live_mode"] and rep.n_points == 6
    assert rep.intervals and pd.Timestamp(rep.intervals[0].end) == s.index[-1]


def test_context_series_reported_as_contributing_factor():
    load = loading_series()
    volt = voltage_series()
    t = load.index[18 * 24 + 3]
    load.loc[t: t + pd.Timedelta(hours=2)] += 50
    volt.loc[t: t + pd.Timedelta(hours=2)] -= 0.05
    rep = detect_anomalies(load, kind="loading", context={"voltage": volt})
    assert rep.intervals
    assert any(f["factor"] == "correlated:voltage" for f in rep.intervals[0].contributing_factors)


def test_score_series_columns_and_constant_series_is_safe():
    s = pd.Series(1.0, index=_idx(10))
    sc = score_series(s)
    assert {"value", "expected", "sigma", "z", "dev", "flagged"} <= set(sc.columns)
    assert not sc["flagged"].any()
    assert np.isfinite(sc["z"]).all()
    rep = detect_anomalies(s, kind="generic")
    assert not rep.has_anomaly


def test_short_window_weekend_evening_peak_is_not_flagged():
    """Regression: with a 7-day window the weekend day-type bucket has < min_baseline_samples points per hour.
    The baseline must then fall back to the hour-of-day bucket, not to the global median (which made every
    normal Saturday/Sunday evening peak look like a critical anomaly)."""
    end = pd.Timestamp("2026-12-13 16:00", tz="UTC")                       # a Sunday, 21:30 IST
    idx = pd.date_range(end=end, periods=7 * 24, freq="1h")
    h = idx.tz_convert(TZ).hour.values
    rng = np.random.default_rng(5)
    s = pd.Series((800 + 500 * np.exp(-0.5 * ((h - 19) / 2.2) ** 2)) * (1 + 0.015 * rng.uniform(-1, 1, len(idx))), index=idx)
    rep = detect_anomalies(s, kind="consumption")
    recent = [i for i in rep.intervals if pd.Timestamp(i.end) >= end - pd.Timedelta(hours=6) and i.severity in ("major", "critical")]
    assert recent == []
    s2 = s.copy()
    s2.iloc[-3:] *= 2.6                                                      # a real surge is still caught
    rep2 = detect_anomalies(s2, kind="consumption")
    assert any(pd.Timestamp(i.end) >= end - pd.Timedelta(hours=6) for i in rep2.intervals)
