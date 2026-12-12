"""Per-asset live status for the GIS (pure functions + one small dataclass; no DB access).

Colour semantics (docs/05 §5):  normal green · warning yellow · high orange · critical red · no_comms grey ·
de_energised dark grey (dashed).  Every class is derived from `telemetry_latest` + the thresholds stored in
`app_settings` (never hard-coded here).  Assets that do not report telemetry (busbars, grid sources …) are `static`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from app.core import settings_service as ss

# asset types that publish telemetry (everything else is drawn as a static, uncoloured symbol)
TELEMETRY_TYPES = frozenset({"substation", "power_transformer", "feeder", "distribution_transformer", "smart_meter",
                             "solar_pv", "bess", "wind", "other_der"})
SWITCH_TYPES = frozenset({"switch", "circuit_breaker", "isolator"})
STATIC_COLOR = "#94a3b8"
# Load-side assets that report V≈0 when they lose supply (DER legitimately report no voltage at night). Same 0.2 pu criterion as ALERTS `dead_v_pu`.
DEAD_V_PU = 0.2
DEAD_V_TYPES = frozenset({"substation", "power_transformer", "feeder", "distribution_transformer", "smart_meter"})

# severity order used to pick the "worst" class of a group (clusters, composite status)
CLASS_ORDER = ["unknown", "static", "normal", "no_comms", "warning", "high", "critical", "de_energised"]
_RANK = {c: i for i, c in enumerate(CLASS_ORDER)}

METRICS = ("status", "loading", "voltage", "comms", "losses", "outage")
METRIC_UNITS = {"status": None, "loading": "%", "voltage": "pu", "comms": "s", "losses": "%", "outage": None}


def color_for(cls: str | None) -> str:
    return ss.COLORS.get(cls or "", STATIC_COLOR)


def worst(classes: Iterable[str]) -> str:
    best = "unknown"
    for c in classes:
        if _RANK.get(c, 0) > _RANK[best]:
            best = c
    return best


@dataclass
class Snapshot:
    """Computed live status of one asset."""

    cls: str                      # composite class
    comm: str                     # ok | stale | none | n/a
    de_energised: bool
    loading_pct: float | None
    v_pu: float | None
    loading_class: str
    voltage_class: str
    p_kw: float | None
    ts: datetime | None
    age_s: float | None
    position: str | None          # open | closed for switch-type assets
    abnormal_position: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"cls": self.cls, "comm": self.comm, "de": self.de_energised, "loading_pct": _r(self.loading_pct, 1),
                "v_pu": _r(self.v_pu, 4), "loading_class": self.loading_class, "voltage_class": self.voltage_class,
                "p_kw": _r(self.p_kw, 1), "ts": self.ts, "age_s": _r(self.age_s, 0), "position": self.position}


def _r(v: float | None, n: int) -> float | None:
    return None if v is None else round(float(v), n)


def derive(asset_type: str, asset_status: str | None, switch_state: str | None, normally_open: bool, t: Any | None,
           now: datetime, stale_after: float) -> Snapshot:
    """Composite status of an asset from its registry row + latest telemetry row `t` (ORM row or None)."""
    ts = getattr(t, "ts", None)
    seen = getattr(t, "last_seen_at", None) or ts
    age = (now - seen).total_seconds() if seen is not None else None
    loading = getattr(t, "loading_pct", None)
    v_pu = getattr(t, "v_pu", None)
    p_kw = getattr(t, "p_kw", None)

    # ---- switchgear: judged by position, not by electrical class
    if asset_type in SWITCH_TYPES:
        pos = switch_state or (getattr(t, "extra", None) or {}).get("state") if t is not None else switch_state
        pos = pos or switch_state
        # normal = closed (or open when it is a normally-open point); anything else is an abnormal position
        abnormal = bool(pos) and ((pos == "open") != bool(normally_open))
        if pos is None:
            cls = "static"
        elif not abnormal:
            cls = "normal"
        else:
            cls = "warning" if (pos == "closed" and normally_open) else "high"   # tie closed (transfer) vs tripped/opened
        return Snapshot(cls, "n/a", False, None, None, "unknown", "unknown", None, ts, age, pos, abnormal)

    if asset_type not in TELEMETRY_TYPES:
        return Snapshot("static", "n/a", asset_status == "out_of_service", None, None, "unknown", "unknown", None, None, None, None)

    comm = "none"
    stale = False
    if t is not None:
        stale = bool(getattr(t, "stale", False)) or (age is not None and age > stale_after) or getattr(t, "comm_ok", None) is False
        comm = "stale" if stale else "ok"
    # `supply_ok` exists only on meters; dead feeders/DTs are reported as V≈0 (same 0.2 pu criterion as ALERTS `dead_v_pu` and the dashboard).
    # A stale reading is a comms problem, not evidence of an outage.
    supply_lost = getattr(t, "supply_ok", None) is False or (
        t is not None and not stale and asset_type in DEAD_V_TYPES and v_pu is not None and v_pu < DEAD_V_PU)
    de = asset_status == "out_of_service" or supply_lost
    l_cls = ss.classify_loading(loading)
    v_cls = ss.classify_voltage(v_pu)
    if de:
        cls = "de_energised"
    elif t is None or stale:
        cls = "no_comms"
    else:
        cls = worst([l_cls, v_cls])
        if cls in ("unknown", "static"):
            cls = "normal" if (loading is not None or v_pu is not None or p_kw is not None) else "unknown"
    return Snapshot(cls, comm, de, loading, v_pu, l_cls, v_cls, p_kw, ts, age, None)


def metric_view(s: Snapshot, metric: str, loss: dict | None = None) -> tuple[str, float | None, str | None]:
    """(class, value, unit) of a snapshot for a colour-by metric."""
    if metric not in METRICS:
        metric = "status"
    unit = METRIC_UNITS[metric]
    if s.cls == "static" or (s.comm == "n/a" and s.position is None):
        return "static", None, unit
    if s.position is not None:            # switchgear always shows its position class
        return s.cls, None, unit
    if metric == "status":
        return s.cls, s.loading_pct, "%"
    if metric == "outage":
        return ("de_energised" if s.de_energised else "normal"), None, None
    if metric == "comms":
        if s.de_energised:
            return "de_energised", s.age_s, "s"
        return ("normal" if s.comm == "ok" else "no_comms"), s.age_s, "s"
    if s.de_energised:
        return "de_energised", None, unit
    if s.comm in ("none", "stale"):
        return "no_comms", None, unit
    if metric == "loading":
        return s.loading_class, s.loading_pct, "%"
    if metric == "voltage":
        return s.voltage_class, s.v_pu, "pu"
    if metric == "losses":
        if not loss or loss.get("class") in (None, "unknown"):
            return "unknown", None, "%"
        return loss["class"], loss.get("loss_pct"), "%"
    return s.cls, None, None


def stale_after_s() -> float:
    return float(ss.get_setting("telemetry.stale_after_s", 120))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
