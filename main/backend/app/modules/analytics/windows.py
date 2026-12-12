"""Analysis windows and energy-register arithmetic.

Why not the hourly rollups?  `telemetry_hourly.energy_kwh_delta` is the increase of the cumulative register between the LAST
sample of consecutive hour buckets.  HT assets are stored at 15-minute resolution while smart meters are hourly, so those
deltas cover shifted intervals (up to 15 min apart) and a feeder/DT/meter balance built from them is noisy by several percent.
Here the cumulative registers are **linearly interpolated to exact whole-hour boundaries inside SQL** (last sample at/before
and first sample after each boundary), so every asset in a balance is measured over the SAME interval.

Energy over a window = register(t1) - register(t0); per-hour energy = successive differences. A register that goes backwards
(counter reset / regeneration) or has no bracketing samples yields NaN, never a made-up number.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Sequence

import numpy as np
import pandas as pd
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.core.errors import unprocessable
from app.models.base import utcnow

log = logging.getLogger("discom.analytics")

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc
# window names accepted from the shell's time-range picker plus a few energy-specific ones
RANGE_HOURS = {"15m": 1, "1h": 1, "6h": 6, "12h": 12, "24h": 24, "48h": 48, "72h": 72, "7d": 168, "30d": 720}
# how far from a boundary a bracketing sample may be (HT = 15-min history grid, meters = hourly)
LOOKBACK_H = {"smart_meter": 3.0}
DEFAULT_LOOKBACK_H = 1.5


def floor_hour(t: datetime) -> datetime:
    t = t.astimezone(UTC)
    return t.replace(minute=0, second=0, microsecond=0)


def ceil_hour(t: datetime) -> datetime:
    f = floor_hour(t)
    return f if f == t.astimezone(UTC) else f + timedelta(hours=1)


@dataclass
class Window:
    t0: datetime                       # effective start (whole hour, UTC)
    t1: datetime                       # effective end   (whole hour, UTC)
    requested_from: datetime
    requested_to: datetime
    label: str
    coverage: dict = field(default_factory=dict)  # asset_type -> {first, last}
    warnings: list = field(default_factory=list)

    @property
    def hours(self) -> int:
        return int(round((self.t1 - self.t0).total_seconds() / 3600))

    @property
    def requested_hours(self) -> float:
        return max((self.requested_to - self.requested_from).total_seconds() / 3600, 1e-9)

    @property
    def coverage_pct(self) -> float:
        return round(min(100.0, self.hours / self.requested_hours * 100.0), 1)

    @property
    def boundaries(self) -> list:
        return [self.t0 + timedelta(hours=i) for i in range(self.hours + 1)]

    def key(self) -> str:
        return f"{self.t0.isoformat()}|{self.t1.isoformat()}"

    def to_dict(self) -> dict:
        return {"label": self.label, "from": self.t0, "to": self.t1, "hours": self.hours, "requested_from": self.requested_from,
                "requested_to": self.requested_to, "coverage_pct": self.coverage_pct, "warnings": list(self.warnings),
                "data_available": {k: {"first": v.get("first"), "last": v.get("last")} for k, v in self.coverage.items()}}


def type_span(db: Session, types: Sequence[str]) -> dict:
    """First/last telemetry timestamp per asset type (uses the (asset_type, ts) index)."""
    rows = db.execute(text("SELECT asset_type, min(ts), max(ts) FROM telemetry WHERE asset_type = ANY(:t) AND energy_kwh IS NOT NULL GROUP BY asset_type"),
                      {"t": list(types)}).all()
    return {r[0]: {"first": r[1], "last": r[2]} for r in rows}


def _month_start_ist(t: datetime) -> datetime:
    l = t.astimezone(IST)
    return l.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def _year_start_ist(t: datetime) -> datetime:
    l = t.astimezone(IST)
    return l.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def resolve_window(db: Session, rng: Optional[str], frm: Optional[datetime], to: Optional[datetime], types: Sequence[str],
                   default: str = "24h") -> Window:
    """Whole-hour window clamped to what every required asset type actually has. Raises 422 when nothing overlaps.

    `rng`: 15m|1h|6h|12h|24h|48h|72h|7d|30d|mtd|ytd|custom (with `frm`/`to`). Anything the data cannot cover is reported in
    `warnings` and `coverage_pct` — a short history never silently becomes a long-window claim.
    """
    span = type_span(db, types)
    missing = [t for t in types if t not in span]
    if missing:
        raise unprocessable(f"No energy-register telemetry for: {', '.join(missing)}. Run the integration sync/backfill first.", "no_energy_data")
    data_last = min(v["last"] for v in span.values())
    data_first = max(v["first"] for v in span.values())
    warnings: list[str] = []
    rng = (rng or default)
    t1 = floor_hour(min(to.astimezone(UTC), data_last)) if to else floor_hour(data_last)
    end_req = to.astimezone(UTC) if to else t1          # a named range ends at the hour-aligned end of the data
    if rng in ("custom",) or frm is not None:
        start_req = frm.astimezone(UTC) if frm else t1 - timedelta(hours=RANGE_HOURS[default])
        label = "custom"
    elif rng == "mtd":
        start_req, label = _month_start_ist(t1), "month-to-date"
    elif rng == "ytd":
        start_req, label = _year_start_ist(t1), "year-to-date"
    elif rng in RANGE_HOURS:
        h = RANGE_HOURS[rng]
        if rng == "15m":
            warnings.append("Energy accounting needs whole hours; the 15 min range was widened to 1 h.")
        start_req, label = t1 - timedelta(hours=h), rng
    else:
        raise unprocessable(f"range must be one of {sorted(RANGE_HOURS) + ['mtd', 'ytd', 'custom']}", "invalid_range")
    if start_req >= end_req:
        raise unprocessable("'from' must be earlier than 'to'", "invalid_range")
    t0 = max(ceil_hour(start_req), ceil_hour(data_first))
    if t1 <= t0:
        raise unprocessable("The selected period has no overlapping telemetry for the required asset types "
                            f"(data available {data_first.isoformat()} … {data_last.isoformat()}).", "no_data_in_window")
    w = Window(t0=t0, t1=t1, requested_from=start_req, requested_to=end_req, label=label, coverage=span, warnings=warnings)
    if w.coverage_pct < 99.0:
        warnings.append(f"Requested {w.requested_hours:.0f} h but only {w.hours} h are covered by stored telemetry "
                        f"({w.coverage_pct:.0f}%); figures describe the covered part only.")
    return w


# --------------------------------------------------------------------------------------------- register interpolation
_BRACKET_SQL = """
SELECT b.i AS i, a.asset_id AS asset_id, x.ts AS ts, x.v AS v
FROM unnest(CAST(:bs AS timestamptz[])) WITH ORDINALITY AS b(b, i)
CROSS JOIN (SELECT asset_id FROM assets WHERE asset_id = ANY(:ids)) a
CROSS JOIN LATERAL (
    SELECT t.ts, t.{col} AS v FROM telemetry t
    WHERE t.asset_id = a.asset_id AND t.ts {cmp} b.b AND t.ts {bound} AND t.{col} IS NOT NULL
    ORDER BY t.ts {order} LIMIT 1
) x
"""


def _bracket(db: Session, ids: Sequence[str], boundaries: Sequence[datetime], col: str, lookback: timedelta, side: str):
    if side == "before":
        sql = _BRACKET_SQL.format(col=col, cmp="<=", bound="> b.b - CAST(:lb AS interval)", order="DESC")
    else:
        sql = _BRACKET_SQL.format(col=col, cmp=">", bound="<= b.b + CAST(:lb AS interval)", order="ASC")
    rows = db.execute(text(sql), {"bs": list(boundaries), "ids": list(ids), "lb": lookback}).all()
    return rows


def interpolate_registers(db: Session, ids: Sequence[str], boundaries: Sequence[datetime], col: str = "energy_kwh",
                          lookback_h: float = DEFAULT_LOOKBACK_H) -> pd.DataFrame:
    """Cumulative register of every asset at every boundary (rows = asset ids, columns = boundary index), linearly interpolated
    between the bracketing samples. NaN where an asset has no bracketing pair within `lookback_h`.

    The boundary of the newest data may have no sample *after* it: if the last sample lies within the look-back it is used
    as-is only when it is exactly on the boundary; otherwise the cell stays NaN (no extrapolation)."""
    ids = list(ids)
    nb = len(boundaries)
    out = np.full((len(ids), nb), np.nan)
    if not ids or nb == 0:
        return pd.DataFrame(out, index=ids)
    pos = {a: k for k, a in enumerate(ids)}
    lb = timedelta(hours=lookback_h)
    bs = [b.astimezone(UTC) for b in boundaries]
    before = _bracket(db, ids, bs, col, lb, "before")
    after = _bracket(db, ids, bs, col, lb, "after")
    tb = np.full((len(ids), nb), np.nan)   # epoch s of before-sample
    vb = np.full((len(ids), nb), np.nan)
    ta = np.full((len(ids), nb), np.nan)
    va = np.full((len(ids), nb), np.nan)
    for i, aid, ts, v in before:
        k = pos[aid]; tb[k, i - 1] = ts.timestamp(); vb[k, i - 1] = float(v)
    for i, aid, ts, v in after:
        k = pos[aid]; ta[k, i - 1] = ts.timestamp(); va[k, i - 1] = float(v)
    bt = np.array([b.timestamp() for b in bs])[None, :]
    with np.errstate(invalid="ignore", divide="ignore"):
        exact = tb == bt
        span = ta - tb
        frac = np.where(span > 0, (bt - tb) / span, 0.0)
        interp = vb + frac * (va - vb)
    out = np.where(exact, vb, interp)
    return pd.DataFrame(out, index=ids)


def hourly_energy(regs: pd.DataFrame) -> pd.DataFrame:
    """Per-hour energy (kWh) from boundary registers; negative steps (register reset) become NaN."""
    e = regs.diff(axis=1).iloc[:, 1:]
    return e.where(e >= -1e-9)


def window_energy(regs: pd.DataFrame) -> pd.Series:
    """Window energy per asset = last boundary - first boundary (NaN if either missing or the register went backwards)."""
    e = regs.iloc[:, -1] - regs.iloc[:, 0]
    return e.where(e >= -1e-9)


# --------------------------------------------------------------------------------------------- hourly statistics
HOURLY_SQL = """
SELECT t.asset_id AS asset_id, date_trunc('hour', t.ts, 'UTC') AS h,
       avg(t.p_kw) AS p_kw, avg(t.q_kvar) AS q_kvar, avg(t.s_kva) AS s_kva, avg(t.s_kva * t.s_kva) AS s2,
       avg(t.loading_pct) AS loading_pct, max(t.loading_pct) AS loading_max, avg(t.v_pu) AS v_pu, avg(t.temp_c) AS temp_c,
       avg(t.winding_temp_c) AS winding_temp_c, avg(t.ambient_temp_c) AS ambient_c, avg(t.v_hv_kv) AS v_hv_kv, avg(t.v_ll_kv) AS v_ll_kv,
       avg(t.tap_pos) AS tap_pos, count(*) AS n
