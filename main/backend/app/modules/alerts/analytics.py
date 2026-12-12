"""Periodic analytics evaluators (forecast · anomaly · losses · health · generation) that turn ENGINES-B results into alerts.

Every evaluator labels what it produced (`data_class`: forecast / ai_inferred / calculated) and records the method, the
evidence and the limitations in the alert. Nothing is presented as validated when it is not: when history is too short for the
forecasting engine (< 14 days) a clearly labelled seasonal-profile projection (`confidence: low`) is used instead.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import numpy as np
import pandas as pd
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.models.assets import Asset, Consumer
from app.models.base import utcnow
from app.models.telemetry import Telemetry, TelemetryLatest
from app.modules.alerts import catalog as cat
from app.modules.alerts import service as svc
from app.modules.alerts.models import Alert, AlertRule
from app.modules.alerts.rules import resolve_levels
from app.modules.telemetry import repository as repo

log = logging.getLogger("discom.alerts.analytics")

SEV_FROM_ANOMALY = {"critical": "high", "major": "medium", "warning": "low"}
ANOM_RANK = {"warning": 1, "major": 2, "critical": 3}


# ------------------------------------------------------------------ helpers
def hourly_series(db: Session, asset_id: str, field: str, frm: datetime, to: datetime, agg: str = "avg") -> pd.Series:
    s = repo.series(db, asset_id, [field], frm, to, bucket="1h", agg=agg)
    pts = [(p["ts"], p[field]) for p in s["points"] if p.get(field) is not None]
    if not pts:
        return pd.Series(dtype=float)
    idx = pd.DatetimeIndex([pd.Timestamp(t) for t, _ in pts])
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    return pd.Series([float(v) for _, v in pts], index=idx).sort_index()


def _candidates(db: Session, types: list[str], limit: int, min_loading: float | None = None) -> list[str]:
    q = select(TelemetryLatest.asset_id).where(TelemetryLatest.asset_type.in_(types))
    if min_loading is not None:
        q = q.where(TelemetryLatest.loading_pct >= min_loading)
        q = q.order_by(TelemetryLatest.loading_pct.desc())
    else:
        q = q.order_by(TelemetryLatest.asset_id)
    return list(db.scalars(q.limit(limit)))


def _apply(db: Session, em: svc.Emitter, rule: AlertRule, evaluated: set[str], flagged: dict[str, dict[str, Any]], now: datetime) -> dict[str, int]:
    """Raise alerts for flagged assets; clear this rule's alerts for evaluated-but-healthy assets."""
    raised = 0
    for aid, spec in flagged.items():
        _, action = svc.raise_alert(db, em, asset_id=aid, rule_code=rule.code, category=rule.category, source="analytics", now=now, force_write=True, **spec)
        raised += 1 if action == "created" else 0
    cleared = 0
    live = db.scalars(select(Alert).where(Alert.rule_code == rule.code, Alert.condition_active.is_(True), Alert.state.in_(svc.LIVE))).all()
    for a in live:
        if a.asset_id in evaluated and a.asset_id not in flagged:
            svc.clear_alert(db, em, a, now=now, reason="analytics no longer flags this asset")
            cleared += 1
    db.commit()
    em.flush()
    return {"evaluated": len(evaluated), "flagged": len(flagged), "raised": raised, "cleared": cleared}


