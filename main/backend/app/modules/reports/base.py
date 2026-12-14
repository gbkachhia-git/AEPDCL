"""Report framework: registry, request context (window + scope + data access) and shared calculations.

Every number in a report is computed from the database in pandas/SQL by a builder function; nothing is hard-coded.

Conventions (stated in each report's "Basis & method" text):
* window       [start, end] in UTC. Relative ranges are anchored on max(wall clock, newest telemetry) like the rest of the platform.
* energy       trapezoidal integral of active power between CONSECUTIVE samples that are at most ``MAX_GAP_H`` apart
               (intervals across data gaps are skipped, never extrapolated).
* exposure     "hours above X" = interval-weighted: each sample counts for the time until the next sample (capped at ``MAX_GAP_H``).
* scope        network | zone | circle | division | subdivision | substation | feeder | asset, always intersected with the caller's own
               org-unit scope (RBAC); requesting something outside it is refused (403), never silently widened.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional, Sequence

import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.deps import descendant_unit_ids, scope_unit_ids
from app.core.errors import forbidden, not_found, unprocessable
from app.core.principal import Principal
from app.modules.assets.constants import ORG_LEVEL_LABELS
from app.engines.reports import Column, Provenance, TableSection
from app.modules.telemetry import repository as repo

IST = timezone(timedelta(hours=5, minutes=30))
MAX_GAP_H = 2.0
SCOPE_TYPES = ("network", "region", "zone", "circle", "division", "subdivision", "substation", "feeder", "asset")
ORG_LEVELS = ("region", "zone", "circle", "division", "subdivision")
DER_TYPES = ("solar_pv", "wind", "bess", "other_der")
TRANSFORMER_TYPES = ("power_transformer", "distribution_transformer")
RANGE_KEYS = ("15m", "1h", "6h", "12h", "24h", "7d", "30d", "90d")


class ReportError(Exception):
    """Raised by a builder when the report cannot be produced; `code` becomes the API error code."""

    def __init__(self, message: str, code: str = "report_unavailable"):
        super().__init__(message)
        self.code = code


# ================================================================================================ output model
@dataclass
class ReportOut:
    sections: list = field(default_factory=list)  # engine sections AFTER the key-figures table
    kpis: list[dict] = field(default_factory=list)  # {metric, value, unit, basis}
    notes: list[str] = field(default_factory=list)  # data-availability / method lines (rendered as text section)
    empty: bool = False  # True when there was no data at all in the window/scope


@dataclass
class ReportDef:
    id: str
    title: str
    domain: str  # Grid | Network | Operations | Energy | AI & Assets
    description: str
    builder: Callable[["Ctx"], ReportOut]
    scope_types: tuple[str, ...] = ("network", "region", "zone", "circle", "division", "subdivision", "substation", "feeder")
    options: list[dict] = field(default_factory=list)  # [{key,label,type:number|select|boolean|text,default,min,max,options?}]
    default_range: str = "7d"
    needs: tuple[str, ...] = ()  # informational: data sources used

    def catalog_entry(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "domain": self.domain, "description": self.description, "scope_types": list(self.scope_types),
                "options": self.options, "default_range": self.default_range, "ranges": list(RANGE_KEYS), "formats": ["pdf", "xlsx", "csv"],
                "data_sources": list(self.needs)}


REGISTRY: dict[str, ReportDef] = {}


def report(id: str, title: str, domain: str, description: str, **kw: Any) -> Callable[[Callable[["Ctx"], ReportOut]], Callable[["Ctx"], ReportOut]]:
    def deco(fn: Callable[["Ctx"], ReportOut]) -> Callable[["Ctx"], ReportOut]:
        REGISTRY[id] = ReportDef(id=id, title=title, domain=domain, description=description, builder=fn, **kw)
        return fn

    return deco


# ================================================================================================ request context
class Ctx:
    """Everything a builder needs: resolved window, scoped asset table and telemetry access (all scope-filtered)."""

    def __init__(self, db: Session, user: Optional[Principal], start: datetime, end: datetime, range_key: str, scope_type: str,
                 scope_id: Optional[str], scope_label: str, scope_where: str, scope_params: dict[str, Any], options: dict[str, Any]):
        self.db = db
        self.user = user
        self.start = start
        self.end = end
        self.range_key = range_key
        self.scope_type = scope_type
        self.scope_id = scope_id
        self.scope_label = scope_label
        self._where = scope_where
        self._params = scope_params
        self.options = options
        self.unrestricted = scope_type == "network" and not scope_params.get("user_units")  # no org/RBAC restriction at all
        self.th = ss.thresholds()
        self._assets: Optional[pd.DataFrame] = None
        self._org: Optional[dict[int, dict[str, str]]] = None

    # ---------------------------------------------------------------- basics
    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0

    def opt(self, key: str, default: Any = None) -> Any:
        v = self.options.get(key)
        return default if v is None or v == "" else v

    def prov(self, data_class: str, source: str, note: Optional[str] = None) -> Provenance:
        return Provenance(data_class=data_class, source=source, as_of=f"{self.start:%Y-%m-%d %H:%M}–{self.end:%Y-%m-%d %H:%M} UTC", note=note)

    # ---------------------------------------------------------------- assets
    def assets(self, *types: str) -> pd.DataFrame:
        if self._assets is None:
            sql = (
                "SELECT a.asset_id, a.asset_type, a.name, a.org_unit_id, a.substation_id, a.feeder_id, a.parent_asset_id, a.voltage_kv, a.rated_kva, "
                "a.rated_a, a.rated_kw, a.status, a.health_score, a.commissioned_on, a.lat, a.lon, a.attrs FROM assets a "
                f"WHERE a.deleted_at IS NULL AND {self._where} ORDER BY a.asset_id"
            )
            self._assets = pd.read_sql_query(text(sql), self.db.connection(), params=self._params)
        df = self._assets
        return df[df.asset_type.isin(types)].copy() if types else df.copy()

    def ids(self, *types: str) -> list[str]:
        return self.assets(*types).asset_id.tolist()

    def name_of(self) -> dict[str, str]:
        a = self.assets()
        return dict(zip(a.asset_id, a.name))

    def org(self) -> dict[int, dict[str, str]]:
        """org_unit id → {region, zone, circle, division, subdivision: unit name} (ancestors by level)."""
        if self._org is None:
            rows = self.db.execute(text("SELECT id, name, level, parent_id FROM org_units")).all()
            by = {r.id: r for r in rows}
            out: dict[int, dict[str, str]] = {}
            for r in rows:
                chain, cur, guard = {}, r, 0
                while cur is not None and guard < 12:
                    chain[cur.level] = cur.name
                    cur = by.get(cur.parent_id)
                    guard += 1
                out[r.id] = chain
            self._org = out
        return self._org

    def region_of(self, org_unit_id: Any) -> Optional[str]:
        if org_unit_id is None or (isinstance(org_unit_id, float) and math.isnan(org_unit_id)):
            return None
        return self.org().get(int(org_unit_id), {}).get("region")

    def zone_of(self, org_unit_id: Any) -> Optional[str]:
        if org_unit_id is None or (isinstance(org_unit_id, float) and math.isnan(org_unit_id)):
            return None
        return self.org().get(int(org_unit_id), {}).get("zone")

    # ---------------------------------------------------------------- telemetry (scope already applied through the id list)
    def telemetry(self, asset_ids: Sequence[str], cols: Iterable[str], start: Optional[datetime] = None, end: Optional[datetime] = None) -> pd.DataFrame:
        ids = list(asset_ids)
        cols = list(cols)
        if not ids:
            return pd.DataFrame(columns=["asset_id", "ts", *cols])
        sql = f"SELECT asset_id, ts, {', '.join(cols)} FROM telemetry WHERE asset_id = ANY(:ids) AND ts >= :s AND ts <= :e ORDER BY asset_id, ts"
        df = pd.read_sql_query(text(sql), self.db.connection(), params={"ids": ids, "s": start or self.start, "e": end or self.end})
        df["ts"] = pd.to_datetime(df["ts"], utc=True)
        return df

    def latest(self, asset_ids: Sequence[str]) -> pd.DataFrame:
        ids = list(asset_ids)
        if not ids:
            return pd.DataFrame()
        df = pd.read_sql_query(text("SELECT * FROM telemetry_latest WHERE asset_id = ANY(:ids)"), self.db.connection(), params={"ids": ids})
        return df


# ================================================================================================ scope + window resolution
def _unit_by_ref(db: Session, ref: str) -> Optional[Any]:
    return db.execute(text("SELECT id, unit_id, name, level FROM org_units WHERE unit_id = :r OR name = :r"), {"r": ref}).first()


def build_ctx(db: Session, user: Optional[Principal], d: ReportDef, params: dict[str, Any]) -> Ctx:
    """Resolve window + scope (+ RBAC) from the request parameters."""
    rng = params.get("range") or d.default_range
    frm, to = params.get("from"), params.get("to")
    if rng == "custom" or frm:
        if not frm:
            raise unprocessable("range=custom requires 'from'", "invalid_range")
        start, end = repo.resolve_range(db, None, _dt(frm), _dt(to) if to else None)
        rng = "custom"
    else:
        if rng not in RANGE_KEYS:
            raise unprocessable(f"range must be one of {list(RANGE_KEYS)} or custom", "invalid_range")
        start, end = repo.resolve_range(db, rng, None, _dt(to) if to else None)

    stype = (params.get("scope_type") or "network").lower()
    sid = params.get("scope_id") or None
    if stype not in SCOPE_TYPES:
        raise unprocessable(f"scope_type must be one of {list(SCOPE_TYPES)}", "invalid_scope")
    if stype != "network" and not sid:
        raise unprocessable(f"scope_id is required for scope_type '{stype}'", "invalid_scope")
    if stype not in d.scope_types:
        raise unprocessable(f"report '{d.id}' does not support scope_type '{stype}' (supported: {list(d.scope_types)})", "invalid_scope")

    user_units = scope_unit_ids(db, user) if user is not None else None
    where, p, label = ["TRUE"], {}, "Entire network"
    if stype in ORG_LEVELS:
        u = _unit_by_ref(db, str(sid))
        if u is None or u.level != stype:
            raise not_found(f"{stype} '{sid}' not found")
        ids = descendant_unit_ids(db, u.id)
        if user_units is not None and u.id not in user_units:
            raise forbidden(f"{stype} '{sid}' is outside your data scope", "out_of_scope")
        where.append("a.org_unit_id = ANY(:unit_ids)")
        p["unit_ids"] = sorted(ids)
        lvl = ORG_LEVEL_LABELS.get(stype, stype.title())
        label = u.name if lvl.lower() in u.name.lower() else f"{lvl} {u.name}"
    elif stype in ("substation", "feeder", "asset"):
        row = db.execute(text("SELECT asset_id, name, org_unit_id, asset_type FROM assets WHERE asset_id = :i AND deleted_at IS NULL"), {"i": sid}).first()
        if row is None:
            raise not_found(f"{stype} '{sid}' not found")
        if stype == "substation" and row.asset_type != "substation" or stype == "feeder" and row.asset_type != "feeder":
            raise unprocessable(f"'{sid}' is a {row.asset_type}, not a {stype}", "invalid_scope")
        if user_units is not None and (row.org_unit_id is None or row.org_unit_id not in user_units):
            raise forbidden(f"{stype} '{sid}' is outside your data scope", "out_of_scope")
        col = {"substation": "a.substation_id", "feeder": "a.feeder_id", "asset": None}[stype]
        where.append(f"({col} = :sid OR a.asset_id = :sid)" if col else "a.asset_id = :sid")
        p["sid"] = sid
        label = f"{stype.title()} {row.asset_id} · {row.name}"
    if user_units is not None:
        where.append("a.org_unit_id = ANY(:user_units)")
        p["user_units"] = sorted(user_units)
    opts = dict(params.get("options") or {})
    return Ctx(db, user, start, end, rng, stype, sid, label, " AND ".join(where), p, opts)


def _dt(v: Any) -> datetime:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    return repo.parse_ts(v)


# ================================================================================================ calculations
def interval_weights(df: pd.DataFrame, max_gap_h: float = MAX_GAP_H) -> pd.Series:
    """Hours each sample 'represents' = time to the next sample of the same asset, capped; the last sample of an asset weighs 0."""
    nxt = df.groupby("asset_id", sort=False)["ts"].shift(-1)
    w = (nxt - df["ts"]).dt.total_seconds() / 3600.0
    return w.clip(upper=max_gap_h).fillna(0.0)


def segment_kwh(df: pd.DataFrame, col: str = "p_kw", max_gap_h: float = MAX_GAP_H, sign: Optional[str] = None) -> pd.DataFrame:
    """Energy of every interval between CONSECUTIVE samples of an asset: columns asset_id, ts (end of the interval), kwh.
    Intervals longer than ``max_gap_h`` (data gaps) are dropped. ``sign`` = 'pos'|'neg' keeps only the positive / negative part of
    the power (negative returned as a positive magnitude) — used for BESS charge/discharge and reverse flow."""
    if df.empty:
        return pd.DataFrame(columns=["asset_id", "ts", "kwh"])
    d = df[["asset_id", "ts", col]].dropna(subset=[col]).sort_values(["asset_id", "ts"]).copy()
    v = d[col].astype(float)
    if sign == "pos":
        v = v.clip(lower=0)
    elif sign == "neg":
        v = (-v).clip(lower=0)
    d["v"] = v
    g = d.groupby("asset_id", sort=False)
    dt_h = (d["ts"] - g["ts"].shift()).dt.total_seconds() / 3600.0
    prev = g["v"].shift()
    d["kwh"] = ((d["v"] + prev) / 2.0 * dt_h).where((dt_h > 0) & (dt_h <= max_gap_h))
    return d.loc[d["kwh"].notna(), ["asset_id", "ts", "kwh"]]


def integrate_kwh(df: pd.DataFrame, col: str = "p_kw", max_gap_h: float = MAX_GAP_H, sign: Optional[str] = None) -> pd.Series:
    """Per-asset trapezoidal energy (kWh) of ``col`` (kW) — the sum of :func:`segment_kwh` (assets with no valid interval give 0)."""
    if df.empty:
        return pd.Series(dtype=float)
    seg = segment_kwh(df, col, max_gap_h, sign)
    tot = seg.groupby("asset_id", sort=False)["kwh"].sum()
    return tot.reindex(sorted(df["asset_id"].unique())).fillna(0.0)


def hours_where(df: pd.DataFrame, mask: pd.Series, max_gap_h: float = MAX_GAP_H) -> pd.Series:
    """Per-asset interval-weighted hours where ``mask`` is True."""
    if df.empty:
        return pd.Series(dtype=float)
    w = interval_weights(df, max_gap_h)
    return (w * mask.astype(float)).groupby(df["asset_id"], sort=False).sum()


def peak_row(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """Per asset: max of ``col`` and the (first) timestamp it occurred."""
    d = df.dropna(subset=[col])
    if d.empty:
        return pd.DataFrame(columns=["asset_id", "peak", "peak_ts"])
    idx = d.groupby("asset_id", sort=False)[col].idxmax()
    out = d.loc[idx, ["asset_id", col, "ts"]].rename(columns={col: "peak", "ts": "peak_ts"})
    return out.reset_index(drop=True)


def fnum(v: Any, nd: int = 3) -> Optional[float]:
    """JSON/Excel-safe rounded number (None for NaN/None/inf)."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