FROM telemetry t
WHERE t.asset_type = ANY(:types) AND t.ts >= :t0 AND t.ts < :t1 {extra}
GROUP BY t.asset_id, date_trunc('hour', t.ts, 'UTC')
"""


def hourly_stats(db: Session, types: Sequence[str], t0: datetime, t1: datetime, asset_ids: Optional[Iterable[str]] = None) -> pd.DataFrame:
    """Hour-bucket means of P, Q, S, S², loading, voltage, temperature for assets of `types` in [t0, t1)."""
    extra = "AND t.asset_id = ANY(:ids)" if asset_ids is not None else ""
    params = {"types": list(types), "t0": t0, "t1": t1}
    if asset_ids is not None:
        params["ids"] = list(asset_ids)
    rows = db.execute(text(HOURLY_SQL.format(extra=extra)), params).mappings().all()
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=["asset_id", "h", "p_kw", "q_kvar", "s_kva", "s2", "loading_pct", "loading_max", "v_pu", "temp_c",
                                     "winding_temp_c", "ambient_c", "v_hv_kv", "v_ll_kv", "tap_pos", "n"])
    for c in df.columns:
        if c not in ("asset_id", "h"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df["h"] = pd.to_datetime(df["h"], utc=True)
    return df


def pivot_hours(df: pd.DataFrame, col: str, hours: Sequence[datetime]) -> pd.DataFrame:
    """asset x hour matrix of `col` aligned to the window's hour starts (NaN where the hour has no samples)."""
    idx = pd.DatetimeIndex([pd.Timestamp(h) for h in hours]).tz_convert("UTC") if len(hours) else pd.DatetimeIndex([], tz="UTC")
    if df.empty:
        return pd.DataFrame(index=[], columns=idx, dtype=float)
    m = df.pivot_table(index="asset_id", columns="h", values=col, aggfunc="mean")
    return m.reindex(columns=idx)