# ------------------------------------------------------------------ predicted overload
def profile_projection(series: pd.Series, horizon_h: int, limit: float, risk_prob: float = 0.2) -> dict[str, Any]:
    """Transparent fallback for short histories: median hour-of-day profile scaled by the recent level.
    NOT a validated forecast — reported with `confidence: low` and the residual-based upper bound."""
    s = series.copy()
    hod = s.index.tz_convert("Asia/Kolkata").hour
    prof = s.groupby(hod).median()
    fitted = pd.Series([prof.get(h, np.nan) for h in hod], index=s.index)
    resid = (s - fitted).dropna()
    sigma = float(resid.std(ddof=1)) if len(resid) > 3 else float(s.std(ddof=1) if len(s) > 2 else 0.0)
    last24 = s.iloc[-24:]
    ref = fitted.iloc[-24:]
    scale = float(np.clip(last24.mean() / ref.mean(), 0.8, 1.3)) if ref.mean() not in (0, np.nan) and not math.isnan(ref.mean()) else 1.0
    start = s.index[-1] + pd.Timedelta(hours=1)
    steps = []
    for i in range(horizon_h):
        ts = start + pd.Timedelta(hours=i)
        h = ts.tz_convert("Asia/Kolkata").hour
        y = float(prof.get(h, s.mean())) * scale
        up = y + 1.645 * sigma
        steps.append({"ts": ts.isoformat(), "yhat": y, "upper": up})
    ymax = max(steps, key=lambda p: p["yhat"])
    crossing = next((p["ts"] for p in steps if p["yhat"] > limit), None)
    risk_ts = next((p["ts"] for p in steps if p["upper"] > limit), None)
    risk = "high" if crossing else ("medium" if risk_ts else "none")
    return {"risk_level": risk, "peak_forecast": ymax["yhat"], "peak_ts": ymax["ts"], "first_crossing_ts": crossing, "first_risk_ts": risk_ts,
            "peak_probability": None, "margin_pct": (limit - ymax["yhat"]) / limit * 100.0 if limit else None, "method": "seasonal_profile_projection",
            "confidence": "low", "sigma": sigma, "scale": scale, "history_hours": int(len(s)),
            "warnings": ["History shorter than the forecasting engine's minimum (14 days): using a median hour-of-day profile scaled to the latest 24 h. "
                         "Interval is residual-based and approximate; not a validated forecast."]}


def eval_predicted_overload(db: Session, rule: AlertRule, now: datetime) -> dict[str, Any]:
    from app.engines.forecast import ForecastConfig, InsufficientDataError, forecast_load, predict_overload

    p = rule.params or {}
    horizon, frac, risk_p = int(p.get("horizon_h", 24)), float(p.get("limit_fraction", 1.0)), float(p.get("risk_probability", 0.2))
    to = repo.time_anchor(db)
    frm = to - timedelta(days=int(p.get("history_days", 21)))
    ids = _candidates(db, list(rule.applies_to or []), int(p.get("max_assets", 30)), float(p.get("min_loading_pct", 55.0)))
    flagged: dict[str, dict[str, Any]] = {}
    evaluated: set[str] = set()
    limit = 100.0 * frac
    methods: dict[str, int] = {}
    for aid in ids:
        series = hourly_series(db, aid, "loading_pct", frm, to, agg="max")
        if len(series) < int(p.get("min_profile_days", 3)) * 24:
            continue
        evaluated.add(aid)
        ev: dict[str, Any]
        try:
            res = forecast_load(series, ForecastConfig(horizon_h=horizon, agg="max", non_negative=True))
            op = predict_overload(res, 100.0, horizon, limit_fraction=frac, risk_probability=risk_p)
            d = op.to_dict()
            ev = {"risk_level": d["risk_level"], "peak_forecast": d["peak_forecast"], "peak_ts": d["peak_ts"], "first_crossing_ts": d["first_crossing_ts"],
                  "first_risk_ts": d["first_risk_ts"], "peak_probability": d["peak_probability"], "margin_pct": d["margin_pct"], "expected_hours_over_limit": d["expected_hours_over_limit"],
                  "method": res.method, "model": res.model, "metrics": res.metrics, "train_window": res.train_window, "contributing_factors": res.contributing_factors[:6],
                  "warnings": res.warnings, "confidence": "model back-test (see metrics)"}
        except InsufficientDataError:
            ev = profile_projection(series, horizon, limit, risk_p)
        except Exception as e:  # noqa: BLE001
            log.warning("forecast failed for %s: %s", aid, e)
            continue
        methods[ev["method"]] = methods.get(ev["method"], 0) + 1
        if ev["risk_level"] not in ("high", "medium"):
            continue
        ctx = svc.ASSETS.get(db, aid)
        when = (ev.get("first_crossing_ts") or ev.get("first_risk_ts") or ev["peak_ts"])
        extra = (f"Forecast peak {ev['peak_forecast']:.0f} % of rating around {when} (method: {ev['method']}"
                 + (f", back-test MAPE {ev['metrics'].get('mape_pct', ev['metrics'].get('mape')):.1f} %" if isinstance(ev.get("metrics"), dict) and (ev["metrics"].get("mape_pct") or ev["metrics"].get("mape")) else "")
                 + ").")
        flagged[aid] = dict(severity="high" if ev["risk_level"] == "high" else "medium", data_class="forecast", metric="loading_pct", value=round(float(ev["peak_forecast"]), 1),
                            threshold=limit, unit="%", evidence={"forecast": ev, "horizon_h": horizon, "limit_pct": limit, "series_points": int(len(series)), "ts": to.isoformat()},
                            extra=extra, ctx=ctx, title=f"Predicted overload: {ctx.name if ctx else aid}")
    out = _apply(db, svc.Emitter(), rule, evaluated, flagged, now)
    out["methods"] = methods
    return out


