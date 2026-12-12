"""Executive-dashboard aggregation (M1). EVERY figure is computed from the database; nothing is hard-coded.

Methods (also returned in the payload under `definitions`):

* **Live** values come from `telemetry_latest` (assets whose last message is older than `telemetry.stale_after_s` are
  excluded; if *no* asset is fresh the last-known values are shown and flagged `stale`).
* **Active power / reactive power / demand** = Σ of the substation (11 kV network entry) readings — net import from the grid.
  **Generation** = Σ solar/wind/other DER output (+ BESS while discharging). Gross consumption = demand + generation.
* **Energy (MWh) in a range** is the increase of the cumulative energy *registers* (`energy_kwh`) between the range start
  (value at-or-before the start, else the first value inside the range) and the range end — summed over the assets of a class.
* **Network losses (calculated)** = (grid import + DER generation + BESS discharge) − (smart-meter delivered energy + BESS charging),
  using the register deltas above; reported only when ≥ 90 % of the meters have a delta in the range.
* **Peak demand** = maximum over the chart buckets of Σ(per-substation bucket average kW); incomplete buckets are ignored.
* **Available transformer capacity** = Σ over in-service power transformers of max(rated kVA − live kVA, 0).
* **Overloaded** = live loading % above `threshold.loading.high_max`; **high loaded** = between `warning_max` and `high_max`.
* **Low/High-voltage locations** = live `v_pu` of substation, feeder, DT-secondary and meter buses outside the normal band
  (buses below 0.2 pu are treated as de-energised → outages, not low voltage).
* **Communication failures** = assets whose last message is older than `telemetry.stale_after_s` or that report `comm_ok=false`
  (plus assets that never reported).
* **Outages (derived)** = feeders / DTs that are energised-lost (`supply_ok=false` or `v_pu<0.2`) in the live telemetry.
"""
from __future__ import annotations

from collections import Counter

import math
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.principal import Principal
from app.modules.dashboard.common import (
    DE_ENERGISED_PU, DER_TYPES, GENERATION_TYPES, REPORTING_TYPES, TRANSFORMER_TYPES, VOLTAGE_LOCATION_TYPES, Window, cache, cache_ttl,
    default_view_for, drill, has_table, kpi, now_utc, scope_key, scope_params, scope_sql, table_columns,
)

TOP_N = 10


VOLTAGE_LOCATION_METHOD = ("A 'location' is one reporting point with a fresh voltage reading: substation 11 kV bus, feeder head, distribution-transformer secondary or "
                           "customer smart meter. Each point is counted once; the breakdown by asset type is in the detail. Bands come from the configurable voltage thresholds "
                           "(Admin → Configuration); de-energised and stale points are excluded.")


def _f(v: Any) -> float | None:
    return None if v is None else float(v)


def _r(v: Any, nd: int = 3) -> float | None:
    return None if v is None else round(float(v), nd)