def iso(ts: Any) -> Optional[str]:
    if ts is None or (isinstance(ts, float) and math.isnan(ts)):
        return None
    t = pd.Timestamp(ts)
    if pd.isna(t):
        return None
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return t.strftime("%Y-%m-%d %H:%M")


def kpi(metric: str, value: Any, unit: str = "", basis: str = "", nd: int = 3) -> dict[str, Any]:
    """Headline figure. Integers (incl. numpy ints) stay integers so counts are not rendered as '10.00'; floats are rounded to ``nd``."""
    import numbers

    if isinstance(value, bool):
        v: Any = value
    elif isinstance(value, numbers.Integral):
        v = int(value)
    elif isinstance(value, (int, float)) or isinstance(value, numbers.Real):
        v = fnum(value, nd)
    else:
        v = value
    return {"metric": metric, "value": v, "unit": unit, "basis": basis}


def kpi_table(kpis: list[dict], prov: Provenance) -> TableSection:
    cols = [Column("metric", "Metric", None, "left", 3), Column("value", "Value", "auto", "right", 1.4), Column("unit", "Unit", None, "left", 1), Column("basis", "Basis", None, "left", 3)]
    return TableSection("Key figures", cols, [dict(k) for k in kpis], provenance=prov, description="Headline figures for the selected window and scope.")


def class_of_voltage(pu: pd.Series, th: dict[str, Any]) -> pd.Series:
    """normal | warning | critical (de-energised handled by the caller)."""
    v = th["voltage"]
    out = pd.Series("normal", index=pu.index, dtype=object)
    out[(pu < v["normal_low"]) | (pu > v["normal_high"])] = "warning"
    out[(pu < v["warning_low"]) | (pu > v["warning_high"])] = "critical"
    return out


def loading_class(pct: float, th: dict[str, Any]) -> str:
    L = th["loading"]
    if pct is None or (isinstance(pct, float) and math.isnan(pct)):
        return "n/a"
    if pct > L["high_max"]:
        return "overloaded"
    if pct > L["warning_max"]:
        return "high"
    if pct > L["normal_max"]:
        return "warning"
    return "normal"


def pct(a: float, b: float) -> Optional[float]:
    return None if not b else 100.0 * a / b
