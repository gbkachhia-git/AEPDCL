"""Calculations shared by several report builders (all pure pandas on frames pulled through :class:`Ctx`)."""
from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.engines.reports import Series
from app.modules.reports.base import Ctx, hours_where, integrate_kwh, interval_weights, peak_row

BUCKET_MIN_COVERAGE = 0.5  # a time bucket counts for fleet totals only when ≥ 50 % of the assets reported in it


def ensure_loading(df: pd.DataFrame, assets: pd.DataFrame) -> pd.DataFrame:
    """Add/complete ``loading_pct`` — use the reported value, else S / rated kVA × 100 (else rated current)."""
    if df.empty:
        df["loading_pct"] = pd.Series(dtype=float)
        return df
    rated = assets.set_index("asset_id")["rated_kva"]
    rated_a = assets.set_index("asset_id")["rated_a"]
    if "loading_pct" not in df:
        df["loading_pct"] = np.nan
    r = df["asset_id"].map(rated)
    s = df["s_kva"] if "s_kva" in df else pd.Series(np.nan, index=df.index)
    calc = (s / r * 100.0).where(r > 0)
    if "i_avg_a" in df:
        calc = calc.fillna((df["i_avg_a"] / df["asset_id"].map(rated_a) * 100.0).where(df["asset_id"].map(rated_a) > 0))
    df["loading_pct"] = df["loading_pct"].fillna(calc)
    return df


def asset_stats(df: pd.DataFrame) -> pd.DataFrame:
    """Per-asset statistics from a telemetry frame (columns present are used): n, p_peak, p_peak_ts, p_avg, kwh, kvah, pf (energy weighted),
    v_min/avg/max, load_peak/avg/peak_ts, temp_max/avg, freq_avg/min/max, i_peak."""
    if df.empty:
        return pd.DataFrame(columns=["n"]).rename_axis("asset_id")
    g = df.groupby("asset_id", sort=True)
    out = pd.DataFrame({"n": g.size()})
    if "p_kw" in df:
        out["p_peak"] = g["p_kw"].max()
        out["p_avg"] = g["p_kw"].mean()
        out["kwh"] = integrate_kwh(df, "p_kw")
        pk = peak_row(df, "p_kw").set_index("asset_id")
        out["p_peak_ts"] = pk["peak_ts"]
    if "s_kva" in df and "p_kw" in df:
        out["kvah"] = integrate_kwh(df, "s_kva")
        out["pf"] = (out["kwh"] / out["kvah"]).where(out["kvah"] > 0)
    if "v_pu" in df:
        out["v_min"] = g["v_pu"].min()
        out["v_avg"] = g["v_pu"].mean()
        out["v_max"] = g["v_pu"].max()
    if "loading_pct" in df:
        out["load_peak"] = g["loading_pct"].max()
        out["load_avg"] = g["loading_pct"].mean()
        pk = peak_row(df, "loading_pct").set_index("asset_id")
        out["load_peak_ts"] = pk["peak_ts"]
    if "temp_c" in df:
        out["temp_max"] = g["temp_c"].max()
        out["temp_avg"] = g["temp_c"].mean()
    if "freq_hz" in df:
        out["freq_avg"] = g["freq_hz"].mean()
        out["freq_min"] = g["freq_hz"].min()
        out["freq_max"] = g["freq_hz"].max()
    return out


def bucket_total(df: pd.DataFrame, col: str, n_assets: int, freq: str = "15min", min_cov: float = BUCKET_MIN_COVERAGE) -> pd.Series:
    """Fleet total of ``col`` per time bucket: mean per asset inside the bucket, then summed across assets; buckets where fewer
    than ``min_cov`` of ``n_assets`` reported are dropped (partial sums would understate demand)."""
    if df.empty or n_assets <= 0:
        return pd.Series(dtype=float)
    d = df[["asset_id", "ts", col]].dropna(subset=[col]).copy()
    d["b"] = d["ts"].dt.floor(freq)
    per = d.groupby(["b", "asset_id"])[col].mean().reset_index()
    tot = per.groupby("b")[col].sum()
    cnt = per.groupby("b")["asset_id"].nunique()
    return tot[cnt >= max(1, np.ceil(min_cov * n_assets))]


