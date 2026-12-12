"""Small shared helpers for the agent tools / workflows (no I/O of their own)."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.models.assets import Asset
from app.modules.agents.tools import ToolError
from app.modules.telemetry import repository as repo

SEV_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}


def anchor(db: Session) -> datetime:
    """'Now' of the data (the simulator can run ahead of the wall clock)."""
    return repo.time_anchor(db)


def get_asset(db: Session, asset_id: str) -> Asset:
    a = db.scalar(select(Asset).where(Asset.asset_id == asset_id, Asset.deleted_at.is_(None)))
    if a is None:
        raise ToolError(f"asset '{asset_id}' not found")
    return a


def num(x: Any, nd: int = 3) -> Optional[float]:
    try:
        if x is None:
            return None
        f = float(x)
        return None if math.isnan(f) or math.isinf(f) else round(f, nd)
    except (TypeError, ValueError):
        return None


def pick(d: dict[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    return {k: d[k] for k in keys if k in d and d[k] is not None}


KEY_VALUES = ("v_pu", "v_ll_kv", "v_r", "v_y", "v_b", "i_avg_a", "p_kw", "q_kvar", "s_kva", "pf", "loading_pct", "temp_c", "winding_temp_c", "freq_hz",
              "energy_kwh", "tap_pos", "supply_ok", "comm_ok", "demand_kw", "i_unbalance_pct", "soc_pct", "irradiance_wm2")


def latest_compact(item: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not item:
        return None
    v = item.get("values", {})
    return {"ts": item.get("ts"), "age_s": item.get("age_s"), "stale": item.get("stale"), "quality": item.get("quality"),
            **{k: (num(v[k], 4) if isinstance(v[k], float) else v[k]) for k in KEY_VALUES if k in v and v[k] is not None}}


def series_df(db: Session, asset_id: str, fields: list[str], hours: float, bucket: str = "15m", agg: str = "avg") -> pd.DataFrame:
    """Telemetry series as a tz-aware, time-indexed DataFrame (empty frame if there is no data)."""
    to = anchor(db)
    frm = to - timedelta(hours=hours)
    s = repo.series(db, asset_id, fields, frm, to, bucket=bucket, agg=agg)
    if not s["points"]:
        return pd.DataFrame(columns=fields)
    df = pd.DataFrame(s["points"])
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df.set_index("ts").sort_index()


def confidence_from(*parts: tuple[float, str]) -> tuple[float, str]:
    """Combine named confidence factors multiplicatively. Returns (value, plain-language basis)."""
    v = 1.0
    why = []
    for f, label in parts:
        v *= max(0.0, min(1.0, f))
        why.append(f"{label} ×{f:.2f}")
    return round(v, 2), "; ".join(why)


def thresholds() -> dict[str, Any]:
    return ss.thresholds()


def utc_iso(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(v)


def describe_stats(s: pd.Series) -> dict[str, Any]:
    s = pd.to_numeric(s, errors="coerce").dropna()
    if s.empty:
        return {"count": 0}
    return {"count": int(s.size), "min": num(s.min()), "max": num(s.max()), "mean": num(s.mean()), "p95": num(np.percentile(s, 95)), "last": num(s.iloc[-1])}
