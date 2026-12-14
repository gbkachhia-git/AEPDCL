"""Forecasting, predicted overloads, anomaly scans and transformer health (M17) on top of the ENGINES-B libraries.

Honesty about history: the validated forecasting engine needs >= 14 days. With less, a transparent *seasonal-profile projection*
(median hour-of-day profile, level-scaled to the last 24 h, interval from leave-one-day-out residuals) is used and every result says
`validated: false`, `confidence: low` and states the history it had. Anomaly detection on short history applies the engine's
materiality thresholds to drift events too and is labelled low-confidence. Nothing here is presented as validated unless it is.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import numpy as np
import pandas as pd
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.errors import unprocessable
from app.core.principal import Principal
from app.engines.anomaly import AnomalyConfig, detect_anomalies
from app.engines.forecast import ForecastConfig, InsufficientDataError, forecast_load, predict_overload
from app.engines.health import HealthConfig, TransformerHealthInput, assess_transformer, rank_assets
from app.modules.analytics import windows as W
from app.modules.analytics.network import Net, load_net, scope_assets
from app.modules.telemetry import repository as repo

log = logging.getLogger("discom.analytics.forecast")
TZ = "Asia/Kolkata"
ENGINE_MIN_DAYS = 14
MIN_HOURS_FALLBACK = 48


class InsufficientHistory(ValueError):
    pass


# ------------------------------------------------------------------------------------------------ series access
def history_window(db: Session, days: float) -> tuple[datetime, datetime]:
    t1 = W.floor_hour(repo.time_anchor(db))
    return t1 - timedelta(days=days), t1


def _ref(net: Net, aid: str) -> dict:
    r = net.assets.get(aid) or {}
    return {"asset_id": aid, "asset_type": r.get("asset_type"), "name": r.get("name") or aid}


def scope_series(db: Session, net: Net, scope: str, field: str, t0: datetime, t1: datetime) -> tuple[pd.Series, dict]:
    """Hourly series of `field` for an asset id or a scope ('network', 'zone:Z1', 'substation:SS01'). Sums P/Q/S over assets, means others."""
    sc = scope_assets(net, scope)
    if sc["kind"] in ("network", "region", "zone", "circle", "division", "substation") and sc["substations"]:
        types, ids, label = ("substation",), list(sc["substations"]), sc["name"]
        agg = "sum" if field in ("p_kw", "q_kvar", "s_kva") else "mean"
    elif scope in net.assets:
        r = net.assets[scope]
        types, ids, label, agg = (r["asset_type"],), [scope], r["name"], "mean"
    else:
        raise unprocessable(f"Unknown asset or scope '{scope}'.", "unknown_scope")
    hs = W.hourly_stats(db, types, t0, t1, asset_ids=ids)
    if hs.empty or field not in hs:
        return pd.Series(dtype=float), {"label": label, "ids": ids}
    g = hs.groupby("h")[field]
    s = (g.sum(min_count=1) if agg == "sum" else g.mean()).sort_index().dropna()
    s.index = pd.DatetimeIndex(s.index).tz_convert("UTC")
    return s.astype(float), {"label": label, "ids": ids, "n_assets": len(ids)}


# ------------------------------------------------------------------------------------------------ fallback forecaster
def profile_forecast(s: pd.Series, horizon_h: int = 24, coverage: float = 0.90, tz: str = TZ) -> dict:
    """Seasonal-profile projection (NOT a validated forecast). Returns the same keys as ForecastResult.to_dict()."""
    s = s.dropna()
    if len(s) < MIN_HOURS_FALLBACK:
        raise InsufficientHistory(f"need at least {MIN_HOURS_FALLBACK} hourly points ({MIN_HOURS_FALLBACK // 24} days), have {len(s)}")
    local = s.index.tz_convert(tz)
    df = pd.DataFrame({"y": s.values, "hour": local.hour, "date": local.date}, index=s.index)
    dates = sorted(df["date"].unique())
    prof = df.groupby("hour")["y"].median()
    pred = pd.Series(np.nan, index=df.index)
    if len(dates) >= 3:  # leave-one-day-out: honest out-of-sample residuals
        for d in dates:
            m = (df["date"] == d).to_numpy()
            p = df.loc[~m].groupby("hour")["y"].median()
            pred[m] = df.loc[m, "hour"].map(p).to_numpy()
    else:
        pred = df["hour"].map(prof)
    resid = (df["y"] - pred).dropna()
    in_sample = len(dates) < 3
    lo_q, hi_q = (1 - coverage) / 2, 1 - (1 - coverage) / 2
    q_lo, q_hi = float(resid.quantile(lo_q)), float(resid.quantile(hi_q))
    last = df.iloc[-24:]
    base = last["hour"].map(prof)
    scale = float(np.clip(last["y"].mean() / base.mean(), 0.85, 1.20)) if base.mean() not in (0.0,) and not math.isnan(base.mean()) else 1.0
    start = s.index[-1] + pd.Timedelta(hours=1)
    ts = pd.date_range(start, periods=horizon_h, freq="1h")
    hrs = ts.tz_convert(tz).hour
    yhat = np.array([float(prof.get(h, np.nan)) for h in hrs]) * scale
    yhat = np.where(np.isnan(yhat), float(s.mean()), yhat)
    points = [{"ts": t.isoformat(), "yhat": float(y), "lower": float(y + q_lo), "upper": float(y + q_hi)} for t, y in zip(ts, yhat)]
    # honest accuracy on the data we have (leave-one-day-out) + comparison with the naive "same hour yesterday" forecast
    ok = (pred.notna() & (df["y"].abs() > 0.05 * df["y"].abs().max()))
    mape = float((np.abs(df["y"][ok] - pred[ok]) / df["y"][ok].abs()).mean() * 100) if ok.any() else None
    rmse = float(np.sqrt(((df["y"] - pred).dropna() ** 2).mean())) if len(resid) else None
    mae = float(resid.abs().mean()) if len(resid) else None
    naive = df["y"].shift(24)
    okn = naive.notna() & (df["y"].abs() > 0.05 * df["y"].abs().max())
    naive_mape = float((np.abs(df["y"][okn] - naive[okn]) / df["y"][okn].abs()).mean() * 100) if okn.any() else None
    within = float(((resid >= q_lo) & (resid <= q_hi)).mean() * 100) if len(resid) else None
    n_days = len(s) / 24.0
    warns = [f"Limited history: {n_days:.1f} days available; the validated forecasting engine needs {ENGINE_MIN_DAYS}. "
             "This is a seasonal-profile projection (median hour-of-day profile scaled to the last 24 h), not a validated forecast."]
    if in_sample:
        warns.append("Fewer than 3 distinct days: residuals are in-sample, so the interval is optimistic.")
    else:
        warns.append("Interval = empirical 5-95% quantiles of leave-one-day-out residuals (approximate; weekday/weekend effects are not separated).")
    return {"data_class": "forecast", "method": "seasonal_profile_projection", "model": "median hour-of-day (IST) x recent-level scale", "horizon_h": horizon_h,
            "resolution_min": 60, "generated_at": datetime.now(timezone.utc).isoformat(), "validated": False, "confidence": "low",
            "train_window": {"start": s.index[0].isoformat(), "end": s.index[-1].isoformat(), "hours": int(len(s)), "days": round(n_days, 2)},
            "metrics": {"basis": "leave-one-day-out" if not in_sample else "in-sample", "mape_pct": mape, "mae": mae, "rmse": rmse, "naive_same_hour_yesterday_mape_pct": naive_mape,
                        "interval_empirical_coverage_pct": within, "nominal_coverage_pct": coverage * 100, "n_points": int(len(resid))},
            "interval": {"nominal_coverage": coverage, "lower_offset": q_lo, "upper_offset": q_hi},
            "contributing_factors": [{"factor": "Hour-of-day profile", "importance": 0.85, "detail": f"median of {len(dates)} observed days per hour (IST)"},
                                     {"factor": "Recent level", "importance": 0.15, "detail": f"profile scaled x{scale:.2f} to match the last 24 h"}],
            "points": points, "warnings": warns}


def run_forecast(db: Session, user: Optional[Principal], scope: str, metric: str = "p_kw", horizon_h: int = 24, history_days: Optional[float] = None) -> dict:
    net = load_net(db, user)
    if metric not in ("p_kw", "q_kvar", "s_kva", "loading_pct", "v_pu"):
        raise unprocessable("metric must be one of p_kw, q_kvar, s_kva, loading_pct, v_pu", "invalid_metric")
    if not 1 <= horizon_h <= 96:
        raise unprocessable("horizon_h must be 1..96", "invalid_horizon")
    days = float(history_days or ss.get_setting("analytics.forecast.history_days", 21))
    t0, t1 = history_window(db, days)
    s, meta = scope_series(db, net, scope, metric, t0, t1)
    unit = {"p_kw": "kW", "q_kvar": "kVAr", "s_kva": "kVA", "loading_pct": "%", "v_pu": "pu"}[metric]
    if len(s) < MIN_HOURS_FALLBACK:
        raise unprocessable(f"Not enough history for '{meta.get('label', scope)}' ({len(s)} hourly points; at least {MIN_HOURS_FALLBACK} needed).", "insufficient_history")
    hist_days = len(s) / 24.0
    res: dict
    if hist_days >= ENGINE_MIN_DAYS:
        try:
            r = forecast_load(s, ForecastConfig(horizon_h=horizon_h, non_negative=(metric != "p_kw")))
            res = r.to_dict()
            res.update(validated=True, confidence="medium" if (res["metrics"].get("coverage_pct") or 0) >= 80 else "low")
        except InsufficientDataError:
            res = profile_forecast(s, horizon_h)
    else:
        res = profile_forecast(s, horizon_h)
    keep = s.iloc[-min(len(s), 7 * 24):]
    res.update({"scope": {"id": scope, "label": meta.get("label"), **({"n_assets": meta.get("n_assets")} if meta.get("n_assets") else {})}, "metric": metric, "unit": unit,
                "history": [{"ts": t.isoformat(), "value": float(v)} for t, v in keep.items()], "history_hours": int(len(s)),
                "source": "telemetry (hourly aggregation of stored samples)"})
    return res


# ------------------------------------------------------------------------------------------------ overload screening
_ACTIONS = {
    "distribution_transformer": "Plan load transfer to an adjacent DT or DT augmentation; check phase balance and LT feeder loading; schedule an inspection before the predicted peak.",
    "power_transformer": "Prepare load transfer to another transformer section through the bus coupler/tie, review the OLTC and capacitor support, and alert the control room before the predicted peak.",
    "feeder": "Review a feeder reconfiguration (tie switch) to relieve the feeder, and check the conductor ampacity; consider capacitor support to reduce reactive current.",
}


def overload_screen(db: Session, user: Optional[Principal], horizon_h: int = 24, limit_fraction: Optional[float] = None, min_risk: str = "low",
                    types: Optional[list] = None, use_engine_top: int = 30) -> dict:
    net = load_net(db, user)
    lf = float(limit_fraction if limit_fraction is not None else ss.get_setting("analytics.forecast.limit_fraction", 1.0))
    warn_pct = float(ss.get_setting("threshold.loading.warning_max", 90))
    min_load = float(ss.get_setting("analytics.forecast.min_loading_pct", 50))
    days = float(ss.get_setting("analytics.forecast.history_days", 21))
    t0, t1 = history_window(db, days)
    types = types or ["power_transformer", "distribution_transformer", "feeder"]
    ids = [a for a, r in net.assets.items() if r["asset_type"] in types]
    hs = W.hourly_stats(db, tuple(types), t0, t1, asset_ids=ids)
    rows, nearest, skipped, engine_n = [], [], 0, 0
    limit = 100.0 * lf
    risk_rank = {"none": 0, "low": 1, "medium": 2, "high": 3}
    hist_hours = 0
    cand = []
    for a, g in hs.groupby("asset_id"):
        g = g.sort_values("h")
        s = pd.Series(g["loading_pct"].values, index=pd.DatetimeIndex(g["h"]).tz_convert("UTC")).dropna()
        hist_hours = max(hist_hours, len(s))
        if len(s) < MIN_HOURS_FALLBACK:
            skipped += 1
            continue
        cand.append((a, s))
    cand.sort(key=lambda x: -float(x[1].iloc[-24:].max()))
    for k, (a, s) in enumerate(cand):
        peak_now = float(s.iloc[-24:].max())
        method, validated, conf, prob = "seasonal_profile_projection", False, "low", None
        try:
            if len(s) / 24.0 >= ENGINE_MIN_DAYS and engine_n < use_engine_top and peak_now >= min_load:
                op = predict_overload(s, 100.0, horizon_h, limit_fraction=lf)
                engine_n += 1
                d = op.to_dict()
                peak, peak_ts, cross, risk_ts = d["peak_forecast"], d["peak_ts"], d["first_crossing_ts"], d["first_risk_ts"]
                level, prob, method, validated, conf = d["risk_level"], d["peak_probability"], "forecast_load + predict_overload (validated engine)", True, "medium"
                if level == "none" and peak >= warn_pct:
                    level = "low"
            else:
                f = profile_forecast(s, horizon_h)
                pts = f["points"]
                top = max(pts, key=lambda p: p["yhat"])
                peak, peak_ts = top["yhat"], top["ts"]
                cross = next((p["ts"] for p in pts if p["yhat"] > limit), None)
                risk_ts = next((p["ts"] for p in pts if p["upper"] > limit), None)
                level = "high" if cross else "medium" if risk_ts else "low" if peak >= warn_pct else "none"
        except Exception as e:  # noqa: BLE001 - one asset must not break the screen
            log.debug("overload screen skipped %s: %s", a, e)
            skipped += 1
            continue
        r = net.assets[a]
        ev = (f"Forecast peak {peak:.0f}% of rating at {peak_ts} (limit {limit:.0f}%); latest-24 h peak {peak_now:.0f}%. "
              + ("Point forecast crosses the limit." if cross else "Upper bound crosses the limit." if risk_ts else "Close to the warning band." if level == "low" else "Within limits."))
        row = ({**_ref(net, a), "rated_kva": r.get("rated_kva"), "rated_a": r.get("rated_a"), "substation_id": r.get("substation_id"), "feeder_id": r.get("feeder_id"),
                     "latest_24h_peak_loading_pct": round(peak_now, 1), "forecast_peak_loading_pct": round(float(peak), 1), "forecast_peak_ts": peak_ts,
                     "first_crossing_ts": cross, "first_risk_ts": risk_ts, "peak_probability": prob, "limit_pct": limit, "risk_level": level,
                     "margin_pct": round(limit - float(peak), 1), "method": method, "validated": validated, "confidence": conf, "evidence": ev,
                     "recommended_action": _ACTIONS.get(r["asset_type"], ""), "lat": r.get("lat"), "lon": r.get("lon"), "data_class": "forecast"})
        nearest.append(row)
        if risk_rank[level] >= risk_rank[min_risk]:
            rows.append(row)
    rows.sort(key=lambda r: (-risk_rank[r["risk_level"]], -r["forecast_peak_loading_pct"]))
    nearest.sort(key=lambda r: -r["forecast_peak_loading_pct"])
    n_days = hist_hours / 24.0
    warns = []
    if n_days < ENGINE_MIN_DAYS:
        warns.append(f"Limited history ({n_days:.1f} days < {ENGINE_MIN_DAYS}): all rows use the labelled seasonal-profile projection (low confidence), not the validated engine.")
    if skipped:
        warns.append(f"{skipped} assets skipped (insufficient history or error).")
    return {"data_class": "forecast", "horizon_h": horizon_h, "limit_fraction": lf, "history_days": round(n_days, 2), "validated_engine_used_for": engine_n,
            "n_assets_screened": len(cand), "counts": {k: sum(1 for r in rows if r["risk_level"] == k) for k in ("high", "medium", "low")}, "items": rows, "closest_to_limit": nearest[:10], "warnings": warns,
            "generated_at": datetime.now(timezone.utc).isoformat()}


# ------------------------------------------------------------------------------------------------ anomaly scan
_KIND_SPECS = {
    "voltage": {"types": ("feeder", "distribution_transformer"), "field": "v_pu"},
    "loading": {"types": ("power_transformer", "distribution_transformer", "feeder"), "field": "loading_pct"},
    "consumption": {"types": ("feeder", "substation"), "field": "p_kw"},
    "losses": {"types": ("feeder",), "field": "__stage_loss_pct"},
}


def _material(rep, cfg: AnomalyConfig, level: float) -> dict:
    """Drift / rate-of-change events must also be material (same absolute/relative thresholds as the interval detector)."""
    thr = max(cfg.min_abs_dev, cfg.min_rel_dev * abs(level))
    drifts = [d for d in rep.drift_events if abs(d.get("mean_shift", 0.0)) >= thr]
    roc = rep.rate_of_change_events
    return {"drift": drifts, "roc": roc, "threshold": thr}


def anomaly_scan(db: Session, user: Optional[Principal], kind: str = "loading", limit: int = 40, max_assets: int = 150) -> dict:
    if kind not in _KIND_SPECS:
        raise unprocessable(f"kind must be one of {sorted(_KIND_SPECS)}", "invalid_kind")
    spec = _KIND_SPECS[kind]
    net = load_net(db, user)
    days = min(float(ss.get_setting("analytics.forecast.history_days", 21)), 14.0)
    t0, t1 = history_window(db, days)
    series: dict[str, pd.Series] = {}
    if kind == "losses":
        from app.modules.analytics import losses as L
        try:
            b = L.get_bundle(db, user, "72h")
        except Exception as e:  # no data in window
            raise unprocessable(f"Loss series unavailable: {getattr(e, 'message', e)}", "no_data")
        if b.feeder_stage_pct is not None:
            for f, row in b.feeder_stage_pct.iterrows():
                s = row.dropna()
                if len(s) >= 8:
                    series[f] = s.astype(float)
    else:
        ids = [a for a, r in net.assets.items() if r["asset_type"] in spec["types"]]
        hs = W.hourly_stats(db, spec["types"], t0, t1, asset_ids=ids)
        for a, g in hs.groupby("asset_id"):
            g = g.sort_values("h")
            s = pd.Series(g[spec["field"]].values, index=pd.DatetimeIndex(g["h"]).tz_convert("UTC")).dropna()
            if len(s) >= 24:
                series[a] = s.astype(float)
    order = sorted(series, key=lambda a: -float(series[a].std() or 0))[:max_assets]
    items, errors = [], 0
    hist_hours = max((len(s) for s in series.values()), default=0)
    for a in order:
        s = series[a]
        n_days = len(s) / 24.0
        try:
            cfg = AnomalyConfig.for_kind("consumption" if kind == "consumption" else kind, baseline="hour" if n_days < 14 else "hour_daytype",
                                         min_baseline_samples=2 if n_days < 14 else 4)
            ref_pts = 24 if len(s) >= 48 else None
            rep = detect_anomalies(s, kind if kind != "consumption" else "consumption", cfg, reference_points=ref_pts)
        except Exception:  # noqa: BLE001
            errors += 1
            continue
        mat = _material(rep, cfg, float(s.mean()))
        iv = rep.intervals
        if not iv and not mat["drift"] and not mat["roc"]:
            continue
        top = max(iv, key=lambda i: i.anomaly_score) if iv else None
        score = float(top.anomaly_score) if top else min(100.0, 10.0 * max([d.get("cusum", 0) for d in mat["drift"]] + [0]))
        sev = top.severity if top else "warning"
        items.append({**_ref(net, a), "kind": kind, "severity": sev, "anomaly_score": round(score, 1), "n_intervals": len(iv), "n_drift": len(mat["drift"]), "n_roc": len(mat["roc"]),
                      "top_interval": (top.to_dict() if top else None), "drift_events": mat["drift"][:2], "summary": rep.summary,
                      "explanation": (top.explanation if top else (mat["drift"][0]["explanation"] if mat["drift"] else "abrupt step change")),
                      "contributing_factors": (top.contributing_factors if top else []), "unit": rep.unit, "history_hours": int(len(s)),
                      "confidence": "low" if n_days < 7 else "medium", "evaluated_window": rep.evaluated_window, "data_class": "ai_inferred",
                      "lat": net.assets.get(a, {}).get("lat"), "lon": net.assets.get(a, {}).get("lon")})
    items.sort(key=lambda r: -r["anomaly_score"])
    n_days = hist_hours / 24.0
    warns = []
    if n_days < 7:
        warns.append(f"Limited history ({n_days:.1f} days): the seasonal baseline is weak, results are low-confidence indicators; weekday/weekend differences can look like anomalies.")
    if errors:
        warns.append(f"{errors} series could not be analysed.")
    return {"data_class": "ai_inferred", "kind": kind, "n_series": len(series), "n_analysed": len(order) - errors, "n_flagged": len(items), "items": items[:limit],
            "history_days": round(n_days, 2), "method": "seasonal robust z-score (median/MAD) + CUSUM drift + rate-of-change; drift/ROC filtered by the same materiality threshold",
            "warnings": warns, "generated_at": datetime.now(timezone.utc).isoformat()}


# ------------------------------------------------------------------------------------------------ transformer health
def _age_years(net: Net, aid: str, ref: datetime) -> tuple[float, bool]:
    r = net.row(aid)
    d = (r["attrs"].get("nameplate") or {}).get("install_date")
    try:
        dd = datetime.fromisoformat(str(d)).date() if d else r.get("commissioned_on")
    except ValueError:
        dd = r.get("commissioned_on")
    if dd is None:
        return 10.0, True
    return max((ref.date() - dd).days / 365.25, 0.0), False


def health_scan(db: Session, user: Optional[Principal], kind: str = "all", top: Optional[int] = None) -> dict:
    net = load_net(db, user)
    days = min(float(ss.get_setting("analytics.forecast.history_days", 21)), 14.0)
    t0, t1 = history_window(db, days)
    tr_types = {"power": "power_transformer", "distribution": "distribution_transformer"}
    use = [k for k in ("power", "distribution") if kind in ("all", k)]
    ids = [a for a, r in net.assets.items() if r["asset_type"] in [tr_types[k] for k in use]]
    if not ids:
        return {"data_class": "calculated", "items": [], "warnings": ["No transformers in scope."], "details": {}}
    hs = W.hourly_stats(db, tuple(tr_types[k] for k in use), t0, t1, asset_ids=ids)
    groups = {a: g.sort_values("h") for a, g in hs.groupby("asset_id")}
    amb = None
    try:
        sh = W.hourly_stats(db, ("solar_pv",), t0, t1)
        if not sh.empty and sh["ambient_c"].notna().any():
            amb = sh.groupby("h")["ambient_c"].mean().dropna()
            amb.index = pd.DatetimeIndex(amb.index).tz_convert("UTC")
    except Exception:  # noqa: BLE001
        amb = None
    tap = {r[0]: int(r[1]) for r in db.execute(text(
        "WITH x AS (SELECT asset_id, tap_pos, lag(tap_pos) OVER (PARTITION BY asset_id ORDER BY ts) lp FROM telemetry "
        "WHERE asset_type='power_transformer' AND ts >= :a AND ts < :b AND tap_pos IS NOT NULL) "
        "SELECT asset_id, count(*) FILTER (WHERE lp IS NOT NULL AND tap_pos <> lp) FROM x GROUP BY 1"), {"a": t0, "b": t1}).all()}
    outc: dict[str, int] = {}
    if db.execute(text("SELECT to_regclass('outage_affected')")).scalar():
        for r in db.execute(text("SELECT a.asset_id, count(DISTINCT o.id) FROM outage_affected a JOIN outages o ON o.id = a.outage_id "
                                 "WHERE o.started_at >= :s AND a.asset_id = ANY(:ids) GROUP BY 1"), {"s": t1 - timedelta(days=365), "ids": ids}).all():
            outc[r[0]] = int(r[1])
    ptr_consumers: dict[str, int] = {}
    for f_list in net.feeders.values():
        for f in f_list:
            p = net.attrs(f).get("ptr_id")
            if p:
                ptr_consumers[p] = ptr_consumers.get(p, 0) + sum(len(net.meters.get(d, [])) for d in net.dts.get(f, []))
    results, assumed_age, no_data = [], 0, 0
    cfg = HealthConfig()
    for a in ids:
        g = groups.get(a)
        r = net.row(a)
        if g is None or len(g) < 6:
            no_data += 1
            continue
        idx = pd.DatetimeIndex(g["h"]).tz_convert("UTC")
        mk = lambda col: (pd.Series(g[col].values, index=idx).dropna() if g[col].notna().any() else None)
        age, assumed = _age_years(net, a, t1)
        assumed_age += int(assumed)
        is_ptr = r["asset_type"] == "power_transformer"
        n_cons = ptr_consumers.get(a) if is_ptr else (r["attrs"].get("n_consumers") or len(net.meters.get(a, [])))
        inp = TransformerHealthInput(asset_id=a, name=r["name"], rated_kva=float(r.get("rated_kva") or 0) or 1.0, age_years=age, kind="power" if is_ptr else "distribution",
                                     loading_pct=mk("loading_pct"), oil_temp_c=mk("temp_c"), winding_temp_c=mk("winding_temp_c"),
                                     ambient_c=(amb if amb is not None and len(amb) >= 6 else None), tap_changer_operations=(tap.get(a) if is_ptr else None),
                                     outage_count_12m=outc.get(a, 0), criticality=1.0 + float(n_cons or 0) / 200.0, consumers_affected=int(n_cons) if n_cons else None)
        try:
            res = assess_transformer(inp, cfg)
        except Exception as e:  # noqa: BLE001
            log.debug("health failed %s: %s", a, e)
            no_data += 1
            continue
        if assumed:
            res.warnings.append("Commissioning/installation date unknown: age assumed 10 years.")
        results.append(res)
    ranked = rank_assets(results)
    by_id = {x.asset_id: x for x in results}
    items = []
    for row in ranked[: top or len(ranked)]:
        a = row["asset_id"]
        r = net.row(a)
        res = by_id[a]
        items.append({**row, **_ref(net, a), "substation_id": r.get("substation_id"), "feeder_id": r.get("feeder_id"), "rated_kva": r.get("rated_kva"),
                      "zone": net.attrs(r["substation_id"]).get("zone") if r.get("substation_id") in net.assets else None, "lat": r.get("lat"), "lon": r.get("lon"),
                      "recommendations": res.recommendations[:3], "warnings": res.warnings[:3]})
    counts = {k: sum(1 for x in results if x.risk_class == k) for k in ("low", "medium", "high", "critical")}
    warns = ["Health-index weights are engineering heuristics, not calibrated against failure data; remaining life is INDICATIVE only."]
    if assumed_age:
        warns.append(f"{assumed_age} transformers have no installation date: age assumed 10 years.")
    if no_data:
        warns.append(f"{no_data} transformers skipped (insufficient telemetry).")
    return {"data_class": "calculated", "n_assessed": len(results), "counts": counts, "items": items, "warnings": warns, "history_days": days,
            "generated_at": datetime.now(timezone.utc).isoformat(), "details": {a: by_id[a].to_dict() for a in by_id}}