# ------------------------------------------------------------------ anomaly / trend
def eval_anomaly(db: Session, rule: AlertRule, now: datetime) -> dict[str, Any]:
    from app.engines.anomaly import detect_anomalies

    p = rule.params or {}
    field = rule.metric or "p_kw"
    kind = {"ANOM_CONSUMPTION": "consumption", "LOAD_TREND": "loading", "VOLT_TREND": "voltage"}.get(rule.code, "generic")
    to = repo.time_anchor(db)
    frm = to - timedelta(days=int(p.get("window_days", 7)))
    recent = timedelta(hours=float(p.get("recent_hours", 6)))
    min_rank = ANOM_RANK.get(str(p.get("min_severity", "major")), 2)
    ids = _candidates(db, list(rule.applies_to or []), int(p.get("max_assets", 60)))
    flagged: dict[str, dict[str, Any]] = {}
    evaluated: set[str] = set()
    for aid in ids:
        s = hourly_series(db, aid, field, frm, to)
        if len(s) < 48:
            continue
        evaluated.add(aid)
        try:
            rep = detect_anomalies(s, kind=kind)
        except Exception as e:  # noqa: BLE001
            log.debug("anomaly failed for %s: %s", aid, e)
            continue
        cutoff = s.index[-1] - recent
        hit: dict[str, Any] | None = None
        if rule.code == "ANOM_CONSUMPTION":
            for iv in rep.intervals:
                if ANOM_RANK.get(iv.severity, 0) >= min_rank and pd.Timestamp(iv.end) >= cutoff:
                    hit = {"type": "interval", "severity": SEV_FROM_ANOMALY[iv.severity], "peak_value": iv.peak_value, "expected": iv.expected_at_peak,
                           "explanation": iv.explanation, "detail": iv.to_dict()}
                    break
        else:
            # significance gate: CUSUM also fires on the normal daily ramp (1–3 sigma shifts); only strong shifts are alert-worthy (rule param, editable)
            min_sigma = float(p.get("min_drift_sigma", 5.0))
            for d in rep.drift_events:
                if pd.Timestamp(d["alarm_ts"]) >= cutoff and abs(float(d.get("mean_shift_sigma") or 0.0)) >= min_sigma:
                    hit = {"type": "drift", "severity": "medium", "peak_value": None, "expected": None,
                           "explanation": f"Persistent {d['direction']} drift since {d['start_ts']} (mean shift {d['mean_shift']:.4g}, {d['mean_shift_sigma']:.1f} sigma)", "detail": d}
                    break
            if hit is None:
                for e in rep.rate_of_change_events:
                    if pd.Timestamp(e["ts"]) >= cutoff and abs(e.get("z", 0)) >= 6:
                        hit = {"type": "rate_of_change", "severity": "medium", "peak_value": None, "expected": None, "explanation": e["explanation"], "detail": e}
                        break
        if hit is None:
            continue
        ctx = svc.ASSETS.get(db, aid)
        flagged[aid] = dict(severity=hit["severity"], data_class="ai_inferred", metric=field, value=hit["peak_value"], threshold=hit["expected"], unit=rule.unit,
                            evidence={"anomaly": hit, "method": rep.method, "summary": rep.summary, "baseline": rep.baseline_info, "window_days": p.get("window_days", 7), "ts": to.isoformat()},
                            extra=hit["explanation"], ctx=ctx)
    return _apply(db, svc.Emitter(), rule, evaluated, flagged, now)