def display_freq(hours: float) -> str:
    """Bucket width for charts so every series stays ≤ ~700 points."""
    return "15min" if hours <= 7 * 24 else ("1h" if hours <= 30 * 24 else "6h")


def to_series(name: str, s: pd.Series, scale: float = 1.0, nd: int = 3) -> Series:
    return Series(name=name, x=[pd.Timestamp(i).strftime("%Y-%m-%d %H:%M") for i in s.index], y=[round(float(v) * scale, nd) for v in s.values])


def ts_table_rows(s: pd.Series, scale: float = 1.0, nd: int = 3) -> list[dict[str, Any]]:
    return [{"ts": pd.Timestamp(i).strftime("%Y-%m-%d %H:%M"), "value": round(float(v) * scale, nd)} for i, v in s.items()]


def alerts_df(ctx: Ctx, asset_ids: Optional[list[str]] = None, categories: Optional[list[str]] = None) -> pd.DataFrame:
    """Alerts RAISED inside the window for assets in scope."""
    ids = asset_ids if asset_ids is not None else ctx.ids()
    if not ids:
        return pd.DataFrame(columns=["id", "category", "severity", "state", "asset_id", "asset_type", "asset_name", "feeder_id", "substation_id", "raised_at", "data_class", "source", "title"])
    sql = ("SELECT id, category, severity, state, asset_id, asset_type, asset_name, feeder_id, substation_id, raised_at, resolved_at, data_class, source, title, value, threshold, unit "
           "FROM alerts WHERE raised_at >= :s AND raised_at <= :e AND asset_id = ANY(:ids)")
    p: dict[str, Any] = {"s": ctx.start, "e": ctx.end, "ids": ids}
    if categories:
        sql += " AND category = ANY(:cats)"
        p["cats"] = categories
    df = pd.read_sql_query(text(sql + " ORDER BY raised_at"), ctx.db.connection(), params=p)
    if not df.empty:
        df["raised_at"] = pd.to_datetime(df["raised_at"], utc=True)
    return df


def outages_df(ctx: Ctx) -> pd.DataFrame:
    """Outages overlapping the window whose root asset is in scope."""
    ids = ctx.ids()
    cols = ["id", "kind", "root_asset_id", "root_asset_name", "feeder_id", "substation_id", "state", "fault_type", "cause", "started_at", "restored_at", "duration_min",
            "customers_affected", "dt_count", "lost_load_kw", "restoration_method"]
    if not ids:
        return pd.DataFrame(columns=cols)
    sql = (f"SELECT {', '.join(cols)} FROM outages WHERE started_at <= :e AND (restored_at IS NULL OR restored_at >= :s) AND root_asset_id = ANY(:ids) ORDER BY started_at")
    df = pd.read_sql_query(text(sql), ctx.db.connection(), params={"s": ctx.start, "e": ctx.end, "ids": ids})
    for c in ("started_at", "restored_at"):
        df[c] = pd.to_datetime(df[c], utc=True)
    return df


def counts_by(df: pd.DataFrame, col: str, order: Optional[list[str]] = None) -> dict[str, int]:
    if df.empty:
        return {k: 0 for k in (order or [])}
    vc = df[col].value_counts().to_dict()
    if order:
        return {k: int(vc.get(k, 0)) for k in order}
    return {str(k): int(v) for k, v in vc.items()}


__all__ = ["asset_stats", "alerts_df", "bucket_total", "counts_by", "display_freq", "ensure_loading", "hours_where", "integrate_kwh", "interval_weights", "outages_df",
           "to_series", "ts_table_rows"]
