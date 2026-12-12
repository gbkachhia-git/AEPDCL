"""AI insights for the executive dashboard (M1 "AI Insights", M17).

Six independent producers, each wrapped so one failure never breaks the others (status per producer is returned):

    predicted_overload   ENGINES-B forecast.forecast_load / predict_overload on hourly loading %  (data_class "forecast")
                         — when history is too short for the regression model a seasonal-profile projection is used and labelled as such
    abnormal_consumption ENGINES-B anomaly.detect_anomalies(kind="consumption") on substation / feeder demand   ("ai_inferred")
    equipment_health     ENGINES-B health.assess_transformer + rank_assets (IEEE C57.91 ageing)                  ("calculated")
    voltage_prediction   per-asset OLS of v_pu on loading × typical daily extreme loading; confidence = R²     ("forecast")
    loss_hotspot         ENGINES-B losses.analyze_energy_balance + rank_hotspots on register energy             ("calculated")
    recommendation       rule-based corrective actions synthesised from the above and the live operational state ("ai_inferred")

Computation is cached (default 300 s) and runs in a background thread (single-flight); the API returns the last result with
`status: ready|computing|pending`. Nothing here is presented as a validated prediction: each item carries `data_class`, `method`,
`evidence` and — only where statistically justified (empirical exceedance probability, R²) — a `confidence`.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.db import SessionLocal
from app.core.deps import scope_unit_ids
from app.core.principal import Principal
from app.engines.anomaly import detect_anomalies
from app.engines.forecast import ForecastConfig, InsufficientDataError, forecast_load, predict_overload
from app.engines.health import HealthConfig, TransformerHealthInput, assess_transformer, rank_assets
from app.engines.losses import EnergyNode, LossConfig, analyze_energy_balance, rank_hotspots
from app.modules.dashboard import service
from app.modules.dashboard.common import TRANSFORMER_TYPES, Window, now_utc
from app.modules.telemetry import repository as repo

log = logging.getLogger("discom.dashboard.insights")
IST = "Asia/Kolkata"
SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


def _cfg(key: str, default: Any) -> Any:
    v = ss.get_setting(key, None)
    return default if v is None else v


def _local(ts: Any) -> str:
    try:
        return pd.Timestamp(ts).tz_convert(IST).strftime("%a %d %b %H:%M IST")
    except Exception:  # noqa: BLE001
        return str(ts)


def _asset_ref(a: dict[str, Any]) -> dict[str, Any]:
    return {"asset_id": a["asset_id"], "asset_type": a["asset_type"], "name": a["name"]}


def _item(kind: str, severity: str, title: str, summary: str, asset: dict | None, data_class: str, method: str, *, confidence: float | None = None,
          evidence: dict | None = None, recommendation: dict | None = None, horizon_h: float | None = None, org: int | None = None, key: str | None = None) -> dict[str, Any]:
    return {"id": f"{kind}:{key or (asset or {}).get('asset_id', title)}", "kind": kind, "severity": severity, "title": title, "summary": summary,
            "asset": asset, "data_class": data_class, "method": method, "confidence": None if confidence is None else round(float(confidence), 3),
            "evidence": evidence or {}, "recommendation": recommendation, "horizon_h": horizon_h, "_org": org}


def _action(label: str, route: str, query: dict | None = None) -> dict[str, Any]:
    return {"label": label, "route": route, "query": query or {}}


# =============================================================================================== data preparation
class Ctx:
    """Everything the producers need, loaded once per computation."""

    def __init__(self, db: Session):
        self.db = db
        self.now = repo.time_anchor(db)
        days = float(_cfg("dashboard.insights.lookback_days", 14))
        self.since = self.now - timedelta(days=days)
        self.th = ss.thresholds()
        self.assets: dict[str, dict[str, Any]] = {}
        for r in db.execute(text("""SELECT asset_id, asset_type, name, org_unit_id, feeder_id, substation_id, parent_asset_id, rated_kva, commissioned_on, attrs, health_score, status
                                    FROM assets WHERE deleted_at IS NULL AND asset_type IN ('substation','power_transformer','feeder','distribution_transformer','smart_meter')""")).mappings():
            self.assets[r["asset_id"]] = dict(r)
        df = pd.DataFrame(db.execute(text("""
            SELECT asset_id, asset_type, date_trunc('hour', ts) AS h, avg(p_kw) AS p, avg(loading_pct) AS l, avg(v_pu) AS v, max(temp_c) AS temp_max,
                   avg(temp_c) AS temp, avg(winding_temp_c) AS wt, max(ambient_temp_c) AS amb
            FROM telemetry WHERE asset_type IN ('substation','power_transformer','feeder','distribution_transformer') AND ts >= :since AND ts <= :now
            GROUP BY asset_id, asset_type, 3 ORDER BY asset_id, 3"""), {"since": self.since, "now": self.now}).all(),
                          columns=["asset_id", "asset_type", "h", "p", "l", "v", "temp_max", "temp", "wt", "amb"])
        if not df.empty:
            df["h"] = pd.to_datetime(df["h"], utc=True)
            for c in ("p", "l", "v", "temp_max", "temp", "wt", "amb"):
                df[c] = pd.to_numeric(df[c], errors="coerce")
        self.hourly: dict[str, pd.DataFrame] = {k: g.set_index("h").sort_index() for k, g in df.groupby("asset_id")} if not df.empty else {}
        self.consumers_by_dt = {r[0]: int(r[1]) for r in db.execute(text("SELECT dt_id, count(*) FROM consumers WHERE status='active' AND dt_id IS NOT NULL GROUP BY dt_id"))}
        self.consumers_by_sub = {r[0]: int(r[1]) for r in db.execute(text("SELECT substation_id, count(*) FROM consumers WHERE status='active' GROUP BY substation_id"))}
        self.meta: dict[str, dict[str, Any]] = {}  # producer -> what it analysed (shown to the user, also when it found nothing)

    def series(self, asset_id: str, col: str) -> pd.Series | None:
        df = self.hourly.get(asset_id)
        if df is None or col not in df:
            return None
        s = df[col].dropna()
        return s if len(s) else None

    def days(self, s: pd.Series) -> float:
        return (s.index[-1] - s.index[0]).total_seconds() / 86400.0 if len(s) > 1 else 0.0


# =============================================================================================== 1. predicted overloads
def _profile_projection(s: pd.Series, horizon_h: int) -> dict[str, Any]:
    """Seasonal-profile projection used when history is too short for the regression model: for each local hour of day take the
    mean of the most recent 3 days; the projected peak is the maximum of that profile. No interval => no confidence."""
    loc = s.copy()
    loc.index = loc.index.tz_convert(IST)
    recent = loc[loc.index >= loc.index[-1] - pd.Timedelta(days=3)]
    prof = recent.groupby(recent.index.hour).mean()
    hr = int(prof.idxmax())
    last = loc.index[-1]
    nxt = (last.normalize() + pd.Timedelta(hours=hr))
    while nxt <= last:
        nxt += pd.Timedelta(days=1)
    return {"peak": float(prof.max()), "peak_ts": nxt.tz_convert("UTC").isoformat(), "days_used": min(3.0, (loc.index[-1] - loc.index[0]).total_seconds() / 86400)}


def p_overloads(ctx: Ctx) -> list[dict]:
    lo = ctx.th["loading"]
    H = int(_cfg("dashboard.insights.horizon_h", 24))
    top_n = int(_cfg("dashboard.insights.top_n", 12))
    cands = []
    for aid, a in ctx.assets.items():
        if a["asset_type"] in (*TRANSFORMER_TYPES, "feeder"):
            s = ctx.series(aid, "l")
            if s is not None and len(s) >= 48:
                cands.append((float(s.tail(72).max()), aid, s))
    cands.sort(reverse=True)
    out: list[dict] = []
    errors = 0
    n_reg = n_proj = 0
    for peak_recent, aid, s in cands[: top_n * 2]:
        a = ctx.assets[aid]
        days = ctx.days(s)
        loc = s.copy()
        loc.index = loc.index.tz_convert(IST)
        daily_peaks = [round(float(v), 1) for v in loc.groupby(loc.index.date).max().tail(7)]  # observed daily maxima (evidence)
        try:
            if days >= 14:
                cfg = ForecastConfig(horizon_h=H, method="ridge")
            else:
                cfg = ForecastConfig(horizon_h=H, method="ridge", min_history_days=max(2, int(days) - 1), calibration_days=1, test_days=1, use_weekly_lag=False)
            res = forecast_load(s, cfg)
            n_reg += 1
            pk = predict_overload(res, 100.0, H, limit_fraction=lo["normal_max"] / 100.0)
            peak, peak_ts = pk.peak_forecast, pk.peak_ts
            method = f"{res.model} regression on calendar+lag features ({res.train_window.get('days', '?')} d training), 24 h horizon"
            metrics = res.metrics
            factors = [f.get("feature", f) if isinstance(f, dict) else f for f in (res.contributing_factors or [])[:3]]
            warns = list(res.warnings or [])
            level = lo["high_max"] if peak >= lo["high_max"] else (lo["warning_max"] if peak >= lo["warning_max"] else lo["normal_max"])
            p_exceed = predict_overload(res, 100.0, H, limit_fraction=level / 100.0).peak_probability
            confidence = p_exceed
            first = pk.first_crossing_ts
        except InsufficientDataError as e:
            prj = _profile_projection(s, H)
            n_proj += 1
            peak, peak_ts, method = prj["peak"], prj["peak_ts"], f"seasonal-profile projection ({prj['days_used']:.1f} d of history; regression model needs more history: {e})"
            metrics, factors, warns, confidence, first = None, ["time of day"], ["no prediction interval — projection only"], None, None
            level = lo["high_max"] if peak >= lo["high_max"] else (lo["warning_max"] if peak >= lo["warning_max"] else lo["normal_max"])
            p_exceed = None
        except Exception as e:  # noqa: BLE001
            errors += 1
            log.warning("forecast failed for %s: %s", aid, e)
            continue
        if peak < lo["normal_max"]:
            continue
        sev = "critical" if peak >= lo["high_max"] else ("high" if peak >= lo["warning_max"] else "medium")
        kind_txt = {"distribution_transformer": "DT", "power_transformer": "Power transformer", "feeder": "Feeder"}[a["asset_type"]]
        rec_text = (f"Plan load transfer / balancing before {_local(peak_ts)}; evaluate overload-relief options (tie-switch transfer, tap/capacitor support). "
                    + ("Consider augmentation if the daily peak keeps exceeding the limit." if a["asset_type"] != "feeder" else "Check feeder sections and tie capacity."))
        out.append(_item("predicted_overload", sev, f"{a['name'] or aid}: loading forecast to peak at {peak:.0f}% ({_local(peak_ts)})",
                         f"{kind_txt} {aid}: projected peak {peak:.1f}% of rating within {H} h"
                         + (f"; probability of exceeding {level:g}% ≈ {p_exceed:.0%}" if p_exceed is not None else "; projection only, no probability available") + ".",
                         _asset_ref(a), "forecast", method, confidence=confidence,
                         evidence={"peak_forecast_pct": round(peak, 1), "peak_ts": peak_ts, "first_crossing_ts": first, "limit_pct": level, "p_exceed": p_exceed,
                                   "recent_peak_pct": round(peak_recent, 1), "daily_peaks_pct": daily_peaks, "history_days": round(days, 1), "metrics": metrics, "contributing_factors": factors, "warnings": warns},
                         recommendation={"text": rec_text, "actions": [_action("Overload relief options", "/loadflow", {"scope": "feeder" if a["asset_type"] != "power_transformer" else "substation",
                                                                                                                         "id": a.get("feeder_id") or a.get("substation_id") or aid}),
                                                                       _action("Open asset", f"/assets/{aid}")]},
                         horizon_h=H, org=a["org_unit_id"]))
    ctx.meta["predicted_overload"] = {"assets_screened": len(cands[: top_n * 2]), "regression_forecasts": n_reg, "seasonal_projections": n_proj,
                                      "note": "regression model needs >= ~10 days of history; shorter history uses a labelled seasonal projection" if n_proj else None}
    if errors and not out:
        raise RuntimeError(f"forecast failed for {errors} assets")
    out.sort(key=lambda i: (SEV_ORDER[i["severity"]], -(i["evidence"]["peak_forecast_pct"])))
    return out[:top_n]


# =============================================================================================== 2. abnormal consumption
_SEV_MAP = {"critical": "critical", "major": "high", "high": "high", "moderate": "medium", "medium": "medium", "minor": "low", "low": "low"}


def p_anomalies(ctx: Ctx) -> list[dict]:
    out: list[dict] = []
    recent_h = float(_cfg("dashboard.insights.anomaly_recent_h", 12))
    for aid, a in ctx.assets.items():
        if a["asset_type"] not in ("substation", "feeder"):
            continue
        s = ctx.series(aid, "p")
        if s is None or len(s) < 72:
            continue
        try:
            rep = detect_anomalies(s, kind="consumption", include_scores=False)
        except Exception as e:  # noqa: BLE001
            log.debug("anomaly skipped for %s: %s", aid, e)
            continue
        recent = [i for i in rep.intervals if pd.Timestamp(i.end) >= s.index[-1] - pd.Timedelta(hours=recent_h)]
        if not recent:
            continue
        i = max(recent, key=lambda x: x.anomaly_score)
        sev = _SEV_MAP.get(str(i.severity).lower(), "medium")
        out.append(_item("abnormal_consumption", sev, f"{a['name'] or aid}: abnormal {('high' if i.direction in ('high', 'up', 'above') else 'low')} demand ({_local(i.peak_ts)})",
                         i.explanation or rep.summary, _asset_ref(a), "ai_inferred", rep.method, confidence=None,
                         evidence={"peak_value_kw": round(i.peak_value, 1), "expected_kw": round(i.expected_at_peak, 1), "peak_z": round(i.peak_z, 2), "score": round(i.anomaly_score, 2),
                                   "interval": {"start": i.start, "end": i.end}, "factors": i.contributing_factors, "baseline": rep.baseline_info},
                         recommendation={"text": "Verify the cause: unplanned load transfer, switching, metering/communication issue or genuine demand change; review the load trend.",
                                         "actions": [_action("Review RMS trend", "/rms", {"asset": aid}), _action("Open asset", f"/assets/{aid}")]}, org=a["org_unit_id"]))
    out.sort(key=lambda i: (SEV_ORDER[i["severity"]], -i["evidence"]["score"]))
    return out[: int(_cfg("dashboard.insights.top_n", 12))]


# =============================================================================================== 3. equipment health
def _age_years(a: dict[str, Any], now: datetime) -> tuple[float | None, bool]:
    if a.get("commissioned_on"):
        return max((now.date() - a["commissioned_on"]).days / 365.25, 0.0), False
    at = a.get("attrs") or {}
    for k in ("age_years", "age"):
        if isinstance(at.get(k), (int, float)):
            return float(at[k]), False
    for k in ("install_year", "commissioned_year", "year_of_manufacture"):
        if isinstance(at.get(k), (int, float)) and 1950 < at[k] <= now.year:
            return float(now.year - at[k]), False
    return None, True


def p_health(ctx: Ctx) -> list[dict]:
    results = []
    conf = HealthConfig()
    assumed_age = float(_cfg("dashboard.insights.assumed_age_years", 10))
    for aid, a in ctx.assets.items():
        if a["asset_type"] not in TRANSFORMER_TYPES or not a.get("rated_kva"):
            continue
        age, assumed = _age_years(a, ctx.now)
        n_cons = ctx.consumers_by_dt.get(aid, 0) if a["asset_type"] == "distribution_transformer" else ctx.consumers_by_sub.get(a.get("substation_id"), 0)
        amb = ctx.series(aid, "amb")
        inp = TransformerHealthInput(
            asset_id=aid, name=a["name"], rated_kva=float(a["rated_kva"]), age_years=age if age is not None else assumed_age,
            kind="power" if a["asset_type"] == "power_transformer" else "distribution", loading_pct=ctx.series(aid, "l"), oil_temp_c=ctx.series(aid, "temp"),
            winding_temp_c=ctx.series(aid, "wt"), ambient_c=float(amb.median()) if amb is not None else 30.0,
            criticality=1.0 + min(n_cons / 100.0, 2.0), consumers_affected=n_cons or None)
        try:
            r = assess_transformer(inp, conf)
        except Exception as e:  # noqa: BLE001
            log.debug("health skipped for %s: %s", aid, e)
            continue
        if assumed:
            r.warnings = [*r.warnings, f"age unknown — assumed {assumed_age:g} years"]
        results.append(r)
    ranked = rank_assets(results)
    risk_counts: dict[str, int] = {}
    for r in results:
        risk_counts[r.risk_class] = risk_counts.get(r.risk_class, 0) + 1
    ctx.meta["equipment_health"] = {"assessed": len(results), "by_risk": risk_counts, "min_score": round(min((r.score for r in results), default=0), 1)}
    by_id = {r.asset_id: r for r in results}
    # persist the health index on the asset registry (calculated; used by the asset list chips)
    changed = 0
    for r in results:
        a = ctx.assets[r.asset_id]
        if a.get("health_score") is None or abs(float(a["health_score"]) - r.score) >= 1.0:
            ctx.db.execute(text("UPDATE assets SET health_score = :s WHERE asset_id = :a"), {"s": round(float(r.score), 1), "a": r.asset_id})
            changed += 1
    if changed:
        ctx.db.commit()
    out = []
    sev_of = {"critical": "critical", "high": "high", "medium": "medium"}
    for row in ranked:
        if row["risk_class"] not in sev_of:
            continue
        r = by_id[row["asset_id"]]
        a = ctx.assets[row["asset_id"]]
        out.append(_item("equipment_health", sev_of[row["risk_class"]], f"{a['name'] or r.asset_id}: health index {r.score:.0f}/100 ({r.risk_class} risk)",
                         row.get("top_driver") or "Elevated thermal / loading stress.", _asset_ref(a), "calculated", "IEEE C57.91 ageing model + loading/temperature/age components (heuristic weights, uncalibrated)",
                         confidence=None, evidence={"score": round(r.score, 1), "risk_class": r.risk_class, "drivers": r.drivers[:3], "remaining_life_years_indicative": row.get("remaining_life_years_indicative"),
                                                    "data_completeness_pct": r.data_completeness_pct, "loss_of_life_pct_of_normal": r.loss_of_life_pct_of_normal, "warnings": r.warnings},
                         recommendation={"text": "; ".join(x if isinstance(x, str) else x.get("text", str(x)) for x in (r.recommendations or [])[:2]) or "Schedule inspection / oil sampling.",
                                         "actions": [_action("Open asset", f"/assets/{r.asset_id}"), _action("Maintenance records", f"/assets/{r.asset_id}", {"tab": "maintenance"})]},
                         org=a["org_unit_id"]))
    return out[: int(_cfg("dashboard.insights.top_n", 12))]


# =============================================================================================== 4. voltage-violation predictions
def p_voltage(ctx: Ctx) -> list[dict]:
    vt = ctx.th["voltage"]
    out: list[dict] = []
    for aid, a in ctx.assets.items():
        if a["asset_type"] not in ("distribution_transformer", "feeder"):
            continue
        df = ctx.hourly.get(aid)
        if df is None:
            continue
        d = df[["l", "v"]].dropna()
        d = d[d["v"] >= 0.2]
        if len(d) < 48:
            continue
        x, y = d["l"].to_numpy(float), d["v"].to_numpy(float)
        if np.ptp(x) < 5:
            continue
        b, a0 = np.polyfit(x, y, 1)
        pred = a0 + b * x
        ss_res, ss_tot = float(np.sum((y - pred) ** 2)), float(np.sum((y - y.mean()) ** 2))
        r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
        rmse = math.sqrt(ss_res / max(len(y) - 2, 1))
        if r2 < 0.5:
            continue
        loc = d.copy()
        loc.index = loc.index.tz_convert(IST)
        prof = loc["l"].groupby(loc.index.hour).mean()
        l_hi, l_lo = float(prof.max()), float(prof.min())
        v_low, v_high = a0 + b * l_hi, a0 + b * l_lo
        now_v = float(y[-1])
        flag, sev, direction, value, at = None, None, None, None, None
        margin = float(_cfg("dashboard.insights.voltage_margin_pu", 0.003))  # materiality: the prediction must be clearly outside the band
        if v_low < vt["normal_low"] - margin and now_v >= vt["normal_low"]:
            flag, direction, value, at, ld = "undervoltage", "low", v_low, "typical daily peak", l_hi
            sev = "high" if v_low < vt["warning_low"] else "medium"
        elif v_high > vt["normal_high"] + margin and now_v <= vt["normal_high"]:
            flag, direction, value, at, ld = "overvoltage", "high", v_high, "typical daily minimum load", l_lo
            sev = "high" if v_high > vt["warning_high"] else "medium"
        if not flag:
            continue
        out.append(_item("voltage_prediction", sev, f"{a['name'] or aid}: {flag} predicted ({value:.3f} pu at {at})",
                         f"Voltage–loading regression (R² {r2:.2f}, {len(y)} hourly samples) projects {value:.3f} pu at {ld:.0f}% loading; currently {now_v:.3f} pu. Band: {vt['normal_low']}–{vt['normal_high']} pu.",
                         _asset_ref(a), "forecast", "OLS regression of v_pu on loading × typical daily extreme loading", confidence=r2,
                         evidence={"predicted_v_pu": round(value, 4), "loading_pct_used": round(ld, 1), "current_v_pu": round(now_v, 4), "slope_pu_per_pct": round(float(b), 6),
                                   "r2": round(r2, 3), "rmse_pu": round(rmse, 4), "lower_bound_pu": round(value - 1.96 * rmse, 4), "upper_bound_pu": round(value + 1.96 * rmse, 4), "samples": len(y)},
                         recommendation={"text": ("Evaluate tap change / capacitor support or load re-balancing before the peak." if direction == "low" else "Check DER export and OLTC setpoint; evaluate tap adjustment."),
                                         "actions": [_action("What-if: voltage support", "/whatif", {"scope": "feeder", "id": a.get("feeder_id") or aid}), _action("Open asset", f"/assets/{aid}")]},
                         horizon_h=24, org=a["org_unit_id"]))
    out.sort(key=lambda i: (SEV_ORDER[i["severity"]], -abs(i["evidence"]["predicted_v_pu"] - 1.0)))  # worst deviation first
    return out[: int(_cfg("dashboard.insights.top_n", 12))]


# =============================================================================================== 5. power-loss hotspots
def p_losses(ctx: Ctx) -> list[dict]:
    """Substation -> feeder -> DT energy balance over the last 24 h on HT telemetry (all 15-min resolution, same registers/method).
    Stage loss of a feeder = feeder input - sum of DT inputs (HV line losses + unmetered); of a substation = substation input - sum of feeder inputs.
    DT->consumer losses are deliberately NOT evaluated: they need consumer-meter intervals as fine as the DT's (hourly meter data makes
    individual DT ratios scatter +-35 %), so they would be noise, not evidence."""
    end = ctx.now
    win = Window("24h", end - timedelta(hours=24), end, "1h")
    d = service.energy_deltas_by_asset(ctx.db, None, ["substation", "feeder", "distribution_transformer"], win)
    if not d:
        return []
    ok = lambda aid: aid in d and d[aid]["kwh"] > 0 and d[aid]["time_coverage"] >= 0.9  # noqa: E731
    dts_by_feeder: dict[str, list[str]] = {}
    feeders_by_sub: dict[str, list[str]] = {}
    for aid, a in ctx.assets.items():
        if a["asset_type"] == "distribution_transformer" and a.get("feeder_id"):
            dts_by_feeder.setdefault(a["feeder_id"], []).append(aid)
        elif a["asset_type"] == "feeder" and a.get("substation_id"):
            feeders_by_sub.setdefault(a["substation_id"], []).append(aid)
    subs: list[EnergyNode] = []
    for sid, fids in feeders_by_sub.items():
        if not ok(sid):
            continue
        fnodes = []
        for fid in fids:
            if not ok(fid):
                continue
            all_dts = dts_by_feeder.get(fid, [])
            dnodes = [EnergyNode(id=did, level="dt", name=ctx.assets[did]["name"], input_kwh=d[did]["kwh"]) for did in all_dts if ok(did)]
            if dnodes and len(dnodes) == len(all_dts):  # only feeders whose DTs are ALL measured (else the balance is incomplete)
                fnodes.append(EnergyNode(id=fid, level="feeder", name=ctx.assets[fid]["name"], input_kwh=d[fid]["kwh"], children=dnodes))
        if fnodes:
            subs.append(EnergyNode(id=sid, level="substation", name=ctx.assets[sid]["name"], input_kwh=d[sid]["kwh"], children=fnodes))
    if not subs:
        return []
    root = EnergyNode(id="NETWORK", level="network", name="Network", input_kwh=sum(x.input_kwh for x in subs), children=subs)
    wn, cr = float(ctx.th["loss"]["feeder_warn_pct"]), float(ctx.th["loss"]["feeder_critical_pct"])
    analysis = analyze_energy_balance(root, LossConfig(thresholds={"network": (wn, cr), "substation": (4.0, 8.0), "feeder": (wn, cr), "dt": (5.0, 8.0)}))
    top_n = int(_cfg("dashboard.insights.top_n", 12))
    out: list[dict] = []
    recs = {"feeder": "Inspect conductor joints/jumpers, overloaded sections and unmetered or unauthorised connections on the feeder.",
            "substation": "Check PTR no-load/copper losses, bus-section balance and station metering."}
    seen: set[str] = set()
    for h in rank_hotspots(analysis, top_n=top_n, min_severity="warning"):
        a = ctx.assets.get(h["id"])
        if not a or h["level"] in ("network", "dt"):
            continue
        seen.add(h["id"])
        node = analysis.nodes[h["id"]]
        pct = node.stage_loss_pct if node.stage_loss_pct is not None else (h["loss_pct"] or 0.0)  # HT stage loss (cumulative is undefined without DT outputs)
        out.append(_item("loss_hotspot", "high" if h["severity"] == "critical" else "medium", f"{a['name'] or h['id']}: {pct:.1f}% energy loss over 24 h ({h['severity']})", h.get("evidence") or "",
                         _asset_ref(a), "calculated", "energy balance on HT registers (input - sum of children), 24 h", confidence=None,
                         evidence={"level": h["level"], "loss_pct": round(pct, 2), "loss_kwh": h["loss_kwh"], "excess_kwh_over_warning": h["excess_kwh_over_warning"],
                                   **{k: h[k] for k in ("suspected_cause", "recommended_checks") if k in h}},
                         recommendation={"text": recs.get(h["level"], "Inspect the section."), "actions": [_action("Loss analytics", "/losses", {"asset": h["id"]}), _action("Open asset", f"/assets/{h['id']}")]},
                         horizon_h=-24, org=a["org_unit_id"]))
    if len(out) < 3:  # nothing (or little) above the thresholds: still tell the operator where HT losses are highest - as info, not as an alarm
        ranked = sorted([n for n in analysis.by_level("feeder") if n.stage_loss_pct is not None and n.id not in seen], key=lambda n: -n.stage_loss_pct)
        for n in ranked[: 3 - len(out)]:
            a = ctx.assets.get(n.id)
            if not a:
                continue
            out.append(_item("loss_hotspot", "info", f"{a['name'] or n.id}: highest HT loss ({n.stage_loss_pct:.1f}% of input, 24 h)",
                             f"Below the {wn:g}% warning threshold; listed because it is among the highest-loss feeders.", _asset_ref(a), "calculated",
                             "energy balance on HT registers (feeder input - sum of DT inputs), 24 h",
                             evidence={"level": "feeder", "loss_pct": round(n.stage_loss_pct, 2), "loss_kwh": round(n.stage_loss_kwh or 0, 1), "threshold_pct": wn},
                             recommendation={"text": "No action required unless the trend rises; review at the next maintenance round.", "actions": [_action("Open asset", f"/assets/{n.id}")]},
                             horizon_h=-24, org=a["org_unit_id"]))
    return out[:top_n]


# =============================================================================================== 6. recommended actions (rule based)
def p_actions(ctx: Ctx, produced: list[dict]) -> list[dict]:
    out: list[dict] = []
    th = ctx.th
    ops = service.operational(ctx.db, None, th)
    for t in ops["overloaded_transformers"]["items"][:3]:
        a = ctx.assets.get(t["asset_id"], {})
        out.append(_item("recommendation", "critical", f"Relieve overloaded {t['asset_type'].replace('_', ' ')} {t['asset_id']} ({t['loading_pct']:.0f}%)",
                         f"Live loading {t['loading_pct']:.1f}% exceeds the {th['loading']['high_max']:g}% limit.", {"asset_id": t["asset_id"], "asset_type": t["asset_type"], "name": t["name"]},
                         "ai_inferred", "rule: live overload → load transfer / tap / augmentation options", evidence={"loading_pct": t["loading_pct"], "limit_pct": th["loading"]["high_max"], "temp_c": t.get("temp_c")},
                         recommendation={"text": "Transfer part of the load through a normally-open tie, balance phases, and review augmentation; run overload-relief study before switching (operator approval required).",
                                         "actions": [_action("Overload relief options", "/loadflow", {"scope": "feeder", "id": t.get("feeder_id") or t["asset_id"]}), _action("Ask Copilot", "/copilot", {"q": f"Investigate overload on {t['asset_id']}"})]},
                         org=a.get("org_unit_id"), key=f"live-overload:{t['asset_id']}"))
    lv = ops["low_voltage"]
    if lv["count"]:
        worst = lv["items"][0]
        out.append(_item("recommendation", "high" if lv["critical"] else "medium", f"{lv['count']} low-voltage location(s); worst {worst['asset_id']} at {worst['v_pu']:.3f} pu",
                         f"{lv['critical']} critical, {lv['warning']} warning (normal band from {th['voltage']['normal_low']} pu).", {"asset_id": worst["asset_id"], "asset_type": worst["asset_type"], "name": worst["name"]},
                         "ai_inferred", "rule: low voltage → tap / capacitor / load balancing", evidence={"count": lv["count"], "critical": lv["critical"], "worst_v_pu": worst["v_pu"]},
                         recommendation={"text": "Evaluate OLTC tap raise or capacitor switching on the affected feeders and run the voltage-optimisation what-if.",
                                         "actions": [_action("What-if: voltage support", "/whatif", {"scope": "feeder", "id": worst.get("feeder_id") or worst["asset_id"]}), _action("Show locations", "/assets", {"voltage_lt": th["voltage"]["normal_low"]})]},
                         key="low-voltage"))
    if ops["outages"]["count"]:
        o0 = (ops["outages"]["items"] or [{}])[0]
        out.append(_item("recommendation", "critical", f"{ops['outages']['count']} active outage(s) affecting ~{ops['outages']['affected_consumers']} consumers",
                         "Supply lost in live telemetry.", {"asset_id": o0.get("asset_id"), "asset_type": o0.get("asset_type"), "name": o0.get("name")} if o0 else None, "ai_inferred",
                         "rule: outage → restoration options via alternate supply paths", evidence={"outages": ops["outages"]["count"], "affected_consumers": ops["outages"]["affected_consumers"]},
                         recommendation={"text": "Review restoration options through normally-open ties; any switching needs authorised operator approval.", "actions": [_action("Outages", "/outages", {"state": "active"}), _action("Ask Copilot", "/copilot", {"q": "Recommend restoration for the active outage"})]},
                         key="outage"))
    if ops["comm_failures"]["count"]:
        out.append(_item("recommendation", "medium", f"{ops['comm_failures']['count']} asset(s) not communicating",
                         "No data within the stale threshold; values for these assets are excluded from live statistics.", None, "ai_inferred", "rule: communication loss → check RTU/meter link",
                         evidence={"count": ops["comm_failures"]["count"], "by_type": ops["comm_failures"]["by_type"]},
                         recommendation={"text": "Check RTU/AMI link and power at the listed sites; escalate if a whole feeder is silent.", "actions": [_action("List assets", "/assets", {"comm": "stale"})]}, key="comm"))
    # attach concrete actions to the strongest forecast items (so the executive view has a short to-do list)
    picked: dict[str, dict] = {}
    for it in sorted([p for p in produced if p["kind"] in ("predicted_overload", "voltage_prediction", "equipment_health", "loss_hotspot") and p["severity"] != "info"],
                     key=lambda i: (SEV_ORDER[i["severity"]])):
        picked.setdefault(it["kind"], it)  # strongest item of each kind, at most one per kind
    for it in list(picked.values())[:3]:
        if it.get("recommendation"):
            out.append(_item("recommendation", it["severity"], f"Action: {it['title']}", it["recommendation"]["text"], it.get("asset"), "ai_inferred",
                             f"rule: derived from {it['kind']} ({it['data_class']})", confidence=it.get("confidence"), evidence={"source_insight": it["id"]},
                             recommendation=it["recommendation"], org=it.get("_org"), key=f"act:{it['id']}"))
    return out


# =============================================================================================== orchestration
PRODUCERS: list[tuple[str, Callable[..., list[dict]]]] = [
    ("predicted_overload", p_overloads), ("abnormal_consumption", p_anomalies), ("equipment_health", p_health),
    ("voltage_prediction", p_voltage), ("loss_hotspot", p_losses),
]
_state: dict[str, Any] = {"generated_at": None, "items": [], "producers": {}, "computing": False, "error": None, "duration_s": None}
_lock = threading.Lock()


def compute_all(db: Session) -> dict[str, Any]:
    t0 = time.perf_counter()
    ctx = Ctx(db)
    items: list[dict] = []
    prods: dict[str, Any] = {}
    for name, fn in PRODUCERS:
        t1 = time.perf_counter()
        try:
            r = fn(ctx)
            items += r
            prods[name] = {"status": "ok", "count": len(r), "ms": round((time.perf_counter() - t1) * 1000), **(ctx.meta.get(name) or {})}
        except Exception as e:  # noqa: BLE001 — isolate producers
            db.rollback()
            log.exception("insight producer %s failed", name)
            prods[name] = {"status": "error", "error": str(e)[:200], "ms": round((time.perf_counter() - t1) * 1000)}
    t1 = time.perf_counter()
    try:
        acts = p_actions(ctx, items)
        items += acts
        prods["recommendation"] = {"status": "ok", "count": len(acts), "ms": round((time.perf_counter() - t1) * 1000)}
    except Exception as e:  # noqa: BLE001
        db.rollback()
        log.exception("recommendation producer failed")
        prods["recommendation"] = {"status": "error", "error": str(e)[:200]}
    for it in items:  # scope safety: an item about an asset always carries that asset's org unit
        if it.get("_org") is None and it.get("asset") and it["asset"].get("asset_id") in ctx.assets:
            it["_org"] = ctx.assets[it["asset"]["asset_id"]]["org_unit_id"]
    items.sort(key=lambda i: (SEV_ORDER.get(i["severity"], 9), 0 if i["kind"] != "recommendation" else 1, -(i["confidence"] or 0)))
    return {"generated_at": now_utc(), "items": items, "producers": prods, "duration_s": round(time.perf_counter() - t0, 2), "data_as_of": ctx.now}


def _run_background() -> None:
    db = SessionLocal()
    try:
        res = compute_all(db)
        with _lock:
            _state.update(res, error=None)
    except Exception as e:  # noqa: BLE001
        log.exception("insight computation failed")
        with _lock:
            _state["error"] = str(e)[:300]
    finally:
        db.close()
        with _lock:
            _state["computing"] = False


def trigger(force: bool = False) -> bool:
    """Start a background recompute if none is running and (force or the cache is older than the TTL). Returns True if started."""
    ttl = float(_cfg("dashboard.insights.ttl_s", 300))
    with _lock:
        if _state["computing"]:
            return False
        ga = _state["generated_at"]
        if not force and ga is not None and (now_utc() - ga).total_seconds() < ttl:
            return False
        _state["computing"] = True
    threading.Thread(target=_run_background, name="dashboard-insights", daemon=True).start()
    return True


def reset() -> None:
    """Forget cached insights (tests)."""
    with _lock:
        _state.update(generated_at=None, items=[], producers={}, computing=False, error=None, duration_s=None)


def get_insights(db: Session, user: Principal, refresh: bool = False, wait: bool = False) -> dict[str, Any]:
    if wait:  # synchronous (tests / explicit): compute in the caller's session
        res = compute_all(db)
        with _lock:
            _state.update(res, error=None, computing=False)
    else:
        trigger(force=refresh)
    with _lock:
        snap = dict(_state)
    scope = scope_unit_ids(db, user)
    items = [{k: v for k, v in i.items() if k != "_org"} for i in snap["items"] if scope is None or i.get("_org") is None or i["_org"] in scope]
    status = "computing" if snap["computing"] and snap["generated_at"] is None else ("ready" if snap["generated_at"] else ("pending" if not snap["error"] else "error"))
    by_kind: dict[str, int] = {}
    for i in items:
        by_kind[i["kind"]] = by_kind.get(i["kind"], 0) + 1
    return {"status": status, "refreshing": bool(snap["computing"]), "generated_at": snap["generated_at"], "data_as_of": snap.get("data_as_of"), "duration_s": snap["duration_s"],
            "items": items, "count_by_kind": by_kind, "producers": snap["producers"], "error": snap["error"],
            "disclaimer": "Forecast / AI-inferred items are model outputs on simulator-generated data, not validated predictions."}