# ------------------------------------------------------------------ losses (energy balance)
def eval_losses(db: Session, rule: AlertRule, now: datetime) -> dict[str, Any]:
    from app.engines.losses import EnergyNode, LossConfig, analyze_energy_balance

    p = rule.params or {}
    to = repo.time_anchor(db)
    frm = to - timedelta(hours=float(p.get("window_h", 24)))
    rows = db.execute(select(Telemetry.asset_id, func.max(Telemetry.energy_kwh) - func.min(Telemetry.energy_kwh), func.count())
                      .where(Telemetry.ts >= frm, Telemetry.ts <= to, Telemetry.asset_type.in_(("feeder", "distribution_transformer")), Telemetry.energy_kwh.isnot(None))
                      .group_by(Telemetry.asset_id)).all()
    delta = {a: (float(d or 0.0), n) for a, d, n in rows}
    dts_by_feeder: dict[str, list[str]] = {}
    for a in svc.ASSETS.values(db):
        if a.asset_type == "distribution_transformer" and a.feeder_id:
            dts_by_feeder.setdefault(a.feeder_id, []).append(a.asset_id)
    levels = resolve_levels(rule.levels)
    warn = next((lv["value"] for lv in reversed(levels) if lv["severity"] == "medium"), 10.0)
    crit = next((lv["value"] for lv in levels if lv["severity"] == "high"), 15.0)
    cfg = LossConfig(thresholds={"network": (warn, crit), "substation": (warn, crit), "feeder": (warn, crit), "dt": (warn, crit)}, min_input_kwh=float(p.get("min_input_kwh", 500.0)))
    flagged: dict[str, dict[str, Any]] = {}
    evaluated: set[str] = set()
    for fid in _candidates(db, ["feeder"], int(p.get("max_assets", 60))):
        fin = delta.get(fid)
        dts = dts_by_feeder.get(fid, [])
        if not fin or fin[0] < float(p.get("min_input_kwh", 500.0)) or not dts:
            continue
        have = [d for d in dts if d in delta and delta[d][0] > 0]
        if len(have) < max(1, math.ceil(0.8 * len(dts))):  # incomplete data → don't guess
            continue
        evaluated.add(fid)
        children = [EnergyNode(id=d, level="dt", input_kwh=delta[d][0], name=(svc.ASSETS.get(db, d).name if svc.ASSETS.get(db, d) else d)) for d in have]
        root = EnergyNode(id=fid, level="feeder", input_kwh=fin[0], name=fid, children=children)
        try:
            an = analyze_energy_balance(root, cfg)
        except ValueError as e:  # e.g. children exceed input (metering inconsistency) — report as data-quality, not as a loss
            log.info("loss balance rejected for %s: %s", fid, e)
            continue
        n = an.root
        pct = n.cumulative_loss_pct if n.cumulative_loss_pct is not None else n.stage_loss_pct
        if pct is None:
            continue
        sev, thr = None, None
        for lv in levels:
            if pct >= lv["value"]:
                sev, thr = lv["severity"], lv["value"]
                break
        if sev is None:
            continue
        ctx = svc.ASSETS.get(db, fid)
        delivered = sum(delta[d][0] for d in have)
        flagged[fid] = dict(severity=sev, data_class="calculated", metric="loss_pct", value=round(pct, 2), threshold=thr, unit="%",
                            evidence={"input_kwh": round(fin[0], 1), "delivered_to_dts_kwh": round(delivered, 1), "loss_kwh": round(fin[0] - delivered, 1), "loss_pct": pct,
                                      "window_h": p.get("window_h", 24), "dts_counted": len(have), "dts_total": len(dts), "engine_severity": n.severity,
                                      "suspected_cause": n.suspected_cause, "engine_evidence": n.evidence, "flags": n.flags, "warnings": an.warnings, "ts": to.isoformat(),
                                      "basis": "feeder head-end energy vs Σ downstream DT energy (billing data not available → commercial/technical split not attributed)"},
                            extra=n.evidence, ctx=ctx)
    return _apply(db, svc.Emitter(), rule, evaluated, flagged, now)


