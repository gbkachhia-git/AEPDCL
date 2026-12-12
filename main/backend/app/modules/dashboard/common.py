"""Shared helpers of the dashboard module: org-scope SQL, time windows, TTL cache, KPI / drill-down builders."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.deps import scope_unit_ids
from app.core.errors import unprocessable
from app.core.principal import Principal
from app.modules.telemetry import repository as repo

# Asset types that publish telemetry (used for communication-failure accounting)
REPORTING_TYPES = ("substation", "power_transformer", "feeder", "distribution_transformer", "smart_meter", "solar_pv", "wind", "bess", "other_der")
DER_TYPES = ("solar_pv", "wind", "bess", "other_der")
GENERATION_TYPES = ("solar_pv", "wind", "other_der")  # BESS handled separately (signed)
TRANSFORMER_TYPES = ("power_transformer", "distribution_transformer")
VOLTAGE_LOCATION_TYPES = ("substation", "feeder", "distribution_transformer")
DE_ENERGISED_PU = 0.2  # a bus below this is treated as de-energised (outage), not as a low-voltage location

# Bucket used for chart series per requested range (seconds map is `repo.BUCKETS`)
RANGE_BUCKET = {"15m": "1m", "1h": "5m", "6h": "15m", "12h": "15m", "24h": "15m", "7d": "1h", "30d": "6h", "90d": "1d"}


# ------------------------------------------------------------------ time window
@dataclass(frozen=True)
class Window:
    key: str
    start: datetime
    end: datetime
    bucket: str

    @property
    def bucket_s(self) -> int:
        return repo.BUCKETS[self.bucket]

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "from": self.start, "to": self.end, "bucket": self.bucket, "hours": round(self.hours, 3)}


def _bucket_for(start: datetime, end: datetime) -> str:
    b = repo.auto_bucket(start, end)
    return "1m" if b == "raw" else b


def resolve_window(db: Session, rng: str | None, frm: datetime | None, to: datetime | None) -> Window:
    """`range` ∈ 15m|1h|6h|12h|24h|7d|30d|90d (anchored on max(wall-clock, newest telemetry)) or `custom` with from/to."""
    if rng == "custom" or frm is not None:
        if frm is None:
            raise unprocessable("range=custom requires 'from' (and optionally 'to')", "invalid_range")
        start, end = repo.resolve_range(db, None, frm, to)
        return Window("custom", start, end, _bucket_for(start, end))
    key = rng or "24h"
    start, end = repo.resolve_range(db, key, None, None)
    return Window(key, start, end, RANGE_BUCKET.get(key) or _bucket_for(start, end))


# ------------------------------------------------------------------ org scope (applies to assets; telemetry/consumers join on assets)
def scope_params(db: Session, user: Principal | None) -> dict[str, Any] | None:
    ids = scope_unit_ids(db, user) if user is not None else None
    return None if ids is None else {"scope": sorted(ids)}


def scope_sql(sp: dict[str, Any] | None, alias: str = "a") -> str:
    return "" if sp is None else f" AND {alias}.org_unit_id = ANY(:scope)"


def scope_key(sp: dict[str, Any] | None) -> str:
    return "all" if sp is None else ",".join(str(i) for i in sp["scope"])


def scoped_assets_subquery(sp: dict[str, Any] | None, types: tuple[str, ...] | None = None) -> str:
    cond = "a.deleted_at IS NULL" + scope_sql(sp)
    if types:
        cond += " AND a.asset_type = ANY(:_types)"
    return f"SELECT a.asset_id FROM assets a WHERE {cond}"


def has_table(db: Session, name: str) -> bool:
    return bool(db.execute(text("SELECT to_regclass(:n) IS NOT NULL"), {"n": f"public.{name}"}).scalar())


def table_columns(db: Session, name: str) -> set[str]:
    rows = db.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=:n"), {"n": name}).scalars()
    return set(rows)


# ------------------------------------------------------------------ TTL cache (single-flight per key)
class TTLCache:
    def __init__(self) -> None:
        self._data: dict[Any, tuple[float, Any]] = {}
        self._locks: dict[Any, threading.Lock] = {}
        self._glock = threading.Lock()

    def get_or_compute(self, key: Any, ttl: float, fn: Callable[[], Any]) -> Any:
        now = time.monotonic()
        hit = self._data.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        with self._glock:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            hit = self._data.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
            val = fn()
            self._data[key] = (time.monotonic(), val)
            if len(self._data) > 512:  # crude bound
                for k in sorted(self._data, key=lambda k: self._data[k][0])[:128]:
                    self._data.pop(k, None)
            return val

    def clear(self) -> None:
        with self._glock:
            self._data.clear()


cache = TTLCache()


def cache_ttl() -> float:
    return float(ss.get_setting("dashboard.cache_ttl_s", 3) or 0)


# ------------------------------------------------------------------ KPI / drill-down builders
def drill(route: str, query: dict[str, Any] | None = None, fallback: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Drill-down descriptor: the UI navigates to `route?query`; if `route` is not registered in the running UI it tries `fallback`."""
    d: dict[str, Any] = {"route": route, "query": {k: v for k, v in (query or {}).items() if v is not None}}
    if fallback:
        d["fallback"] = fallback
    return d


def kpi(kid: str, label: str, value: Any, unit: str | None = None, *, data_class: str = "measured", status: str | None = None,
        drilldown: dict[str, Any] | None = None, detail: dict[str, Any] | None = None, method: str | None = None,
        as_of: Any = None, stale: bool = False, hint: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"id": kid, "label": label, "value": value, "unit": unit, "data_class": data_class, "status": status,
                           "drilldown": drilldown, "detail": detail or {}, "stale": stale}
    if method:
        out["method"] = method
    if as_of is not None:
        out["as_of"] = as_of
    if hint:
        out["hint"] = hint
    return out


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def default_view_for(roles: tuple[str, ...]) -> str:
    """Role-based default dashboard view (the user can still switch)."""
    order = [
        ("control_room_operator", "operational"),
        ("electrical_engineer", "engineering"), ("gis_engineer", "engineering"), ("asset_manager", "engineering"), ("ai_analyst", "engineering"),
        ("management_viewer", "executive"), ("discom_admin", "executive"), ("system_admin", "executive"),
    ]
    rs = set(roles)
    for role, view in order:
        if role in rs:
            return view
    return "executive"


VIEWS = ("executive", "operational", "engineering")


def td(seconds: float) -> timedelta:
    return timedelta(seconds=seconds)
