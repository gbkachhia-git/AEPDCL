"""Statistical anomaly detection for utility time series (voltage, loading, consumption, losses ...).

Three complementary detectors, all transparent and parameterised (no black box):

1. **Seasonal robust z-score.**  The expected value of a point is the *median* of the same
   local hour-of-day and day-type (weekday/weekend) bucket in the reference data; the scale is
   ``1.4826 * MAD`` of that bucket (floored by a fraction of the series-wide residual scale so a
   near-constant bucket cannot create infinite scores).  Because the baseline is seasonal, a normal
   evening peak is *not* an anomaly while the same value at 03:00 is.  Median/MAD make the baseline
   robust to the very anomalies being sought; a second pass re-estimates it without first-pass
   outliers.  A point is flagged when ``|z| >= z_threshold`` **and** it clears optional absolute /
   relative deviation floors (so micro-deviations on very stable signals are ignored).
2. **CUSUM drift** on the clipped seasonal residuals: detects slow, persistent shifts that never
   reach the point threshold (e.g. gradual voltage sag, creeping losses).
3. **Rate-of-change**: robust z of the first difference of the seasonal residual, catching abrupt
   steps / spikes regardless of level.

Caveat: because the baseline is a median over the analysed data, a *sustained* shift that fills half of the window or
more drags the baseline with it.  To detect slow drift or level shifts, pass ``reference_points=N`` (evaluate only the last
N points against the earlier, clean data) so CUSUM judges the recent data against an uncontaminated reference.

Anomaly score: ``min(100, 50 * |z| / z_threshold)`` - the threshold maps to 50, twice the threshold
to 100.  Severity by peak |z|: warning (< 5), major (5-8), critical (>= 8).
Result label: ``data_class == "ai_inferred"`` (statistical inference on measured data).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Optional

import numpy as np
import pandas as pd

MAD_SCALE = 1.4826

PRESETS: dict[str, dict] = {
    # kind: overrides on AnomalyConfig (units noted)
    "generic": {},
    "voltage": {"unit": "pu", "z_threshold": 4.0, "min_abs_dev": 0.015, "min_run": 2, "roc_min_abs_change": 0.02},
    "loading": {"unit": "%", "z_threshold": 3.5, "min_abs_dev": 5.0, "min_run": 2, "roc_min_abs_change": 8.0},
    "consumption": {"unit": "kWh", "z_threshold": 3.5, "min_rel_dev": 0.15, "min_run": 2},
    "losses": {"unit": "%", "z_threshold": 3.0, "min_abs_dev": 1.5, "min_run": 2, "direction": "high", "roc_min_abs_change": 2.0},
    "frequency": {"unit": "Hz", "z_threshold": 4.0, "min_abs_dev": 0.15, "min_run": 1, "roc_min_abs_change": 0.1},
    "temperature": {"unit": "degC", "z_threshold": 3.5, "min_abs_dev": 4.0, "min_run": 2, "direction": "high"},
}

DAYPARTS = [(0, 5, "night"), (5, 10, "morning"), (10, 17, "daytime"), (17, 22, "evening peak"), (22, 24, "late evening")]


@dataclass
class AnomalyConfig:
    kind: str = "generic"
    unit: str = ""
    tz: str = "Asia/Kolkata"
    z_threshold: float = 3.5
    min_abs_dev: float = 0.0
    min_rel_dev: float = 0.0
    min_run: int = 1
    max_gap: int = 1                  # merge flagged runs separated by <= max_gap normal points
    baseline: str = "hour_daytype"    # hour_daytype | hour | global
    min_baseline_samples: int = 4
    reference_points: Optional[int] = None  # evaluate only the last N points against earlier data
    direction: str = "both"           # high | low | both
    cusum_k: float = 0.5              # allowance (sigma units)
    cusum_h: float = 5.0              # decision interval (sigma units)
    cusum_clip: float = 4.0
    roc_threshold: float = 6.0
    roc_min_abs_change: float = 0.0
    sigma_floor_fraction: float = 0.3  # bucket sigma >= this * series-wide residual sigma

    @classmethod
    def for_kind(cls, kind: str, **overrides: Any) -> "AnomalyConfig":
        base = dict(PRESETS.get(kind, {}))
        base.update(overrides)
        return cls(kind=kind, **base)


@dataclass
class AnomalyInterval:
    start: str
    end: str
    n_points: int
    direction: str
    peak_ts: str
    peak_value: float
    peak_z: float
    expected_at_peak: float
    mean_deviation: float
    max_deviation: float
    anomaly_score: float
    severity: str
    explanation: str
    contributing_factors: list

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class AnomalyReport:
    kind: str
    unit: str
    method: str
    n_points: int
    n_flagged_points: int
    evaluated_window: dict
    intervals: list
    drift_events: list
    rate_of_change_events: list
    summary: str
    baseline_info: dict
    data_class: str = "ai_inferred"
    scores: Optional[pd.DataFrame] = field(default=None, repr=False)

    @property
    def has_anomaly(self) -> bool:
        return bool(self.intervals or self.drift_events or self.rate_of_change_events)

    def to_dict(self, include_points: bool = False) -> dict:
        d = {
            "data_class": self.data_class, "kind": self.kind, "unit": self.unit, "method": self.method,
            "n_points": self.n_points, "n_flagged_points": self.n_flagged_points, "evaluated_window": self.evaluated_window,
            "intervals": [i.to_dict() for i in self.intervals], "drift_events": self.drift_events,
            "rate_of_change_events": self.rate_of_change_events, "summary": self.summary, "baseline_info": self.baseline_info,
        }
        if include_points and self.scores is not None:
            d["points"] = [
                {"ts": t.isoformat(), "value": float(r["value"]), "expected": float(r["expected"]), "sigma": float(r["sigma"]),
                 "z": float(r["z"]), "dev": float(r["dev"]), "flagged": bool(r["flagged"]), "direction": str(r["direction"])}
                for t, r in self.scores.iterrows()
            ]
        return d


# ---------------------------------------------------------------------------- helpers
def _clean(series: pd.Series) -> pd.Series:
    s = series.astype(float).copy()
    if not isinstance(s.index, pd.DatetimeIndex):
        raise TypeError("series must have a DatetimeIndex")
    s.index = s.index.tz_localize("UTC") if s.index.tz is None else s.index.tz_convert("UTC")
    return s[~s.index.duplicated(keep="last")].sort_index().dropna()


def _keys(idx: pd.DatetimeIndex, cfg: AnomalyConfig) -> pd.Series:
    loc = idx.tz_convert(cfg.tz)
    if cfg.baseline == "global":
        k = np.zeros(len(idx), dtype=int)
    elif cfg.baseline == "hour":
        k = loc.hour.values
    else:
        k = loc.hour.values + 24 * (loc.day_of_week.values >= 5).astype(int)
    return pd.Series(k, index=idx)


def _step(idx: pd.DatetimeIndex) -> pd.Timedelta:
    if len(idx) < 2:
        return pd.Timedelta(hours=1)
    return pd.Series(idx[1:] - idx[:-1]).median()


def _baseline_stats(ref: pd.Series, keys_ref: pd.Series, cfg: AnomalyConfig, mask: Optional[pd.Series] = None):
    r = ref if mask is None else ref[mask]
    kr = keys_ref if mask is None else keys_ref[mask]
    g = r.groupby(kr)
    med = g.median()
    mad = g.apply(lambda v: float(np.median(np.abs(v - np.median(v)))))
    cnt = g.count()
    # coarser fallbacks for sparse buckets: hour-only then global
    glob_med, glob_mad = float(np.median(r)), float(np.median(np.abs(r - np.median(r))))
    return med, mad, cnt, glob_med, glob_mad


def _expected(idx: pd.DatetimeIndex, keys: pd.Series, med, mad, cnt, glob_med, cfg: AnomalyConfig, hour_fb=None) -> tuple[pd.Series, pd.Series]:
    """Expected value / scale per point. Bucket -> (hour-only bucket, when the day-type bucket is sparse) -> global median.

    The hour-only step matters: with a short window the weekend day-type bucket holds < ``min_baseline_samples``
    points per hour, and falling straight back to the global median makes every normal weekend evening peak look anomalous.
    """
    ok = cnt[cnt >= cfg.min_baseline_samples].index
    m = keys.map(med.where(med.index.isin(ok)))
    s = keys.map((mad * MAD_SCALE).where(mad.index.isin(ok)))
    if hour_fb is not None and m.isna().any():
        hmed, hmad, hcnt = hour_fb
        hok = hcnt[hcnt >= cfg.min_baseline_samples].index
        hk = keys % 24
        m = m.fillna(hk.map(hmed.where(hmed.index.isin(hok))))
        s = s.fillna(hk.map((hmad * MAD_SCALE).where(hmad.index.isin(hok))))
    m = m.fillna(glob_med)
    return m, s


def score_series(series: pd.Series, config: Optional[AnomalyConfig] = None) -> pd.DataFrame:
    """Return DataFrame[value, expected, sigma, z, dev, flagged, direction] on the evaluated window."""
    cfg = config or AnomalyConfig()
    s = _clean(series)
    if len(s) < 8:
        raise ValueError("need at least 8 points")
    keys = _keys(s.index, cfg)
    n_eval = cfg.reference_points
    if n_eval is not None:
        if not 0 < n_eval < len(s):
            raise ValueError("reference_points must be in (0, len(series))")
        ref_mask = pd.Series(np.arange(len(s)) < len(s) - n_eval, index=s.index)
    else:
        ref_mask = pd.Series(True, index=s.index)

    mask = ref_mask.copy()
    for _ in range(2):  # pass 2 excludes first-pass outliers from the baseline
        med, mad, cnt, gmed, gmad = _baseline_stats(s, keys, cfg, mask & ref_mask)
        hour_fb = None
        if cfg.baseline == "hour_daytype":
            hmed, hmad, hcnt, _, _ = _baseline_stats(s, keys % 24, cfg, mask & ref_mask)
            hour_fb = (hmed, hmad, hcnt)
        exp, sig = _expected(s.index, keys, med, mad, cnt, gmed, cfg, hour_fb)
        resid = s - exp
        r_ref = resid[ref_mask]
        gsig = MAD_SCALE * float(np.median(np.abs(r_ref - np.median(r_ref)))) or 1e-9
        sig = sig.fillna(gsig).clip(lower=cfg.sigma_floor_fraction * gsig).clip(lower=1e-9)
        z = resid / sig
        mask = ref_mask & (z.abs() < cfg.z_threshold)
    dev = resid
    flag = z.abs() >= cfg.z_threshold
    flag &= dev.abs() >= cfg.min_abs_dev
    if cfg.min_rel_dev:
        flag &= dev.abs() >= cfg.min_rel_dev * exp.abs().clip(lower=1e-9)
    if cfg.direction == "high":
        flag &= dev > 0
    elif cfg.direction == "low":
        flag &= dev < 0
    out = pd.DataFrame({"value": s, "expected": exp, "sigma": sig, "z": z, "dev": dev, "flagged": flag})
    out["direction"] = np.where(out["dev"] >= 0, "high", "low")
    if n_eval is not None:
        out = out.iloc[-n_eval:]
    return out


def _daypart(hour: int) -> str:
    for lo, hi, name in DAYPARTS:
        if lo <= hour < hi:
            return name
    return "night"


def _fmt(v: float, unit: str) -> str:
    return f"{v:.3f} {unit}".strip() if abs(v) < 10 else f"{v:.1f} {unit}".strip()


def _severity(z: float) -> str:
    return "critical" if z >= 8 else "major" if z >= 5 else "warning"


def _intervals(scores: pd.DataFrame, cfg: AnomalyConfig, step: pd.Timedelta, rate: pd.Series, drifts: list, context: dict) -> list[AnomalyInterval]:
    flagged = np.where(scores["flagged"].values)[0]
    if len(flagged) == 0:
        return []
    groups: list[list[int]] = [[int(flagged[0])]]
    for i in flagged[1:]:
        if i - groups[-1][-1] - 1 <= cfg.max_gap:
            groups[-1].append(int(i))
        else:
            groups.append([int(i)])
    out = []
    for g in groups:
        pts = scores.iloc[g[0]: g[-1] + 1]
        flagged_pts = scores.iloc[g]
        if len(flagged_pts) < cfg.min_run:
            continue
        i_pk = int(np.argmax(np.abs(flagged_pts["z"].values)))
        pk = flagged_pts.iloc[i_pk]
        pk_ts = flagged_pts.index[i_pk]
        direction = "high" if flagged_pts["dev"].mean() >= 0 else "low"
        peak_z = float(abs(pk["z"]))
        loc = pk_ts.tz_convert(cfg.tz)
        dtype = "weekend" if loc.day_of_week >= 5 else "weekday"
        rel = float(pk["dev"] / pk["expected"] * 100) if abs(pk["expected"]) > 1e-9 else float("nan")
        dur = (pts.index[-1] - pts.index[0]) + step
        factors = [
            {"factor": "magnitude", "detail": f"peak {_fmt(float(pk['value']), cfg.unit)} vs typical {_fmt(float(pk['expected']), cfg.unit)} for {loc.strftime('%A %H:00')} "
                                               f"({'+' if pk['dev'] >= 0 else ''}{rel:.1f}%, {peak_z:.1f} robust sigma)"},
            {"factor": "duration", "detail": f"{len(flagged_pts)} anomalous reading(s) over {dur / pd.Timedelta(hours=1):.1f} h"},
            {"factor": "time_context", "detail": f"occurs during the {_daypart(loc.hour)} on a {dtype}; the baseline already accounts for the usual {_daypart(loc.hour)} level"},
        ]
        if len(pts) and pts.index[0] in rate.index:
            r0 = float(rate.loc[pts.index[0]])
            if abs(r0) >= cfg.roc_threshold:
                factors.append({"factor": "abrupt_onset", "detail": f"step change at onset ({r0:+.1f} robust sigma in one interval)"})
            else:
                factors.append({"factor": "gradual_onset", "detail": "deviation developed gradually (no single abrupt step)"})
        for d in drifts:
            if pd.Timestamp(d["start_ts"]) <= pts.index[-1] and pd.Timestamp(d["alarm_ts"]) >= pts.index[0]:
                factors.append({"factor": "sustained_drift", "detail": f"overlaps a CUSUM-detected {d['direction']} drift that began {d['start_ts']}"})
                break
        for name, ctx_scores in context.items():
            sub = ctx_scores.reindex(pts.index).dropna()
            if len(sub) and abs(float(sub["z"].mean())) >= 2.0:
                factors.append({"factor": f"correlated:{name}", "detail": f"{name} is also abnormal in this window (mean {sub['z'].mean():+.1f} robust sigma)"})
        score = min(100.0, round(50 * peak_z / cfg.z_threshold, 1))
        expl = (f"{cfg.kind.capitalize()} {direction} anomaly from {pts.index[0].isoformat()} to {pts.index[-1].isoformat()}: "
                f"{_fmt(float(pk['value']), cfg.unit)} vs expected {_fmt(float(pk['expected']), cfg.unit)} ({peak_z:.1f} robust sigma).")
        out.append(AnomalyInterval(
            start=pts.index[0].isoformat(), end=pts.index[-1].isoformat(), n_points=len(flagged_pts), direction=direction,
            peak_ts=pk_ts.isoformat(), peak_value=round(float(pk["value"]), 6), peak_z=round(peak_z, 2), expected_at_peak=round(float(pk["expected"]), 6),
            mean_deviation=round(float(flagged_pts["dev"].mean()), 6), max_deviation=round(float(flagged_pts["dev"].iloc[np.argmax(np.abs(flagged_pts["dev"].values))]), 6),
            anomaly_score=score, severity=_severity(peak_z), explanation=expl, contributing_factors=factors,
        ))
    return out


def cusum_drift(scores: pd.DataFrame, cfg: AnomalyConfig, step: pd.Timedelta) -> list[dict]:
    """Two-sided tabular CUSUM on clipped seasonal residual z-scores (units: robust sigma)."""
    z = scores["z"].clip(-cfg.cusum_clip, cfg.cusum_clip).values
    idx = scores.index
    sp = sn = 0.0
    start_p = start_n = 0
    events: list[dict] = []
    for i, zi in enumerate(z):
        if sp == 0.0:
            start_p = i
        if sn == 0.0:
            start_n = i
        sp = max(0.0, sp + zi - cfg.cusum_k)
        sn = max(0.0, sn - zi - cfg.cusum_k)
        for sign, s_val, st in (("high", sp, start_p), ("low", sn, start_n)):
            if s_val > cfg.cusum_h and not (cfg.direction == "high" and sign == "low") and not (cfg.direction == "low" and sign == "high"):
                seg = scores.iloc[st: i + 1]
                events.append({"start_ts": idx[st].isoformat(), "alarm_ts": idx[i].isoformat(), "end_i": i, "start_i": st, "direction": sign,
                               "cusum": round(float(s_val), 2), "mean_shift": round(float(seg["dev"].mean()), 6), "mean_shift_sigma": round(float(seg["z"].mean()), 2)})
                if sign == "high":
                    sp = 0.0
                else:
                    sn = 0.0
    # merge consecutive alarms of one sustained drift
    merged: list[dict] = []
    for e in events:
        if merged and merged[-1]["direction"] == e["direction"] and e["start_i"] <= merged[-1]["end_i"] + 1:
            m = merged[-1]
            m["alarm_ts"], m["end_i"] = e["alarm_ts"], e["end_i"]
            m["cusum"] = max(m["cusum"], e["cusum"])
            seg = scores.iloc[m["start_i"]: m["end_i"] + 1]
            m["mean_shift"], m["mean_shift_sigma"] = round(float(seg["dev"].mean()), 6), round(float(seg["z"].mean()), 2)
        else:
            merged.append(dict(e))
    for m in merged:
        m.pop("start_i"), m.pop("end_i")
        m["explanation"] = (f"Persistent {m['direction']} drift since {m['start_ts']} (mean shift {m['mean_shift']:+.4g}, {m['mean_shift_sigma']:+.1f} sigma); "
                            f"CUSUM statistic {m['cusum']:.1f} > h={cfg.cusum_h}")
    return merged


def rate_of_change(scores: pd.DataFrame, cfg: AnomalyConfig) -> tuple[pd.Series, list[dict]]:
    """Robust z of the first difference of the seasonal residual; flags abrupt steps."""
    d = scores["dev"].diff()
    dd = d.dropna()
    med = float(np.median(dd))
    sig = MAD_SCALE * float(np.median(np.abs(dd - med))) or 1e-9
    sig = max(sig, 1e-9, 0.3 * float(scores["sigma"].median()))
    rz = (d - med) / sig
    ev = []
    for ts, v in rz.dropna().items():
        if abs(v) >= cfg.roc_threshold and abs(d.loc[ts]) >= cfg.roc_min_abs_change:
            if cfg.direction == "high" and d.loc[ts] < 0 or cfg.direction == "low" and d.loc[ts] > 0:
                continue
            ev.append({"ts": ts.isoformat(), "change": round(float(d.loc[ts]), 6), "z": round(float(v), 2),
                       "explanation": f"abrupt {'increase' if d.loc[ts] > 0 else 'decrease'} of {abs(d.loc[ts]):.4g} between consecutive readings ({abs(v):.1f} robust sigma)"})
    return rz.fillna(0.0), ev


def detect_anomalies(
    series: pd.Series,
    kind: str = "generic",
    config: Optional[AnomalyConfig] = None,
    *,
    context: Optional[dict[str, pd.Series]] = None,
    include_scores: bool = True,
    **overrides: Any,
) -> AnomalyReport:
    """Run the three detectors on ``series`` and return an :class:`AnomalyReport`.

    ``kind`` selects a preset (voltage, loading, consumption, losses, frequency, temperature);
    ``overrides`` replace individual config fields.  ``context`` maps names to related series
    (e.g. {"loading": loading_series}) whose abnormality in the same window is reported as a
    contributing factor.
    """
    cfg = replace(config, **overrides) if config else AnomalyConfig.for_kind(kind, **overrides)
    scores = score_series(series, cfg)
    step = _step(scores.index)
    drifts = cusum_drift(scores, cfg, step)
    rz, roc = rate_of_change(scores, cfg)
    ctx_scores = {}
    for name, cs in (context or {}).items():
        try:
            ctx_scores[name] = score_series(cs, replace(cfg, reference_points=cfg.reference_points, direction="both", min_abs_dev=0.0, min_rel_dev=0.0))
        except ValueError:
            continue
    intervals = _intervals(scores, cfg, step, rz, drifts, ctx_scores)
    n_flag = int(scores["flagged"].sum())
    if intervals or drifts or roc:
        worst = max(intervals, key=lambda i: i.peak_z) if intervals else None
        parts = []
        if intervals:
            parts.append(f"{len(intervals)} anomalous interval(s), worst {worst.severity} ({worst.peak_z:.1f} sigma at {worst.peak_ts})")
        if drifts:
            parts.append(f"{len(drifts)} sustained drift(s)")
        if roc:
            parts.append(f"{len(roc)} abrupt step(s)")
        summary = f"{cfg.kind.capitalize()}: " + "; ".join(parts)
    else:
        summary = f"{cfg.kind.capitalize()}: no anomalies detected in {len(scores)} evaluated points"
    return AnomalyReport(
        kind=cfg.kind, unit=cfg.unit,
        method=f"seasonal robust z-score (median/MAD, baseline={cfg.baseline}, tz={cfg.tz}) + CUSUM(k={cfg.cusum_k}, h={cfg.cusum_h}) + rate-of-change",
        n_points=len(scores), n_flagged_points=n_flag,
        evaluated_window={"start": scores.index[0].isoformat(), "end": scores.index[-1].isoformat(), "live_mode": cfg.reference_points is not None},
        intervals=intervals, drift_events=drifts, rate_of_change_events=roc, summary=summary,
        baseline_info={"z_threshold": cfg.z_threshold, "min_abs_dev": cfg.min_abs_dev, "min_rel_dev": cfg.min_rel_dev, "direction": cfg.direction,
                       "series_residual_sigma": round(float(scores["sigma"].median()), 6)},
        scores=scores if include_scores else None,
    )