# ------------------------------------------------------------------ equipment health
def eval_health(db: Session, rule: AlertRule, now: datetime) -> dict[str, Any]:
    from app.engines.health import HealthConfig, TransformerHealthInput, assess_transformer

    p = rule.params or {}
    to = repo.time_anchor(db)
    frm = to - timedelta(days=int(p.get("window_days", 7)))
    types = list(rule.applies_to or [])
    ids = list(db.scalars(select(Asset.asset_id).where(Asset.asset_type.in_(types), Asset.deleted_at.is_(None)).order_by(Asset.asset_id).limit(int(p.get("max_assets", 250)))))
    cons = dict(db.execute(select(Consumer.dt_id, func.count()).where(Consumer.dt_id.isnot(None)).group_by(Consumer.dt_id)).all())
    outages: dict[str, int] = {}
    try:  # optional: 12-month outage counts from the outages module
        from app.modules.outages.service import outage_counts_by_asset

        outages = outage_counts_by_asset(db, now - timedelta(days=365))
    except Exception:  # noqa: BLE001
        pass
    min_rank = {"low": 1, "medium": 2, "high": 3, "critical": 4}.get(str(p.get("min_risk", "high")), 3)
    cfg = HealthConfig(loading_warn_pct=float(ss.get_setting("threshold.loading.normal_max", 80)), loading_high_pct=float(ss.get_setting("threshold.loading.warning_max", 90)),
                       loading_overload_pct=float(ss.get_setting("threshold.loading.high_max", 100)), temp_warn_c=float(ss.get_setting("threshold.temp.dt_warn_c", 85)),
                       temp_critical_c=float(ss.get_setting("threshold.temp.dt_critical_c", 95)))
    flagged: dict[str, dict[str, Any]] = {}
    evaluated: set[str] = set()
    updates: list[tuple[str, float]] = []
    for aid in ids:
        ctx = svc.ASSETS.get(db, aid)
        if ctx is None or not ctx.rated_kva:
            continue
        load = hourly_series(db, aid, "loading_pct", frm, to)
        if len(load) < 12:
            continue
        temp = hourly_series(db, aid, "temp_c", frm, to)
        wind = hourly_series(db, aid, "winding_temp_c", frm, to)
        age = None
        if ctx.commissioned_on:
            age = max(0.0, (now.date() - ctx.commissioned_on).days / 365.25)
        warn: list[str] = []
        if age is None:
            age = float(p.get("default_age_years", 10.0))
            warn.append(f"commissioning date unknown — age assumed {age:.0f} years")
        evaluated.add(aid)
        try:
            r = assess_transformer(TransformerHealthInput(
                asset_id=aid, name=ctx.name, rated_kva=float(ctx.rated_kva), age_years=age, kind="power" if ctx.asset_type == "power_transformer" else "distribution", loading_pct=load,
                oil_temp_c=temp if len(temp) else None, winding_temp_c=wind if len(wind) else None, ambient_c=float(p.get("ambient_c", 30.0)), outage_count_12m=outages.get(aid),
                consumers_affected=cons.get(aid)), cfg)
        except Exception as e:  # noqa: BLE001
            log.debug("health failed for %s: %s", aid, e)
            continue
        updates.append((aid, float(r.score)))
        if cat.rank(r.risk_class) < min_rank:
            continue
        flagged[aid] = dict(severity="high" if r.risk_class == "critical" else "medium", data_class="calculated", metric="health_score", value=round(r.score, 1),
                            threshold=None, unit="", evidence={"risk_class": r.risk_class, "score": r.score, "drivers": r.drivers[:5], "recommendations": r.recommendations[:5], "components": [c.to_dict() for c in r.components],
                                                               "remaining_life_indicative": r.remaining_life, "data_completeness_pct": r.data_completeness_pct, "warnings": r.warnings + warn,
                                                               "method": "IEEE C57.91 ageing + loading/temperature/age index (heuristic weights, not calibrated on failure data)", "ts": to.isoformat()},
                            extra=(r.drivers[0]["explanation"] if r.drivers else None), ctx=ctx, title=f"Equipment health {r.risk_class}: {ctx.name}")
    for aid, score in updates:  # keep the asset registry's health status current (assets:read consumers: GIS, asset pages)
        db.execute(update(Asset).where(Asset.asset_id == aid).values(health_score=round(score, 1)))
    return _apply(db, svc.Emitter(), rule, evaluated, flagged, now)