def _rows(db: Session, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return [dict(r) for r in db.execute(text(sql), params or {}).mappings().all()]


def _stale_after() -> float:
    return float(ss.get_setting("telemetry.stale_after_s", 120) or 120)


# =====================================================================================================  infrastructure
def infrastructure(db: Session, sp: dict | None) -> dict[str, Any]:
    p = dict(sp or {})
    rows = _rows(db, f"""
        SELECT a.asset_type, count(*) AS n, count(*) FILTER (WHERE a.status = 'in_service') AS in_service,
               coalesce(sum(a.rated_kva), 0) AS kva,
               coalesce(sum(coalesce(a.rated_kw, CASE WHEN a.attrs->>'rated_kw' ~ '^[0-9]+(\\.[0-9]+)?$' THEN (a.attrs->>'rated_kw')::float END, a.rated_kva)), 0) AS kw
        FROM assets a WHERE a.deleted_at IS NULL {scope_sql(sp)} GROUP BY a.asset_type""", p)
    by = {r["asset_type"]: r for r in rows}
    status_rows = _rows(db, f"SELECT a.status, count(*) AS n FROM assets a WHERE a.deleted_at IS NULL {scope_sql(sp)} GROUP BY a.status", p)
    csql = "SELECT count(*) FROM consumers c WHERE c.status = 'active'"
    if sp is not None:
        csql += (" AND c.substation_id IN (SELECT a.asset_id FROM assets a WHERE a.asset_type = 'substation' AND a.deleted_at IS NULL"
                 + scope_sql(sp) + ")")
    consumers = db.execute(text(csql), p).scalar() or 0
    n = lambda t: int((by.get(t) or {}).get("n", 0))  # noqa: E731
    der_n = sum(n(t) for t in DER_TYPES)
    der_kw = sum(float((by.get(t) or {}).get("kw", 0)) for t in DER_TYPES)
    ptr = by.get("power_transformer") or {}
    return {
        "substations": n("substation"), "feeders": n("feeder"), "distribution_transformers": n("distribution_transformer"),
        "power_transformers": n("power_transformer"), "smart_meters": n("smart_meter"), "consumers": int(consumers),
        "der_installations": der_n, "der_installed_mw": der_kw / 1000.0,
        "der_breakdown": {t: n(t) for t in DER_TYPES if n(t)},
        "network_capacity_mva": float(ptr.get("kva", 0)) / 1000.0,
        "dt_capacity_mva": float((by.get("distribution_transformer") or {}).get("kva", 0)) / 1000.0,
        "assets_total": sum(int(r["n"]) for r in rows), "assets_by_status": {r["status"]: int(r["n"]) for r in status_rows},
        "by_type": {t: int(r["n"]) for t, r in by.items()},
    }


# =====================================================================================================  live electrical
def live_electrical(db: Session, sp: dict | None, th: dict) -> dict[str, Any]:
    cut = now_utc() - timedelta(seconds=_stale_after())
    p = {"cut": cut, "types": ["substation", *DER_TYPES], **(sp or {})}
    rows = _rows(db, f"""
        SELECT t.asset_type, count(*) AS n, count(*) FILTER (WHERE t.last_seen_at >= :cut) AS fresh,
               sum(t.p_kw) FILTER (WHERE t.last_seen_at >= :cut) AS p_f, sum(t.q_kvar) FILTER (WHERE t.last_seen_at >= :cut) AS q_f,
               avg(t.v_pu) FILTER (WHERE t.last_seen_at >= :cut) AS v_f, avg(t.v_ll_kv) FILTER (WHERE t.last_seen_at >= :cut) AS vkv_f,
               avg(t.freq_hz) FILTER (WHERE t.last_seen_at >= :cut) AS fr_f,
               sum(t.p_kw) AS p_a, sum(t.q_kvar) AS q_a, avg(t.v_pu) AS v_a, avg(t.v_ll_kv) AS vkv_a, avg(t.freq_hz) AS fr_a, max(t.ts) AS ts
        FROM telemetry_latest t JOIN assets a ON a.asset_id = t.asset_id AND a.deleted_at IS NULL {scope_sql(sp)}
        WHERE t.asset_type = ANY(:types) GROUP BY t.asset_type""", p)
    by = {r["asset_type"]: r for r in rows}
    sub = by.get("substation")
    out: dict[str, Any] = {"as_of": None, "stale": False, "substations_reporting": 0, "substations_fresh": 0}
    if sub:
        fresh = int(sub["fresh"] or 0)
        use_f = fresh > 0
        sfx = "_f" if use_f else "_a"
        P, Q = _f(sub["p" + sfx]), _f(sub["q" + sfx])
        out.update(
            p_kw=P, q_kvar=Q, v_pu=_f(sub["v" + sfx]), v_kv=_f(sub["vkv" + sfx]), freq_hz=_f(sub["fr" + sfx]),
            pf=(abs(P) / math.hypot(P, Q) if P is not None and Q is not None and math.hypot(P, Q) > 0 else None),
            as_of=sub["ts"], stale=not use_f, substations_reporting=int(sub["n"]), substations_fresh=fresh,
        )
    gen = {"solar_pv": 0.0, "wind": 0.0, "other_der": 0.0}
    bess_kw = 0.0
    der_n = der_fresh = 0
    for t in DER_TYPES:
        r = by.get(t)
        if not r:
            continue
        der_n += int(r["n"])
        der_fresh += int(r["fresh"] or 0)
        v = _f(r["p_f"]) or 0.0
        if t == "bess":
            bess_kw = v
        else:
            gen[t] = v
    out["generation_kw"] = sum(gen.values()) + max(bess_kw, 0.0)
    out["generation_breakdown_kw"] = {**{k: v for k, v in gen.items()}, "bess": bess_kw}
    out["der_reporting"], out["der_fresh"] = der_n, der_fresh
    if out.get("p_kw") is not None:
        out["gross_consumption_kw"] = out["p_kw"] + out["generation_kw"]
    # transformer headroom
    cap = _rows(db, f"""
        SELECT coalesce(sum(a.rated_kva), 0) AS rated, coalesce(sum(greatest(a.rated_kva - coalesce(CASE WHEN t.last_seen_at >= :cut THEN t.s_kva END, 0), 0)), 0) AS headroom,
               coalesce(sum(CASE WHEN t.last_seen_at >= :cut THEN t.s_kva END), 0) AS load, count(*) AS n
        FROM assets a LEFT JOIN telemetry_latest t ON t.asset_id = a.asset_id
        WHERE a.asset_type = 'power_transformer' AND a.status = 'in_service' AND a.deleted_at IS NULL {scope_sql(sp)}""", {"cut": cut, **(sp or {})})[0]
    out["ptr_rated_kva"], out["ptr_load_kva"], out["ptr_headroom_kva"] = float(cap["rated"]), float(cap["load"]), float(cap["headroom"])
    out["ptr_in_service"] = int(cap["n"])
    return out


# =====================================================================================================  range electrical
def energy_deltas_by_asset(db: Session, sp: dict | None, types: list[str], win: Window) -> dict[str, dict[str, Any]]:
    """Per ASSET: energy inside the window (kWh) {asset_id: {type, kwh, charged_kwh, time_coverage, estimated_pct, intervals, reset}}.

    Computed interval by interval between consecutive samples (VEE-style *validate / estimate*):
      * the cumulative-register increment is used when it is plausible, i.e. 0 <= increment and within 0.6x..1.6x of the energy obtained by
        integrating the sampled power over that interval (trapezoid) — or the interval carries < 1 kWh;
      * otherwise (register reset, rollover, jump, stuck register, missing register) the integrated power is used and the interval is
        counted as *estimated*;
      * the interval that straddles the window start is pro-rated; `time_coverage` = Σ covered seconds / window length.
    BESS: `kwh` = discharged (positive power), `charged_kwh` = charged (negative power / charged register)."""
    lookback = win.start - max(timedelta(hours=6), (win.end - win.start) * 0.25)
    scope = "AND t.asset_id IN (SELECT a.asset_id FROM assets a WHERE a.deleted_at IS NULL" + scope_sql(sp) + ")" if sp is not None else ""
    rows = _rows(db, f"""
        WITH s AS (
          SELECT t.asset_id, t.asset_type, t.ts, t.energy_kwh AS e, t.energy_charged_kwh AS c, t.p_kw AS p,
                 lag(t.ts) OVER w AS pts, lag(t.energy_kwh) OVER w AS pe, lag(t.energy_charged_kwh) OVER w AS pc, lag(t.p_kw) OVER w AS pp
          FROM telemetry t WHERE t.asset_type = ANY(:types) AND t.ts >= :lb AND t.ts <= :to {scope}
          WINDOW w AS (PARTITION BY t.asset_id ORDER BY t.ts)
        ), i AS (
          SELECT asset_id, asset_type, ts, extract(epoch FROM (ts - pts)) AS dt_s, extract(epoch FROM (ts - greatest(pts, :frm))) AS ov_s,
                 e - pe AS de, c - pc AS dc,
                 CASE WHEN asset_type = 'bess' THEN (greatest(coalesce(p, 0), 0) + greatest(coalesce(pp, 0), 0)) / 2
                      ELSE (coalesce(p, 0) + coalesce(pp, 0)) / 2 END * extract(epoch FROM (ts - pts)) / 3600.0 AS dp,
                 (greatest(-coalesce(p, 0), 0) + greatest(-coalesce(pp, 0), 0)) / 2 * extract(epoch FROM (ts - pts)) / 3600.0 AS dpc
          FROM s WHERE pts IS NOT NULL AND ts > :frm AND ts > pts
        ), j AS (
          SELECT *, (de IS NOT NULL AND de >= 0 AND (abs(dp) < 1 OR de BETWEEN 0.6 * abs(dp) AND 1.6 * abs(dp))) AS reg_ok FROM i
        )
        SELECT asset_id, asset_type, sum(CASE WHEN reg_ok THEN de ELSE dp END * ov_s / dt_s) AS kwh,
               sum(CASE WHEN dc IS NOT NULL AND dc >= 0 AND (abs(dpc) < 1 OR dc BETWEEN 0.6 * abs(dpc) AND 1.6 * abs(dpc)) THEN dc ELSE dpc END * ov_s / dt_s) AS charged_kwh,
               sum(ov_s) AS covered_s, count(*) AS n, count(*) FILTER (WHERE NOT reg_ok) AS n_est, max(ts) AS last_ts
        FROM j GROUP BY asset_id, asset_type""", {"types": types, "to": win.end, "frm": win.start, "lb": lookback, **(sp or {})})
    span = (win.end - win.start).total_seconds()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        n = int(r["n"] or 0)
        if n < 1 or span <= 0:
            continue
        out[r["asset_id"]] = {"type": r["asset_type"], "kwh": max(_f(r["kwh"]) or 0.0, 0.0), "charged_kwh": max(_f(r["charged_kwh"]) or 0.0, 0.0),
                              "time_coverage": min(1.0, float(r["covered_s"] or 0) / span), "estimated_pct": 100.0 * int(r["n_est"] or 0) / n, "intervals": n, "last_ts": r["last_ts"], "reset": False}
    return out


def _energy_deltas(db: Session, sp: dict | None, types: list[str], win: Window) -> dict[str, dict[str, Any]]:
    """Per asset class: Σ over assets of the window energy (kWh) + coverage / estimation statistics."""
    out: dict[str, dict[str, Any]] = {t: {"kwh": 0.0, "charged_kwh": 0.0, "assets": 0, "resets": 0, "cov_sum": 0.0, "est_sum": 0.0, "last": []} for t in types}
    for d in energy_deltas_by_asset(db, sp, types, win).values():
        o = out[d["type"]]
        o["kwh"] += d["kwh"]
        o["charged_kwh"] += d["charged_kwh"]
        o["assets"] += 1
        o["cov_sum"] += d["time_coverage"]
        o["est_sum"] += d["estimated_pct"]
        o["last"].append(d["last_ts"])
    for o in out.values():
        o["last_ts_median"] = sorted(o["last"])[len(o["last"]) // 2] if o["last"] else None
        n = o["assets"]
        o["time_coverage"] = o["cov_sum"] / n if n else 0.0   # mean fraction of the window spanned by samples
        o["estimated_pct"] = o["est_sum"] / n if n else 0.0   # mean % of intervals estimated from power (register implausible)
    return out


def bucket_sums(db: Session, sp: dict | None, types: list[str], win: Window) -> dict[str, list[dict[str, Any]]]:
    """Per asset type: [{ts, kw (Σ of per-asset bucket averages), n}] — buckets where fewer than 80 % of the usual assets reported are dropped."""
    scope = "AND t.asset_id IN (SELECT a.asset_id FROM assets a WHERE a.deleted_at IS NULL" + scope_sql(sp) + ")" if sp is not None else ""
    rows = _rows(db, f"""
        SELECT asset_type, bucket, sum(avg_p) AS kw, count(*) AS n FROM (
          SELECT t.asset_type, t.asset_id, to_timestamp(floor(extract(epoch FROM t.ts) / :bs) * :bs) AS bucket, avg(t.p_kw) AS avg_p
          FROM telemetry t WHERE t.asset_type = ANY(:types) AND t.ts >= :frm AND t.ts <= :to {scope}
          GROUP BY t.asset_type, t.asset_id, 3) x
        GROUP BY asset_type, bucket ORDER BY asset_type, bucket""", {"types": types, "bs": win.bucket_s, "frm": win.start, "to": win.end, **(sp or {})})
    out: dict[str, list] = defaultdict(list)
    for r in rows:
        out[r["asset_type"]].append({"ts": r["bucket"], "kw": float(r["kw"] or 0), "n": int(r["n"])})
    for t, pts in out.items():
        mx = max((p["n"] for p in pts), default=0)
        out[t] = [p for p in pts if p["n"] >= 0.8 * mx]
    return out


_range_cache: dict[Any, tuple[float, dict[str, Any]]] = {}
_range_inflight: set[Any] = set()
_range_lock = threading.Lock()


def _range_key(sp: dict | None, win: Window) -> Any:
    return ("range", scope_key(sp), win.key, win.bucket)


def refresh_range(sp: dict | None, key_name: str) -> None:
    """Recompute a (relative) range with its own DB session and store it (background refresh / warm-up)."""
    from app.core.db import SessionLocal
    from app.modules.dashboard.common import resolve_window

    db = SessionLocal()
    try:
        win = resolve_window(db, key_name, None, None)
        val = _range_electrical(db, sp, win)
        with _range_lock:
            _range_cache[_range_key(sp, win)] = (time.monotonic(), val)
    finally:
        db.close()


def range_electrical(db: Session, sp: dict | None, win: Window) -> dict[str, Any]:
    """Range figures (energy, peak, losses, coverage), shared by /summary and /timeseries.

    Relative ranges use stale-while-revalidate: a value younger than `dashboard.range_cache_s` (15 s) is returned as is; an older one (up to
    8x) is returned immediately while a background thread recomputes it — so the polling UI never waits for the heavy register queries
    except on the very first call (`hooks` warms the common ranges at start-up). Custom ranges are cached for the TTL only."""
    ttl = float(ss.get_setting("dashboard.range_cache_s", 15) or 0)
    if win.key == "custom":
        key = ("range", scope_key(sp), "custom", win.start.isoformat(), win.end.isoformat())
        return cache.get_or_compute(key, ttl, lambda: _range_electrical(db, sp, win))
    key = _range_key(sp, win)
    now = time.monotonic()
    with _range_lock:
        hit = _range_cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    if hit and now - hit[0] < ttl * 8:
        with _range_lock:
            start_refresh = key not in _range_inflight
            if start_refresh:
                _range_inflight.add(key)
        if start_refresh:
            def _bg():
                try:
                    refresh_range(sp, win.key)
                except Exception:  # noqa: BLE001 — a failed refresh keeps serving the previous value
                    pass
                finally:
                    with _range_lock:
                        _range_inflight.discard(key)
            threading.Thread(target=_bg, name="dashboard-range-refresh", daemon=True).start()
        return hit[1]
    val = _range_electrical(db, sp, win)
    with _range_lock:
        _range_cache[key] = (time.monotonic(), val)
    return val


def clear_range_cache() -> None:
    with _range_lock:
        _range_cache.clear()


def _range_electrical(db: Session, sp: dict | None, win: Window) -> dict[str, Any]:
    out: dict[str, Any] = {}
    # ------- coverage of the requested range by substation telemetry
    cov = _rows(db, f"""
        SELECT min(t.ts) AS first_ts, max(t.ts) AS last_ts, count(*) AS n FROM telemetry t
        WHERE t.asset_type = 'substation' AND t.ts >= :frm AND t.ts <= :to
          {("AND t.asset_id IN (SELECT a.asset_id FROM assets a WHERE a.deleted_at IS NULL" + scope_sql(sp) + ")") if sp is not None else ""}""",
                {"frm": win.start, "to": win.end, **(sp or {})})[0]
    span_s = (win.end - win.start).total_seconds()
    have_s = ((cov["last_ts"] - cov["first_ts"]).total_seconds() if cov["first_ts"] and cov["last_ts"] else 0)
    out["coverage"] = {"first_ts": cov["first_ts"], "last_ts": cov["last_ts"], "rows": int(cov["n"] or 0),
                       "covered_pct": _r(min(100.0, 100.0 * have_s / span_s), 1) if span_s else None,
                       "partial": bool(span_s and have_s < 0.9 * span_s)}
    # ------- demand series / peak
    series = bucket_sums(db, sp, ["substation", *DER_TYPES], win)
    sub = series.get("substation", [])
    out["demand_series"] = sub
    # peak / average / load factor use demand intervals of at most 15 min regardless of the chart bucket (a wide chart bucket would smooth the peak)
    stat = sub if win.bucket_s <= 900 else bucket_sums(db, sp, ["substation"], Window(win.key, win.start, win.end, "15m")).get("substation", [])
    if stat:
        peak = max(stat, key=lambda p: p["kw"])
        kws = [p["kw"] for p in stat]
        out["peak_kw"], out["peak_ts"] = peak["kw"], peak["ts"]
        out["avg_kw"], out["min_kw"] = sum(kws) / len(kws), min(kws)
        out["load_factor"] = (sum(kws) / len(kws)) / peak["kw"] if peak["kw"] > 0 else None
    else:
        out.update(peak_kw=None, peak_ts=None, avg_kw=None, min_kw=None, load_factor=None)
    gen_series: dict[Any, float] = defaultdict(float)
    for t in GENERATION_TYPES:
        for p in series.get(t, []):
            gen_series[p["ts"]] += p["kw"]
    bess = {p["ts"]: p["kw"] for p in series.get("bess", [])}
    for ts, kw in bess.items():
        gen_series[ts] += max(kw, 0.0)
    out["generation_series"] = [{"ts": ts, "kw": kw} for ts, kw in sorted(gen_series.items())]
    out["bess_series"] = [{"ts": ts, "kw": kw} for ts, kw in sorted(bess.items())]
    out["solar_series"] = [{"ts": p["ts"], "kw": p["kw"]} for p in series.get("solar_pv", [])]
    out["peak_generation_kw"] = max((g["kw"] for g in out["generation_series"]), default=None)
    # ------- averages over the range (substation level)
    av = _rows(db, f"""
        SELECT avg(t.v_pu) AS v_pu, avg(t.v_ll_kv) AS v_kv, avg(t.freq_hz) AS f, sum(t.p_kw) AS p, sum(t.q_kvar) AS q,
               min(t.v_pu) AS v_min, max(t.v_pu) AS v_max
        FROM telemetry t WHERE t.asset_type = 'substation' AND t.ts >= :frm AND t.ts <= :to
          {("AND t.asset_id IN (SELECT a.asset_id FROM assets a WHERE a.deleted_at IS NULL" + scope_sql(sp) + ")") if sp is not None else ""}""",
               {"frm": win.start, "to": win.end, **(sp or {})})[0]
    P, Q = _f(av["p"]), _f(av["q"])
    out["avg"] = {"v_pu": _f(av["v_pu"]), "v_kv": _f(av["v_kv"]), "freq_hz": _f(av["f"]), "v_min_pu": _f(av["v_min"]), "v_max_pu": _f(av["v_max"]),
                  "pf": (abs(P) / math.hypot(P, Q) if P is not None and Q is not None and math.hypot(P, Q) > 0 else None)}
    # ------- energy registers + losses
    e_sys = _energy_deltas(db, sp, ["substation", *DER_TYPES], win)
    e_met = _energy_deltas(db, sp, ["smart_meter"], win)["smart_meter"]
    imp = e_sys["substation"]["kwh"]
    solar = e_sys["solar_pv"]["kwh"] + e_sys["wind"]["kwh"] + e_sys["other_der"]["kwh"]
    bess_dis, bess_chg = e_sys["bess"]["kwh"], e_sys["bess"]["charged_kwh"]
    energy = {"grid_import_mwh": imp / 1000, "solar_mwh": e_sys["solar_pv"]["kwh"] / 1000, "wind_mwh": e_sys["wind"]["kwh"] / 1000,
              "other_der_mwh": e_sys["other_der"]["kwh"] / 1000, "bess_discharged_mwh": bess_dis / 1000, "bess_charged_mwh": bess_chg / 1000,
              "gross_consumption_mwh": (imp + solar + bess_dis - bess_chg) / 1000, "meters_mwh": e_met["kwh"] / 1000,
              "substations_with_energy": e_sys["substation"]["assets"], "substation_estimated_pct": e_sys["substation"]["estimated_pct"],
              "meters_estimated_pct": e_met["estimated_pct"]}
    out["energy"] = energy
    n_meters = db.execute(text("SELECT count(*) FROM assets a WHERE a.asset_type = 'smart_meter' AND a.deleted_at IS NULL" + scope_sql(sp)), sp or {}).scalar() or 0
    # --- loss balance: input and output must span the SAME period -> truncate both at the meters' latest reading when it is earlier than the range end
    win_b, e_sys_b, e_met_b = win, e_sys, e_met
    t_end = e_met.get("last_ts_median")
    if t_end is not None and win.start < t_end and (win.end - t_end).total_seconds() > 120:
        win_b = Window(win.key, win.start, t_end, win.bucket)
        e_sys_b = _energy_deltas(db, sp, ["substation", *DER_TYPES], win_b)
        e_met_b = _energy_deltas(db, sp, ["smart_meter"], win_b)["smart_meter"]
    imp_b = e_sys_b["substation"]["kwh"]
    inp = imp_b + e_sys_b["solar_pv"]["kwh"] + e_sys_b["wind"]["kwh"] + e_sys_b["other_der"]["kwh"] + e_sys_b["bess"]["kwh"]
    chg_b = e_sys_b["bess"]["charged_kwh"]
    meters_cov = (e_met_b["assets"] / n_meters) if n_meters else 0.0
    sub_tcov = e_sys_b["substation"]["time_coverage"]
    losses: dict[str, Any] = {"value_mwh": None, "pct": None, "input_mwh": inp / 1000, "output_mwh": (e_met_b["kwh"] + chg_b) / 1000, "balance_to": win_b.end,
                              "meters_covered_pct": _r(100 * meters_cov, 1), "meter_time_coverage_pct": _r(100 * e_met_b["time_coverage"], 1),
                              "meters_estimated_pct": _r(e_met_b["estimated_pct"], 1), "reason": None}
    if not n_meters:
        losses["reason"] = "no smart meters registered"
    elif meters_cov < 0.9:
        losses["reason"] = f"smart-meter energy available for only {meters_cov * 100:.0f}% of meters in this range"
    elif e_met_b["time_coverage"] < 0.9 * max(sub_tcov, 1e-9):
        # input (substation registers) and output (meters) must span the same period, otherwise the balance is meaningless
        losses["reason"] = (f"meter readings span only {e_met_b['time_coverage'] * 100:.0f}% of the range "
                            f"(substations {sub_tcov * 100:.0f}%) — pick a range covered by meter data")
    elif inp <= 0:
        losses["reason"] = "no input energy in range"
    else:
        loss = inp - (e_met_b["kwh"] + chg_b)
        losses["value_mwh"], losses["pct"] = loss / 1000, 100.0 * loss / inp
        if loss < 0:
            losses["reason"] = "negative balance (metering/timing mismatch) — treat as unreliable"
    out["losses"] = losses
    return out


# =====================================================================================================  operational status
def _live_rows(db: Session, sp: dict | None) -> list[dict[str, Any]]:
    """Registered reporting assets LEFT JOIN their latest telemetry (one row per asset)."""
    return _rows(db, f"""
        SELECT a.asset_id, a.asset_type, a.name, a.feeder_id, a.substation_id, a.rated_kva, a.status, a.org_unit_id,
               t.ts, t.last_seen_at, t.loading_pct, t.v_pu, t.supply_ok, t.comm_ok, t.temp_c, t.p_kw, t.s_kva, t.i_avg_a, t.quality
        FROM assets a LEFT JOIN telemetry_latest t ON t.asset_id = a.asset_id
        WHERE a.deleted_at IS NULL AND a.asset_type = ANY(:types) {scope_sql(sp)}""", {"types": list(REPORTING_TYPES), **(sp or {})})


def _asset_ref(r: dict[str, Any]) -> dict[str, Any]:
    return {"asset_id": r["asset_id"], "asset_type": r["asset_type"], "name": r["name"]}


def operational(db: Session, sp: dict | None, th: dict) -> dict[str, Any]:
    rows = _live_rows(db, sp)
    now = now_utc()
    stale_after = _stale_after()
    lo = th["loading"]
    vt = th["voltage"]
    consumers_by_feeder = {r["feeder_id"]: int(r["n"]) for r in _rows(db, "SELECT feeder_id, count(*) AS n FROM consumers WHERE status='active' GROUP BY feeder_id")}
    consumers_by_dt = {r["dt_id"]: int(r["n"]) for r in _rows(db, "SELECT dt_id, count(*) AS n FROM consumers WHERE status='active' GROUP BY dt_id")}

    def age(r) -> float | None:
        return (now - r["last_seen_at"]).total_seconds() if r["last_seen_at"] is not None else None

    over: list[dict] = []
    high: list[dict] = []
    low_v: list[dict] = []
    high_v: list[dict] = []
    comm: list[dict] = []
    never: list[dict] = []
    de_energised: list[dict] = []
    vcounts = {"low_warning": 0, "low_critical": 0, "high_warning": 0, "high_critical": 0}
    ncomm_by_type: dict[str, int] = defaultdict(int)
    for r in rows:
        a = age(r)
        if r["ts"] is None:
            never.append({**_asset_ref(r), "feeder_id": r["feeder_id"], "substation_id": r["substation_id"]})
            continue
        stale = a is not None and a > stale_after
        if stale or r["comm_ok"] is False:
            comm.append({**_asset_ref(r), "feeder_id": r["feeder_id"], "substation_id": r["substation_id"], "last_seen_at": r["last_seen_at"],
                         "age_s": _r(a, 0), "reason": "no data" if stale else "comm_ok=false"})
            ncomm_by_type[r["asset_type"]] += 1
            if stale:
                continue  # stale values must not feed loading/voltage counts
        v = _f(r["v_pu"])
        dead = (r["supply_ok"] is False) or (v is not None and v < DE_ENERGISED_PU)
        if dead:
            de_energised.append({**_asset_ref(r), "feeder_id": r["feeder_id"], "substation_id": r["substation_id"], "ts": r["ts"]})
            continue
        if r["asset_type"] in TRANSFORMER_TYPES and r["loading_pct"] is not None:
            ld = float(r["loading_pct"])
            item = {**_asset_ref(r), "feeder_id": r["feeder_id"], "substation_id": r["substation_id"], "loading_pct": _r(ld, 1),
                    "rated_kva": _f(r["rated_kva"]), "s_kva": _r(r["s_kva"], 1), "temp_c": _r(r["temp_c"], 1), "ts": r["ts"]}
            if ld > lo["high_max"]:
                over.append(item)
            elif ld > lo["warning_max"]:
                high.append(item)
        if v is not None and (r["asset_type"] in VOLTAGE_LOCATION_TYPES or r["asset_type"] == "smart_meter"):
            cls = None
            if v < vt["warning_low"]:
                cls = "low_critical"
            elif v < vt["normal_low"]:
                cls = "low_warning"
            elif v > vt["warning_high"]:
                cls = "high_critical"
            elif v > vt["normal_high"]:
                cls = "high_warning"
            if cls:
                vcounts[cls] += 1
                item = {**_asset_ref(r), "feeder_id": r["feeder_id"], "substation_id": r["substation_id"], "v_pu": _r(v, 4), "class": cls, "ts": r["ts"]}
                (low_v if cls.startswith("low") else high_v).append(item)
    over.sort(key=lambda x: -x["loading_pct"])
    high.sort(key=lambda x: -x["loading_pct"])
    low_v.sort(key=lambda x: x["v_pu"])
    high_v.sort(key=lambda x: -x["v_pu"])
    comm.sort(key=lambda x: -(x["age_s"] or 0))
    # derived outages: de-energised feeders and DTs not already covered by a de-energised feeder
    dead_feeders = [d for d in de_energised if d["asset_type"] == "feeder"]
    dead_fids = {d["asset_id"] for d in dead_feeders}
    dead_dts = [d for d in de_energised if d["asset_type"] == "distribution_transformer"]
    isolated_dts = [d for d in dead_dts if d["feeder_id"] not in dead_fids]
    affected_consumers = sum(consumers_by_feeder.get(f, 0) for f in dead_fids) + sum(consumers_by_dt.get(d["asset_id"], 0) for d in isolated_dts)
    for d in dead_feeders:
        d["consumers"] = consumers_by_feeder.get(d["asset_id"], 0)
    for d in isolated_dts:
        d["consumers"] = consumers_by_dt.get(d["asset_id"], 0)
    out = {
        "overloaded_transformers": {"count": len(over), "items": over[:TOP_N]},
        "high_loaded_transformers": {"count": len(high), "items": high[:TOP_N]},
        "low_voltage": {"count": vcounts["low_warning"] + vcounts["low_critical"], "warning": vcounts["low_warning"], "critical": vcounts["low_critical"],
                        "by_type": dict(Counter(i["asset_type"] for i in low_v)), "items": low_v[:TOP_N]},
        "high_voltage": {"count": vcounts["high_warning"] + vcounts["high_critical"], "warning": vcounts["high_warning"], "critical": vcounts["high_critical"],
                         "by_type": dict(Counter(i["asset_type"] for i in high_v)), "items": high_v[:TOP_N]},
        "comm_failures": {"count": len(comm), "never_reported": len(never), "by_type": dict(ncomm_by_type), "items": comm[:TOP_N], "never_items": never[:TOP_N]},
        "faulty_feeders": {"count": len(dead_feeders), "items": dead_feeders[:TOP_N]},
        "outages": {"count": len(dead_feeders) + len(isolated_dts), "feeders": len(dead_feeders), "isolated_dts": len(isolated_dts),
                    "affected_consumers": affected_consumers, "items": (dead_feeders + isolated_dts)[:TOP_N], "source": "derived from live telemetry (supply lost)"},
        "reporting": {"assets": len(rows), "never_reported": len(never)},
    }
    out["outages"] = _merge_outage_module(db, sp, out["outages"])
    return out


def _merge_outage_module(db: Session, sp: dict | None, derived: dict[str, Any]) -> dict[str, Any]:
    """If the ALERTS stream's `outages` table exists, combine its ACTIVE records (cause / duration / consumers) with the live-telemetry view:
    the reported count is max(records, telemetry) so a detection lag in either source never hides an outage."""
    try:
        if not has_table(db, "outages"):
            return derived
        cols = table_columns(db, "outages")
        if not {"root_asset_id", "state"} <= cols:
            return derived
        scope = " AND (o.org_unit_id = ANY(:scope) OR o.org_unit_id IS NULL)" if sp is not None and "org_unit_id" in cols else ""
        rows = _rows(db, f"""SELECT o.id, o.root_asset_id AS asset_id, o.root_asset_type AS asset_type, o.root_asset_name AS name, o.feeder_id, o.state, o.started_at,
                                    o.customers_affected AS consumers, o.fault_type, o.kind
                             FROM outages o WHERE o.state <> 'restored' {scope} ORDER BY o.started_at DESC LIMIT 500""", sp or {})
        feeders = sum(1 for r in rows if r["asset_type"] == "feeder")
        dts = sum(1 for r in rows if r["asset_type"] == "distribution_transformer")
        n = len(rows)
        cons = sum(int(r["consumers"] or 0) for r in rows)
        best = n >= derived["count"]
        return {**derived, "count": max(n, derived["count"]), "records": n, "derived_count": derived["count"],
                "feeders": feeders if best else derived["feeders"], "isolated_dts": dts if best else derived["isolated_dts"],
                "affected_consumers": max(cons, derived["affected_consumers"]),
                "items": [{**r, "ts": r["started_at"]} for r in rows[:TOP_N]] if best else derived["items"],
                "source": "outage records + live telemetry (max of both)"}
    except Exception:  # noqa: BLE001 — optional integration must never break the dashboard
        db.rollback()
        return derived


def alarms(db: Session, sp: dict | None) -> dict[str, Any]:
    """Active alarms by severity from the ALERTS tables (guarded: absent table ⇒ available=False)."""
    try:
        if has_table(db, "alerts"):
            cols = table_columns(db, "alerts")
            conds = ["a.state NOT IN ('resolved','closed')"] if "state" in cols else []
            if "condition_active" in cols:
                conds.append("a.condition_active")
            if sp is not None and "org_unit_id" in cols:
                conds.append("(a.org_unit_id = ANY(:scope) OR a.org_unit_id IS NULL)")
            where = ("WHERE " + " AND ".join(conds)) if conds else ""
            rows = _rows(db, f"SELECT a.severity, count(*) AS n FROM alerts a {where} GROUP BY a.severity", sp or {})
            by = {r["severity"]: int(r["n"]) for r in rows}
            cat = _rows(db, f"SELECT a.category, count(*) AS n FROM alerts a {where} GROUP BY a.category ORDER BY n DESC LIMIT 6", sp or {}) if "category" in cols else []
            return {"available": True, "total": sum(by.values()), "by_severity": by, "top_categories": [{"category": c["category"], "count": int(c["n"])} for c in cat],
                    "source": "alerts"}
    except Exception:  # noqa: BLE001
        db.rollback()
    return {"available": False, "total": 0, "by_severity": {}, "top_categories": [], "source": None}


def maintenance(db: Session, sp: dict | None) -> dict[str, Any]:
    p = dict(sp or {})
    scope = ("AND m.asset_id IN (SELECT a.asset_id FROM assets a WHERE a.deleted_at IS NULL" + scope_sql(sp) + ")") if sp is not None else ""
    r = _rows(db, f"""
        SELECT count(*) AS pending, count(*) FILTER (WHERE m.due_date IS NOT NULL AND m.due_date < current_date) AS overdue,
               count(*) FILTER (WHERE m.due_date IS NOT NULL AND m.due_date >= current_date AND m.due_date <= current_date + 7) AS due_7d
        FROM maintenance_records m WHERE m.status IN ('planned','in_progress') {scope}""", p)[0]
    items = _rows(db, f"""
        SELECT m.id, m.asset_id, a.name, a.asset_type, m.kind, m.status, m.due_date, m.description
        FROM maintenance_records m JOIN assets a ON a.asset_id = m.asset_id AND a.deleted_at IS NULL
        WHERE m.status IN ('planned','in_progress') {scope}
        ORDER BY m.due_date NULLS LAST, m.id LIMIT {TOP_N}""", p)
    return {"pending": int(r["pending"]), "overdue": int(r["overdue"]), "due_7d": int(r["due_7d"]), "items": items}


# =====================================================================================================  assembly
DEFINITIONS = {
    "active_power": "Σ substation active power (net import from the grid), latest fresh readings",
    "generation": "Σ solar/wind/other DER output + BESS while discharging, latest fresh readings",
    "energy": "energy over the range, interval by interval: cumulative-register increment when plausible vs integrated power, else estimated from power (reported as 'estimated %'); gross = import + DER + BESS discharge − BESS charge",
    "losses": "calculated energy balance: (import + DER + BESS discharge) − (smart-meter energy + BESS charge); needs ≥90 % meter coverage",
    "peak": "max over demand intervals (≤ 15 min) of Σ per-substation interval averages",
    "available_capacity": "Σ in-service power transformers max(rated kVA − live kVA, 0)",
    "overloaded": "transformer live loading above threshold.loading.high_max",
    "voltage_locations": "live v_pu outside the normal band (de-energised buses excluded)",
    "comm_failures": "no message for telemetry.stale_after_s, comm_ok=false, or never reported",
    "outages": "feeders/DTs with supply lost in live telemetry (or active records of the outage module when present)",
}


def _status(v: float | int | None, warn: float | None = None, crit: float | None = None) -> str | None:
    if v is None:
        return None
    if crit is not None and v >= crit:
        return "critical"
    if warn is not None and v >= warn:
        return "warning"
    return "normal"


def build_summary(db: Session, user: Principal, win: Window) -> dict[str, Any]:
    sp = scope_params(db, user)
    th = ss.thresholds()
    inf = infrastructure(db, sp)
    live = live_electrical(db, sp, th)
    rng = range_electrical(db, sp, win)
    ops = operational(db, sp, th)
    alm = alarms(db, sp)
    mnt = maintenance(db, sp)
    asof = live.get("as_of")
    stale = bool(live.get("stale"))
    lo, vt, fr = th["loading"], th["voltage"], th["frequency"]

    A = lambda **q: drill("/assets", q)  # noqa: E731
    k: dict[str, dict[str, Any]] = {}
    # ---------------- infrastructure
    k["substations"] = kpi("substations", "Substations", inf["substations"], drilldown=A(type="substation"))
    k["feeders"] = kpi("feeders", "Feeders", inf["feeders"], drilldown=A(type="feeder"))
    k["distribution_transformers"] = kpi("distribution_transformers", "Distribution transformers", inf["distribution_transformers"], drilldown=A(type="distribution_transformer"),
                                         detail={"capacity_mva": _r(inf["dt_capacity_mva"], 1)})
    k["consumers"] = kpi("consumers", "Connected consumers", inf["consumers"], drilldown=drill("/assets", {"tab": "consumers"}))
    k["smart_meters"] = kpi("smart_meters", "Smart meters", inf["smart_meters"], drilldown=A(type="smart_meter"))
    k["der_installations"] = kpi("der_installations", "DER installations", inf["der_installations"], drilldown=A(type=",".join(inf["der_breakdown"]) or "solar_pv"),
                                 detail={"installed_mw": _r(inf["der_installed_mw"], 2), "breakdown": inf["der_breakdown"]})
    k["network_capacity_mva"] = kpi("network_capacity_mva", "Network capacity", _r(inf["network_capacity_mva"], 1), "MVA", drilldown=A(type="power_transformer"),
                                    detail={"power_transformers": inf["power_transformers"]})
    # ---------------- live electrical
    P, Q = live.get("p_kw"), live.get("q_kvar")
    rms = lambda **q: drill("/rms", q, fallback=[{"route": "/assets", "query": {"type": "substation"}}])  # noqa: E731
    k["active_power_mw"] = kpi("active_power_mw", "Active power demand", _r(P / 1000, 2) if P is not None else None, "MW", as_of=asof, stale=stale,
                               drilldown=rms(asset_type="substation"), detail={"gross_consumption_mw": _r(live.get("gross_consumption_kw", 0) / 1000, 2) if live.get("gross_consumption_kw") is not None else None,
                                                                          "substations_reporting": live.get("substations_fresh")}, method=DEFINITIONS["active_power"])
    k["reactive_power_mvar"] = kpi("reactive_power_mvar", "Reactive power demand", _r(Q / 1000, 2) if Q is not None else None, "MVAr", as_of=asof, stale=stale, drilldown=rms(asset_type="substation"))
    k["generation_mw"] = kpi("generation_mw", "Generation (DER)", _r(live["generation_kw"] / 1000, 2), "MW", as_of=asof, stale=stale, drilldown=A(type="solar_pv,wind,bess,other_der"),
                             detail={k_: _r(v / 1000, 3) for k_, v in live["generation_breakdown_kw"].items()}, method=DEFINITIONS["generation"])
    en = rng["energy"]
    cov_pct = rng["coverage"]["covered_pct"]
    k["energy_mwh"] = kpi("energy_mwh", "Energy consumption", _r(en["gross_consumption_mwh"], 1), "MWh", drilldown=drill("/energy", {"range": win.key}, fallback=[{"route": "/rms", "query": {}}]),
                          detail={**{k_: _r(v, 2) for k_, v in en.items() if k_.endswith("_mwh")}, "coverage": rng["coverage"], "coverage_pct": cov_pct,
                                  "substation_estimated_pct": _r(en["substation_estimated_pct"], 1)}, method=DEFINITIONS["energy"], as_of=win.end)
    k["avg_voltage_pu"] = kpi("avg_voltage_pu", "Average voltage (11 kV bus)", _r(live.get("v_pu"), 4), "pu", as_of=asof, stale=stale, drilldown=rms(asset_type="substation", field="v_pu"),
                              status=("normal" if live.get("v_pu") is not None and vt["normal_low"] <= live["v_pu"] <= vt["normal_high"] else ("warning" if live.get("v_pu") is not None else None)),
                              detail={"kv": _r(live.get("v_kv"), 3), "range_avg_pu": _r(rng["avg"]["v_pu"], 4), "range_min_pu": _r(rng["avg"]["v_min_pu"], 4), "range_max_pu": _r(rng["avg"]["v_max_pu"], 4)})
    f_ = live.get("freq_hz")
    k["avg_frequency_hz"] = kpi("avg_frequency_hz", "Average frequency", _r(f_, 3), "Hz", as_of=asof, stale=stale, drilldown=rms(asset_type="substation", field="freq_hz"),
                                status=(None if f_ is None else ("normal" if fr["low"] <= f_ <= fr["high"] else ("warning" if fr["critical_low"] <= f_ <= fr["critical_high"] else "critical"))),
                                detail={"range_avg_hz": _r(rng["avg"]["freq_hz"], 3)})
    pf = live.get("pf")
    k["avg_power_factor"] = kpi("avg_power_factor", "Power factor", _r(pf, 3), None, as_of=asof, stale=stale, drilldown=rms(asset_type="substation", field="pf"),
                                status=(None if pf is None else ("normal" if pf >= th["power_factor"]["min"] else "warning")), detail={"range_avg": _r(rng["avg"]["pf"], 3), "min_threshold": th["power_factor"]["min"]})
    ls = rng["losses"]
    loss_st = None if ls["pct"] is None else ("critical" if ls["pct"] >= th["loss"]["feeder_critical_pct"] else ("warning" if ls["pct"] >= th["loss"]["feeder_warn_pct"] else "normal"))
    k["network_losses_pct"] = kpi("network_losses_pct", "Network losses", _r(ls["pct"], 2), "%", data_class="calculated", status=loss_st, as_of=win.end,
                                  drilldown=drill("/losses", {"range": win.key}, fallback=[{"route": "/reports", "query": {}}]),
                                  detail={"loss_mwh": _r(ls["value_mwh"], 2), "input_mwh": _r(ls["input_mwh"], 1), "output_mwh": _r(ls["output_mwh"], 1),
                                          "meters_covered_pct": ls["meters_covered_pct"], "meters_estimated_pct": ls["meters_estimated_pct"], "reason": ls["reason"], "coverage_pct": cov_pct,
                                          "balance_to": ls.get("balance_to")}, method=DEFINITIONS["losses"])
    k["peak_demand_mw"] = kpi("peak_demand_mw", "Peak demand", _r(rng["peak_kw"] / 1000, 2) if rng["peak_kw"] is not None else None, "MW", as_of=rng["peak_ts"],
                              drilldown=rms(asset_type="substation"), detail={"avg_mw": _r(rng["avg_kw"] / 1000, 2) if rng["avg_kw"] is not None else None,
                                                                              "load_factor": _r(rng["load_factor"], 3), "peak_ts": rng["peak_ts"], "coverage_pct": cov_pct}, method=DEFINITIONS["peak"])
    head = live["ptr_headroom_kva"]
    k["available_capacity_mva"] = kpi("available_capacity_mva", "Available transformer capacity", _r(head / 1000, 1), "MVA", as_of=asof, stale=stale, drilldown=A(type="power_transformer"),
                                      detail={"rated_mva": _r(live["ptr_rated_kva"] / 1000, 1), "load_mva": _r(live["ptr_load_kva"] / 1000, 1),
                                              "headroom_pct": _r(100 * head / live["ptr_rated_kva"], 1) if live["ptr_rated_kva"] else None}, method=DEFINITIONS["available_capacity"])
    # ---------------- operational
    o = ops
    k["active_outages"] = kpi("active_outages", "Active outages", o["outages"]["count"], status=("critical" if o["outages"]["count"] else "normal"),
                              drilldown=drill("/outages", {"state": "active"}, fallback=[{"route": "/gis", "query": {"layer": "outages"}}]),
                              detail={"feeders": o["outages"]["feeders"], "isolated_dts": o["outages"]["isolated_dts"], "affected_consumers": o["outages"]["affected_consumers"],
                                      "source": o["outages"]["source"]}, data_class="measured", method=DEFINITIONS["outages"])
    k["faulty_feeders"] = kpi("faulty_feeders", "Faulty feeders", o["faulty_feeders"]["count"], status=("critical" if o["faulty_feeders"]["count"] else "normal"),
                              drilldown=A(type="feeder", de_energised="true"))
    k["overloaded_transformers"] = kpi("overloaded_transformers", "Overloaded transformers", o["overloaded_transformers"]["count"], status=("critical" if o["overloaded_transformers"]["count"] else "normal"),
                                       drilldown=A(type="power_transformer,distribution_transformer", loading_gt=lo["high_max"]), detail={"limit_pct": lo["high_max"], "high_loaded": o["high_loaded_transformers"]["count"]})
    k["high_loaded_transformers"] = kpi("high_loaded_transformers", f"Transformers above {lo['warning_max']:g}%", o["high_loaded_transformers"]["count"] + o["overloaded_transformers"]["count"],
                                        status=("warning" if o["high_loaded_transformers"]["count"] else "normal"), drilldown=A(type="power_transformer,distribution_transformer", loading_gt=lo["warning_max"]),
                                        detail={"between": [lo["warning_max"], lo["high_max"]], "high": o["high_loaded_transformers"]["count"], "overloaded": o["overloaded_transformers"]["count"]})
    k["low_voltage_locations"] = kpi("low_voltage_locations", "Low-voltage locations", o["low_voltage"]["count"], status=("critical" if o["low_voltage"]["critical"] else ("warning" if o["low_voltage"]["count"] else "normal")),
                                     drilldown=A(voltage_lt=vt["normal_low"]), detail={"warning": o["low_voltage"]["warning"], "critical": o["low_voltage"]["critical"], "below_pu": vt["normal_low"],
                                                                       "by_type": o["low_voltage"]["by_type"]}, method=VOLTAGE_LOCATION_METHOD)
    k["high_voltage_locations"] = kpi("high_voltage_locations", "High-voltage locations", o["high_voltage"]["count"], status=("critical" if o["high_voltage"]["critical"] else ("warning" if o["high_voltage"]["count"] else "normal")),
                                      drilldown=A(voltage_gt=vt["normal_high"]), detail={"warning": o["high_voltage"]["warning"], "critical": o["high_voltage"]["critical"], "above_pu": vt["normal_high"],
                                                                        "by_type": o["high_voltage"]["by_type"]}, method=VOLTAGE_LOCATION_METHOD)
    k["communication_failures"] = kpi("communication_failures", "Communication failures", o["comm_failures"]["count"], status=("warning" if o["comm_failures"]["count"] else "normal"),
                                      drilldown=A(comm="stale"), detail={"never_reported": o["comm_failures"]["never_reported"], "by_type": o["comm_failures"]["by_type"], "stale_after_s": _stale_after()})
    k["active_alarms"] = kpi("active_alarms", "Active alarms", alm["total"] if alm["available"] else None,
                             status=("critical" if (alm["by_severity"].get("critical") or 0) else ("warning" if alm["total"] else "normal")) if alm["available"] else None,
                             drilldown=drill("/alerts", {"state": "active"}), detail={"by_severity": alm["by_severity"], "top_categories": alm["top_categories"], "available": alm["available"]},
                             hint=None if alm["available"] else "Alert module not available")
    k["pending_maintenance"] = kpi("pending_maintenance", "Pending maintenance", mnt["pending"], status=("warning" if mnt["overdue"] else "normal"),
                                   drilldown=drill("/assets", {"tab": "maintenance"}), detail={"overdue": mnt["overdue"], "due_7d": mnt["due_7d"]})
    groups = {
        "infrastructure": ["substations", "feeders", "distribution_transformers", "consumers", "smart_meters", "der_installations", "network_capacity_mva"],
        "electrical": ["active_power_mw", "reactive_power_mvar", "generation_mw", "energy_mwh", "avg_voltage_pu", "avg_frequency_hz", "avg_power_factor", "network_losses_pct", "peak_demand_mw", "available_capacity_mva"],
        "operational": ["active_outages", "faulty_feeders", "overloaded_transformers", "high_loaded_transformers", "low_voltage_locations", "high_voltage_locations", "communication_failures", "active_alarms", "pending_maintenance"],
    }
    return {
        "as_of": asof or now_utc(), "range": win.to_dict(), "default_view": default_view_for(user.roles), "views": ["executive", "operational", "engineering"],
        "stale": stale, "coverage": rng["coverage"], "kpis": k, "groups": groups,
        "lists": {"overloaded_transformers": o["overloaded_transformers"]["items"], "high_loaded_transformers": o["high_loaded_transformers"]["items"],
                  "low_voltage": o["low_voltage"]["items"], "high_voltage": o["high_voltage"]["items"], "comm_failures": o["comm_failures"]["items"],
                  "faulty_feeders": o["faulty_feeders"]["items"], "outages": o["outages"]["items"], "maintenance": mnt["items"]},
        "infrastructure": {k_: v for k_, v in inf.items() if k_ != "by_type"}, "assets_by_type": inf["by_type"],
        "thresholds": {"loading": lo, "voltage": vt, "frequency": fr}, "definitions": DEFINITIONS, "data_class": "measured",
        "source": "telemetry_latest / telemetry / assets / alerts (database)",
    }


def summary(db: Session, user: Principal, win: Window) -> dict[str, Any]:
    sp = scope_params(db, user)
    span = (win.start.isoformat(), win.end.isoformat()) if win.key == "custom" else ()
    key = ("summary", scope_key(sp), win.key, *span, tuple(sorted(user.roles)))
    return cache.get_or_compute(key, cache_ttl(), lambda: build_summary(db, user, win))


# =====================================================================================================  chart data
def histogram(values: list[float], edges: list[float]) -> list[int]:
    out = [0] * (len(edges) + 1)
    for v in values:
        i = 0
        while i < len(edges) and v >= edges[i]:
            i += 1
        out[i] += 1
    return out


def timeseries(db: Session, user: Principal, win: Window) -> dict[str, Any]:
    sp = scope_params(db, user)
    th = ss.thresholds()
    rng = range_electrical(db, sp, win)
    hours_per_bucket = win.bucket_s / 3600.0
    gen = {g["ts"]: g["kw"] for g in rng["generation_series"]}
    sol = {g["ts"]: g["kw"] for g in rng["solar_series"]}
    bes = {g["ts"]: g["kw"] for g in rng["bess_series"]}
    demand = [{"ts": p["ts"], "demand_mw": p["kw"] / 1000, "generation_mw": gen.get(p["ts"], 0.0) / 1000, "solar_mw": sol.get(p["ts"], 0.0) / 1000,
               "bess_mw": bes.get(p["ts"], 0.0) / 1000, "gross_mw": (p["kw"] + gen.get(p["ts"], 0.0)) / 1000} for p in rng["demand_series"]]
    energy_by_source = [{"ts": d["ts"], "grid_mwh": d["demand_mw"] * hours_per_bucket, "solar_mwh": d["solar_mw"] * hours_per_bucket,
                         "bess_mwh": max(d["bess_mw"], 0) * hours_per_bucket} for d in demand]
    # loading / voltage distributions from live telemetry
    live = _live_rows(db, sp)
    stale_after, now = _stale_after(), now_utc()
    fresh = [r for r in live if r["ts"] is not None and r["last_seen_at"] is not None and (now - r["last_seen_at"]).total_seconds() <= stale_after]
    lo, vt = th["loading"], th["voltage"]
    l_edges = [20, 40, 60, lo["normal_max"], lo["warning_max"], lo["high_max"]]
    l_labels = ["<20", "20–40", "40–60", f"60–{lo['normal_max']:g}", f"{lo['normal_max']:g}–{lo['warning_max']:g}", f"{lo['warning_max']:g}–{lo['high_max']:g}", f">{lo['high_max']:g}"]

    def l_class(i: int) -> str:
        return "normal" if i < 4 else ("warning" if i == 4 else ("high" if i == 5 else "critical"))

    loading = {}
    for label, types in (("transformers", TRANSFORMER_TYPES), ("feeders", ("feeder",))):
        vals = [float(r["loading_pct"]) for r in fresh if r["asset_type"] in types and r["loading_pct"] is not None and (r["v_pu"] is None or r["v_pu"] >= DE_ENERGISED_PU)]
        loading[label] = {"bins": [{"label": l_labels[i], "count": c, "class": l_class(i)} for i, c in enumerate(histogram(vals, l_edges))], "n": len(vals)}
    v_edges = [vt["warning_low"], vt["normal_low"], vt["normal_high"], vt["warning_high"]]
    v_labels = [f"<{vt['warning_low']:.2f}", f"{vt['warning_low']:.2f}–{vt['normal_low']:.2f}", f"{vt['normal_low']:.2f}–{vt['normal_high']:.2f}", f"{vt['normal_high']:.2f}–{vt['warning_high']:.2f}", f">{vt['warning_high']:.2f}"]
    v_cls = ["critical", "warning", "normal", "warning", "critical"]
    voltage = {}
    for label, types in (("distribution_transformers", ("distribution_transformer",)), ("feeders", ("feeder",)), ("substations", ("substation",)), ("meters", ("smart_meter",))):
        vals = [float(r["v_pu"]) for r in fresh if r["asset_type"] in types and r["v_pu"] is not None and r["v_pu"] >= DE_ENERGISED_PU]
        voltage[label] = {"bins": [{"label": v_labels[i], "count": c, "class": v_cls[i]} for i, c in enumerate(histogram(vals, v_edges))], "n": len(vals)}
    # alarms over time (guarded)
    alm_series: dict[str, Any] = {"available": False, "points": []}
    try:
        if has_table(db, "alerts"):
            cols = table_columns(db, "alerts")
            if {"raised_at", "severity"} <= cols:
                extra = " AND (a.org_unit_id = ANY(:scope) OR a.org_unit_id IS NULL)" if sp is not None and "org_unit_id" in cols else ""
                rows = _rows(db, f"""SELECT to_timestamp(floor(extract(epoch FROM a.raised_at) / :bs) * :bs) AS bucket, a.severity, count(*) AS n
                                     FROM alerts a WHERE a.raised_at >= :frm AND a.raised_at <= :to {extra} GROUP BY 1, 2 ORDER BY 1""",
                             {"bs": max(win.bucket_s, 900), "frm": win.start, "to": win.end, **(sp or {})})
                pts: dict[Any, dict] = {}
                for r in rows:
                    pts.setdefault(r["bucket"], {"ts": r["bucket"]})[r["severity"]] = int(r["n"])
                alm_series = {"available": True, "points": [pts[k] for k in sorted(pts)]}
    except Exception:  # noqa: BLE001
        db.rollback()
    return {
        "range": win.to_dict(), "demand_generation": demand, "energy_by_source": energy_by_source, "loading_distribution": loading,
        "voltage_distribution": voltage, "alarms_over_time": alm_series, "coverage": rng["coverage"], "data_class": "measured",
        "notes": {"energy_by_source": "integrated from bucket-average power (indicative); KPI energy uses the cumulative registers"},
    }
