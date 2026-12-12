"""Short-term (hourly, 24-48 h) load forecasting for feeders / DTs / transformers.

Method (all steps are real, nothing is simulated):
  * The input series is resampled to hourly (mean by default) and gaps are filled
    (linear interpolation up to ``max_gap_fill_h`` hours, then hour-of-week median).
  * Features: hour-of-day Fourier harmonics (k=1..3), day-of-week one-hot, weekend x hour
    interaction harmonics, same-hour-yesterday (lag 24 h), same-hour-last-week (lag 168 h,
    only when the training window is >= 21 days), previous-day mean level (mean of lags
    24..47 h) and optional exogenous regressors (e.g. temperature).  Every lag is >= 24 h so a
    24 h horizon never uses its own predictions; a 25-48 h horizon is produced recursively in
    24 h blocks.
  * Models: ``ridge`` (RidgeCV on standardised features) and ``gbr`` (HistGradientBoosting).
    ``auto`` picks the better one on the *calibration* block.
  * Split: ``train | calibration | test`` (chronological).  Rolling-origin forecasts are made
    from several origins in the calibration block; the pooled out-of-sample residuals (actual -
    predicted) per horizon bucket give the prediction-interval quantiles.  The *test* block is
    never used for fitting, model selection or interval calibration, and yields the reported
    MAPE / WAPE / RMSE / MAE / empirical interval coverage.  The final model is then refitted on
    all data and forecasts the requested horizon.
  * ``predict_overload`` converts the forecast + empirical residual distribution into
    P(load > limit) for every step.

Limitations (reported in ``warnings``): intervals are calibrated on a handful of days and
residuals are autocorrelated, so nominal coverage is approximate; exogenous drivers that are
not supplied (weather, festivals, switching) are not modelled.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Optional, Union

import numpy as np
import pandas as pd
from scipy.special import ndtr
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.inspection import permutation_importance
from sklearn.linear_model import RidgeCV
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

DAY = 24
WEEK = 168


class InsufficientDataError(ValueError):
    """Raised when the history is too short for a meaningful, validated forecast."""


@dataclass
class ForecastConfig:
    horizon_h: int = 24                 # 24..48 (any 1..96 allowed)
    method: str = "auto"                # "ridge" | "gbr" | "auto"
    tz: str = "Asia/Kolkata"            # local time used for calendar features
    coverage: float = 0.90              # nominal central interval coverage
    min_history_days: int = 14
    calibration_days: Optional[int] = None   # default: clamp(15% of history, 3, 7)
    test_days: Optional[int] = None          # default: clamp(15% of history, 3, 7)
    origin_step_h: int = 6              # spacing of rolling forecast origins
    use_weekly_lag: Optional[bool] = None    # None -> auto (training >= 21 days)
    non_negative: bool = False          # clip forecasts at 0 (do NOT set for feeders with reverse flow)
    agg: str = "mean"                   # resampling aggregation: mean | sum | max | last
    random_state: int = 0
    max_gap_fill_h: int = 6
    mape_floor_fraction: float = 0.05   # |y| below this fraction of max|y| is excluded from MAPE


@dataclass
class ForecastPoint:
    ts: str
    yhat: float
    lower: float
    upper: float

    def to_dict(self) -> dict:
        return {"ts": self.ts, "yhat": self.yhat, "lower": self.lower, "upper": self.upper}


@dataclass
class ForecastResult:
    method: str
    model: str
    horizon_h: int
    train_window: dict
    metrics: dict
    interval: dict
    contributing_factors: list
    points: list
    warnings: list
    generated_at: str
    data_class: str = "forecast"
    resolution_min: int = 60
    # empirical residuals per horizon bucket (kept for exceedance probabilities; not serialised)
    _residuals: dict = field(default_factory=dict, repr=False)
    _bucket_edges: tuple = field(default=(6, 24), repr=False)

    def to_dict(self) -> dict:
        return {
            "data_class": self.data_class,
            "method": self.method,
            "model": self.model,
            "horizon_h": self.horizon_h,
            "resolution_min": self.resolution_min,
            "generated_at": self.generated_at,
            "train_window": self.train_window,
            "metrics": self.metrics,
            "interval": self.interval,
            "contributing_factors": self.contributing_factors,
            "points": [p.to_dict() for p in self.points],
            "warnings": self.warnings,
        }

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            {"yhat": [p.yhat for p in self.points], "lower": [p.lower for p in self.points], "upper": [p.upper for p in self.points]},
            index=pd.DatetimeIndex([p.ts for p in self.points]),
        )


# --------------------------------------------------------------------------- data prep
def _prepare(series: pd.Series, cfg: ForecastConfig) -> tuple[pd.Series, list[str]]:
    if not isinstance(series.index, pd.DatetimeIndex):
        raise TypeError("series must have a DatetimeIndex")
    s = series.astype(float).copy()
    if s.index.tz is None:
        s.index = s.index.tz_localize("UTC")
    else:
        s.index = s.index.tz_convert("UTC")
    s = s[~s.index.duplicated(keep="last")].sort_index().dropna()
    if s.empty:
        raise InsufficientDataError("series is empty")
    # Anchor the hourly bins to the series' own sample phase so timestamps are preserved
    # (IST is UTC+5:30: samples on the local hour sit at :30 UTC; sub-hourly data is aligned to the local clock hour).
    step = pd.Series(s.index[1:] - s.index[:-1]).median() if len(s) > 1 else pd.Timedelta(hours=1)
    if step >= pd.Timedelta(minutes=55):
        phase = pd.Series(s.index - s.index.floor("1h")).median()
    else:
        off = s.index[-1].tz_convert(cfg.tz).utcoffset()
        phase = pd.Timedelta(seconds=off.total_seconds() % 3600)
    r = s.resample("1h", offset=phase)
    agg = {"mean": r.mean, "sum": r.sum, "max": r.max, "last": r.last}[cfg.agg]
    h = agg()
    if cfg.agg == "sum":
        h[r.count() == 0] = np.nan
    warnings: list[str] = []
    n_missing = int(h.isna().sum())
    if n_missing:
        frac = n_missing / len(h)
        h = h.interpolate(limit=cfg.max_gap_fill_h, limit_area="inside")
        if h.isna().any():
            how = h.index.tz_convert(cfg.tz)
            key = how.day_of_week * 24 + how.hour
            med = h.groupby(key).transform("median")
            h = h.fillna(med).fillna(float(np.nanmedian(h.values)))
        if frac > 0.05:
            warnings.append(f"{frac * 100:.1f}% of hourly points were missing and were filled (interpolation / hour-of-week median)")
    return h, warnings


def _calendar(index: pd.DatetimeIndex, tz: str) -> np.ndarray:
    loc = index.tz_convert(tz)
    hour = loc.hour.values + loc.minute.values / 60.0
    dow = loc.day_of_week.values
    weekend = (dow >= 5).astype(float)
    cols = []
    for k in (1, 2, 3):
        cols.append(np.sin(2 * np.pi * k * hour / 24))
        cols.append(np.cos(2 * np.pi * k * hour / 24))
    for k in (1, 2, 3):  # weekend interaction: weekend shape differs from weekday shape
        cols.append(weekend * np.sin(2 * np.pi * k * hour / 24))
        cols.append(weekend * np.cos(2 * np.pi * k * hour / 24))
    for d in range(7):
        cols.append((dow == d).astype(float))
    return np.column_stack(cols)


_CAL_NAMES = (
    [f"{f}{k}" for k in (1, 2, 3) for f in ("hod_sin", "hod_cos")]
    + [f"wkend_{f}{k}" for k in (1, 2, 3) for f in ("hod_sin", "hod_cos")]
    + [f"dow_{d}" for d in range(7)]
)


@dataclass
class _Ctx:
    cal: np.ndarray            # calendar features for all positions (history + future)
    exog: Optional[np.ndarray]  # exogenous matrix for all positions or None
    exog_names: list
    use_lag168: bool

    @property
    def names(self) -> list:
        n = list(_CAL_NAMES) + ["lag_24h"]
        if self.use_lag168:
            n.append("lag_168h")
        n.append("prev_day_mean")
        return n + [f"exog:{c}" for c in self.exog_names]

    @property
    def first_pos(self) -> int:
        return WEEK if self.use_lag168 else 2 * DAY - 1


def _feat(pos: np.ndarray, buf: np.ndarray, ctx: _Ctx) -> np.ndarray:
    cols = [ctx.cal[pos], buf[pos - DAY][:, None]]
    if ctx.use_lag168:
        cols.append(buf[pos - WEEK][:, None])
    cols.append(np.array([buf[p - 2 * DAY + 1: p - DAY + 1].mean() for p in pos])[:, None])
    if ctx.exog is not None:
        cols.append(ctx.exog[pos])
    return np.hstack(cols)


def _make_model(kind: str, seed: int):
    if kind == "ridge":
        return make_pipeline(StandardScaler(), RidgeCV(alphas=np.logspace(-2, 3, 12)))
    if kind == "gbr":
        return HistGradientBoostingRegressor(max_iter=250, learning_rate=0.07, max_depth=4, min_samples_leaf=12, random_state=seed)
    raise ValueError(f"unknown method {kind!r}")


def _fit(kind: str, y: np.ndarray, end: int, ctx: _Ctx, seed: int):
    pos = np.arange(ctx.first_pos, end)
    X = _feat(pos, y, ctx)
    m = _make_model(kind, seed)
    m.fit(X, y[pos])
    return m


def _recursive(model, y: np.ndarray, origin: int, H: int, ctx: _Ctx) -> np.ndarray:
    """Forecast positions origin..origin+H-1 using data strictly before ``origin``; 24 h blocks."""
    buf = np.concatenate([y[:origin], np.full(H, np.nan)])
    out = np.empty(H)
    for s in range(0, H, DAY):
        pos = np.arange(origin + s, origin + min(s + DAY, H))
        pred = model.predict(_feat(pos, buf, ctx))
        buf[pos] = pred
        out[s: s + len(pos)] = pred
    return out


def _bucket(h_idx: np.ndarray, edges: tuple) -> np.ndarray:
    """horizon step index (0-based) -> bucket 0..len(edges)."""
    return np.searchsorted(np.asarray(edges), h_idx, side="right")


def _rolling(model, y: np.ndarray, lo: int, hi: int, H: int, step: int, ctx: _Ctx):
    """Rolling-origin forecasts with origins in [lo, hi-H]; returns (pred, actual, horizon_idx)."""
    preds, acts, hid = [], [], []
    for o in range(lo, hi - H + 1, step):
        p = _recursive(model, y, o, H, ctx)
        preds.append(p)
        acts.append(y[o: o + H])
        hid.append(np.arange(H))
    if not preds:
        raise InsufficientDataError("block too short for the requested horizon")
    return np.concatenate(preds), np.concatenate(acts), np.concatenate(hid)


def _metrics(pred: np.ndarray, act: np.ndarray, floor_frac: float) -> dict:
    err = act - pred
    floor = floor_frac * float(np.max(np.abs(act)))
    mask = np.abs(act) > max(floor, 1e-9)
    mape = float(np.mean(np.abs(err[mask] / act[mask])) * 100) if mask.any() else float("nan")
    denom = float(np.sum(np.abs(act)))
    return {
        "mape_pct": round(mape, 3),
        "wape_pct": round(float(np.sum(np.abs(err)) / denom * 100), 3) if denom else float("nan"),
        "rmse": round(float(np.sqrt(np.mean(err ** 2))), 4),
        "mae": round(float(np.mean(np.abs(err))), 4),
        "n_points": int(len(act)),
    }


_FACTOR_TEXT = {
    "time_of_day": "Daily load shape (hour-of-day pattern)",
    "weekday_pattern": "Weekday / weekend behaviour",
    "same_hour_yesterday": "Load at the same hour yesterday (24 h lag)",
    "same_hour_last_week": "Load at the same hour last week (168 h lag)",
    "previous_day_level": "Overall level of the previous day",
}


def _group(name: str) -> str:
    if name.startswith("exog:"):
        return name
    if name == "lag_24h":
        return "same_hour_yesterday"
    if name == "lag_168h":
        return "same_hour_last_week"
    if name == "prev_day_mean":
        return "previous_day_level"
    if name.startswith("dow_") or name.startswith("wkend_"):
        return "weekday_pattern"
    return "time_of_day"


def _factors(kind: str, model, names: list, y: np.ndarray, ctx: _Ctx, lo: int, hi: int, seed: int) -> list:
    if kind == "ridge":
        coefs = np.abs(model.named_steps["ridgecv"].coef_)  # features standardised -> comparable
        imp = dict(zip(names, coefs))
        how = "absolute standardised ridge coefficients"
    else:
        pos = np.arange(max(lo, ctx.first_pos), hi)
        X = _feat(pos, y, ctx)
        r = permutation_importance(model, X, y[pos], n_repeats=5, random_state=seed, scoring="neg_mean_squared_error")
        imp = dict(zip(names, np.clip(r.importances_mean, 0, None)))
        how = "permutation importance on the calibration block"
    tot: dict[str, float] = {}
    for n, v in imp.items():
        tot[_group(n)] = tot.get(_group(n), 0.0) + float(v)
    s = sum(tot.values()) or 1.0
    out = [
        {"factor": g, "description": _FACTOR_TEXT.get(g, f"Exogenous driver {g.split(':', 1)[-1]}"), "importance_pct": round(v / s * 100, 1), "basis": how}
        for g, v in sorted(tot.items(), key=lambda kv: -kv[1])
    ]
    return out


# --------------------------------------------------------------------------- public API
def forecast_load(
    series: pd.Series,
    config: Optional[ForecastConfig] = None,
    *,
    exog: Optional[pd.DataFrame] = None,
    exog_future: Optional[pd.DataFrame] = None,
) -> ForecastResult:
    """Fit, validate (rolling-origin back-test) and forecast the next ``horizon_h`` hours.

    ``series``: DatetimeIndex (tz-aware UTC preferred; naive = UTC) of load values (kW, A, kVA, ...).
    Returns a :class:`ForecastResult` with ``data_class == "forecast"``.
    """
    cfg = config or ForecastConfig()
    H = int(cfg.horizon_h)
    if not 1 <= H <= 96:
        raise ValueError("horizon_h must be in 1..96")
    h, warnings = _prepare(series, cfg)
    n = len(h)
    n_days = n / 24
    if n_days < cfg.min_history_days:
        raise InsufficientDataError(f"need >= {cfg.min_history_days} days of history, got {n_days:.1f}")
    if exog is not None and exog_future is None:
        raise ValueError("exog_future is required when exog is supplied")

    blk = int(min(7, max(3, round(0.15 * n_days))))
    cal_h = (cfg.calibration_days or blk) * 24
    test_h = (cfg.test_days or blk) * 24
    cal_h = max(cal_h, H + 2 * cfg.origin_step_h)
    test_h = max(test_h, H + 2 * cfg.origin_step_h)
    train_end = n - cal_h - test_h
    cal_end = n - test_h
    use168 = cfg.use_weekly_lag if cfg.use_weekly_lag is not None else (train_end >= 21 * 24)
    if train_end < (WEEK if use168 else 2 * DAY) + 3 * DAY:
        raise InsufficientDataError("history too short to leave a training window after calibration/test blocks")
    if train_end < 14 * 24:
        warnings.append(f"short training window ({train_end / 24:.1f} days) - treat the interval widths as approximate")

    y = h.values.astype(float)
    full_idx = h.index.append(pd.date_range(h.index[-1] + pd.Timedelta(hours=1), periods=H, freq="1h"))
    exog_mat, exog_names = None, []
    if exog is not None:
        e_hist = exog.copy()
        e_fut = exog_future.copy()  # type: ignore[union-attr]
        for e in (e_hist, e_fut):
            if e.index.tz is None:
                e.index = e.index.tz_localize("UTC")
        e_all = pd.concat([e_hist, e_fut]).sort_index()
        e_all = e_all[~e_all.index.duplicated(keep="last")].reindex(full_idx).interpolate(limit_direction="both")
        exog_mat, exog_names = e_all.values.astype(float), [str(c) for c in e_all.columns]
    ctx = _Ctx(cal=_calendar(full_idx, cfg.tz), exog=exog_mat, exog_names=exog_names, use_lag168=bool(use168))
    names = ctx.names

    kinds = ["ridge", "gbr"] if cfg.method == "auto" else [cfg.method]
    cal_lo = max(train_end, ctx.first_pos)
    selection: dict[str, dict] = {}
    fitted = {}
    for k in kinds:
        m = _fit(k, y, train_end, ctx, cfg.random_state)
        fitted[k] = m
        p, a, hid = _rolling(m, y, train_end, cal_end, H, cfg.origin_step_h, ctx)
        selection[k] = {"calibration_wape_pct": _metrics(p, a, cfg.mape_floor_fraction)["wape_pct"], "_p": p, "_a": a, "_h": hid}
    best = min(kinds, key=lambda k: selection[k]["calibration_wape_pct"])
    p_cal, a_cal, h_cal = selection[best]["_p"], selection[best]["_a"], selection[best]["_h"]

    # --- interval calibration from out-of-sample residuals per horizon bucket
    edges = (6, 24) if H > 24 else (6,)
    q_lo, q_hi = (1 - cfg.coverage) / 2, 1 - (1 - cfg.coverage) / 2
    resid_all = a_cal - p_cal
    b_cal = _bucket(h_cal, edges)
    residuals = {int(b): resid_all[b_cal == b] for b in np.unique(b_cal)}
    quant = {b: (float(np.quantile(r, q_lo)), float(np.quantile(r, q_hi))) for b, r in residuals.items() if len(r) >= 20}
    if not quant:
        raise InsufficientDataError("not enough calibration residuals")
    fallback_q = (float(np.quantile(resid_all, q_lo)), float(np.quantile(resid_all, q_hi)))

    def _q(b: int) -> tuple[float, float]:
        return quant.get(b, fallback_q)

    # --- held-out test block (never used for fit/selection/calibration)
    m_test = fitted[best]  # fitted on train only
    p_t, a_t, h_t = _rolling(m_test, y, cal_end, n, H, cfg.origin_step_h, ctx)
    metrics = _metrics(p_t, a_t, cfg.mape_floor_fraction)
    lo_t = p_t + np.array([_q(int(b))[0] for b in _bucket(h_t, edges)])
    up_t = p_t + np.array([_q(int(b))[1] for b in _bucket(h_t, edges)])
    metrics["interval_coverage_pct"] = round(float(np.mean((a_t >= lo_t) & (a_t <= up_t)) * 100), 1)
    metrics["nominal_coverage_pct"] = round(cfg.coverage * 100, 1)
    metrics["mean_interval_width"] = round(float(np.mean(up_t - lo_t)), 4)
    by_b = {}
    bt = _bucket(h_t, edges)
    bounds = [0, *edges, H]
    for b in np.unique(bt):
        mm = _metrics(p_t[bt == b], a_t[bt == b], cfg.mape_floor_fraction)
        by_b[f"{bounds[int(b)] + 1}-{bounds[int(b) + 1]}h"] = {"mape_pct": mm["mape_pct"], "rmse": mm["rmse"]}
    metrics["by_horizon"] = by_b
    metrics["test_window"] = {"start": h.index[cal_end].isoformat(), "end": h.index[-1].isoformat(), "origins": int(len(range(cal_end, n - H + 1, cfg.origin_step_h)))}
    metrics["evaluation"] = "rolling-origin back-test on held-out block; model fitted on training block only"
    # naive baseline for context: same hour yesterday
    hh = np.arange(H) % DAY  # repeat the last observed day
    naive = np.concatenate([y[o - DAY: o][hh] for o in range(cal_end, n - H + 1, cfg.origin_step_h)])
    metrics["baseline_same_hour_yesterday"] = {k: v for k, v in _metrics(naive, a_t, cfg.mape_floor_fraction).items() if k in ("mape_pct", "wape_pct", "rmse")}

    factors = _factors(best, fitted[best], names, y, ctx, cal_lo, cal_end, cfg.random_state)

    # --- final refit on ALL data and forecast
    final = _fit(best, y, n, ctx, cfg.random_state)
    yhat = _recursive(final, y, n, H, ctx)
    if cfg.non_negative:
        yhat = np.clip(yhat, 0, None)
    hb = _bucket(np.arange(H), edges)
    lower = yhat + np.array([_q(int(b))[0] for b in hb])
    upper = yhat + np.array([_q(int(b))[1] for b in hb])
    if cfg.non_negative:
        lower = np.clip(lower, 0, None)
    pts = [ForecastPoint(full_idx[n + i].isoformat().replace("+00:00", "Z"), round(float(yhat[i]), 4), round(float(lower[i]), 4), round(float(upper[i]), 4)) for i in range(H)]
    warnings.append(f"prediction intervals calibrated on {int(len(range(train_end, cal_end - H + 1, cfg.origin_step_h)))} rolling origins; residuals are autocorrelated so coverage is approximate")
    return ForecastResult(
        method=f"{best}-calendar+lag features, recursive 24h blocks",
        model={"ridge": "RidgeCV (standardised)", "gbr": "HistGradientBoostingRegressor"}[best],
        horizon_h=H,
        train_window={"start": h.index[0].isoformat(), "end": h.index[-1].isoformat(), "points": n, "days": round(n_days, 2),
                      "fit_block_days": round(train_end / 24, 2), "calibration_days": round(cal_h / 24, 1), "test_days": round(test_h / 24, 1),
                      "weekly_lag_used": bool(use168), "model_selection": {k: round(v["calibration_wape_pct"], 3) for k, v in selection.items()}},
        metrics=metrics,
        interval={"nominal_coverage": cfg.coverage, "method": "empirical quantiles of out-of-sample rolling-origin residuals, per horizon bucket", "bucket_edges_h": list(edges)},
        contributing_factors=factors,
        points=pts,
        warnings=warnings,
        generated_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        _residuals=residuals,
        _bucket_edges=edges,
    )


# --------------------------------------------------------------------------- overload prediction
@dataclass
class OverloadPrediction:
    asset_rating: float
    limit: float
    limit_fraction: float
    will_exceed_point_forecast: bool
    first_crossing_ts: Optional[str]
    first_risk_ts: Optional[str]
    peak_forecast: float
    peak_ts: str
    peak_probability: float
    expected_hours_over_limit: float
    margin_pct: float
    risk_level: str
    per_step: list
    basis: str
    data_class: str = "forecast"

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def exceedance_probabilities(result: ForecastResult, limit: float) -> np.ndarray:
    """P(actual > limit) for every forecast step using the empirical residual distribution of
    the matching horizon bucket (falls back to a normal approximation of the interval)."""
    yhat = np.array([p.yhat for p in result.points])
    hb = _bucket(np.arange(len(yhat)), result._bucket_edges)
    probs = np.empty(len(yhat))
    z = float(_z(result.interval["nominal_coverage"]))
    for i, b in enumerate(hb):
        r = result._residuals.get(int(b))
        if r is not None and len(r) >= 20:
            probs[i] = float(np.mean(yhat[i] + r > limit))
        else:  # e.g. result re-created from dict: use half-width as sigma
            sigma = max((result.points[i].upper - result.points[i].lower) / (2 * z), 1e-9)
            probs[i] = float(1 - ndtr((limit - yhat[i]) / sigma))
    return probs


def _z(coverage: float) -> float:
    from scipy.special import ndtri

    return float(ndtri(0.5 + coverage / 2))


def predict_overload(
    source: Union[pd.Series, ForecastResult],
    rating: float,
    horizon_h: int = 24,
    *,
    limit_fraction: float = 1.0,
    risk_probability: float = 0.2,
    config: Optional[ForecastConfig] = None,
) -> OverloadPrediction:
    """Will the asset exceed ``rating * limit_fraction`` within ``horizon_h`` hours?

    ``rating`` must be in the same unit as the series (e.g. kVA vs kVA, A vs A).
    ``first_crossing_ts``: first hour where the *point* forecast exceeds the limit.
    ``first_risk_ts``: first hour where P(load > limit) >= ``risk_probability`` (empirical).
    Risk levels: ``high`` if the point forecast crosses or peak probability >= 0.5,
    ``medium`` if peak probability >= risk_probability, ``low`` if >= 5 %, else ``none``.
    """
    if isinstance(source, ForecastResult):
        res = source
    else:
        base = config or ForecastConfig()
        res = forecast_load(source, replace(base, horizon_h=max(base.horizon_h, horizon_h)))
    limit = float(rating) * limit_fraction
    n = min(horizon_h, len(res.points))
    probs = exceedance_probabilities(res, limit)[:n]
    yhat = np.array([p.yhat for p in res.points])[:n]
    ts = [p.ts for p in res.points][:n]
    cross = np.where(yhat > limit)[0]
    risk = np.where(probs >= risk_probability)[0]
    i_peak = int(np.argmax(yhat))
    peak_p = float(np.max(probs))
    level = "high" if (len(cross) or peak_p >= 0.5) else "medium" if peak_p >= risk_probability else "low" if peak_p >= 0.05 else "none"
    return OverloadPrediction(
        asset_rating=float(rating), limit=limit, limit_fraction=limit_fraction,
        will_exceed_point_forecast=bool(len(cross)),
        first_crossing_ts=ts[int(cross[0])] if len(cross) else None,
        first_risk_ts=ts[int(risk[0])] if len(risk) else None,
        peak_forecast=round(float(yhat[i_peak]), 4), peak_ts=ts[i_peak], peak_probability=round(peak_p, 4),
        expected_hours_over_limit=round(float(probs.sum()), 3),
        margin_pct=round((limit - float(yhat[i_peak])) / limit * 100, 2) if limit else float("nan"),
        risk_level=level,
        per_step=[{"ts": ts[i], "yhat": round(float(yhat[i]), 4), "p_exceed": round(float(probs[i]), 4)} for i in range(n)],
        basis="point forecast vs limit; probability from empirical out-of-sample residuals of the forecast model",
    )