# ------------------------------------------------------------------ solar generation trend (physics check)
def eval_generation(db: Session, rule: AlertRule, now: datetime) -> dict[str, Any]:
    p = rule.params or {}
    min_irr, min_ratio, ref = float(p.get("min_irradiance_wm2", 250)), float(p.get("min_ratio", 0.5)), float(p.get("rated_ref_wm2", 1000))
    rows = db.scalars(select(TelemetryLatest).where(TelemetryLatest.asset_type.in_(list(rule.applies_to or [])))).all()
    stale_after = float(ss.get_setting("telemetry.stale_after_s", 120))
    flagged: dict[str, dict[str, Any]] = {}
    evaluated: set[str] = set()
    for r in rows:
        if (now - svc.as_utc(r.last_seen_at)).total_seconds() > stale_after or r.irradiance_wm2 is None or r.p_kw is None:
            continue
        ctx = svc.ASSETS.get(db, r.asset_id)
        rated = (ctx.rated_kw or ctx.rated_kva) if ctx else None
        if not rated or r.irradiance_wm2 < min_irr:
            continue
        evaluated.add(r.asset_id)
        expected = rated * r.irradiance_wm2 / ref * (r.availability_pct / 100.0 if r.availability_pct else 1.0)
        ratio = r.p_kw / expected if expected > 0 else 1.0
        if ratio >= min_ratio:
            continue
        flagged[r.asset_id] = dict(severity="high" if ratio < 0.2 else "medium", data_class="calculated", metric="p_kw", value=round(r.p_kw, 1), threshold=round(expected * min_ratio, 1), unit="kW",
                                   evidence={"expected_kw": round(expected, 1), "actual_kw": r.p_kw, "ratio": round(ratio, 3), "irradiance_wm2": r.irradiance_wm2, "availability_pct": r.availability_pct,
                                             "rated_kw": rated, "basis": "P_expected ≈ P_rated·G/1000 (clear-sky first-order check; excludes temperature derating)", "ts": r.ts.isoformat()},
                                   extra=f"Output is {ratio * 100:.0f} % of the irradiance-implied expectation.", ctx=ctx)
    return _apply(db, svc.Emitter(), rule, evaluated, flagged, now)


EVALUATORS: dict[str, Callable[[Session, AlertRule, datetime], dict[str, Any]]] = {
    "PRED_OVERLOAD": eval_predicted_overload, "ANOM_CONSUMPTION": eval_anomaly, "LOAD_TREND": eval_anomaly, "VOLT_TREND": eval_anomaly,
    "LOSS_ABNORMAL": eval_losses, "HEALTH_INDEX": eval_health, "GEN_TREND": eval_generation,
}


def run_rule(db: Session, code: str, now: datetime | None = None) -> dict[str, Any]:
    rule = db.scalar(select(AlertRule).where(AlertRule.code == code))
    if rule is None or code not in EVALUATORS:
        raise KeyError(code)
    return EVALUATORS[code](db, rule, now or utcnow())


def run_all(db: Session, now: datetime | None = None, only: set[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for rule in db.scalars(select(AlertRule).where(AlertRule.kind == "analytics", AlertRule.enabled.is_(True)).order_by(AlertRule.id)):
        if only and rule.code not in only:
            continue
        try:
            out[rule.code] = EVALUATORS[rule.code](db, rule, now or utcnow())
        except Exception as e:  # noqa: BLE001
            db.rollback()
            log.exception("analytics rule %s failed", rule.code)
            out[rule.code] = {"error": str(e)[:300]}
    return out
