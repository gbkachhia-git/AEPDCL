"""DB-backed configuration (`app_settings`): defaults, typed validation, cached reads, threshold helpers.

Every threshold in the platform is read through here — nothing is hard-coded elsewhere (docs/05 §5)."""
from __future__ import annotations

import threading
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.errors import ApiError, unprocessable
from app.core.principal import Principal
from app.models.security import AppSetting


def default_settings() -> list[dict]:
    cfg = get_settings()
    rows: list[dict] = []

    def add(key, value, category, description, vtype="number", secret=False, **constraints):
        rows.append({"key": key, "value": value, "category": category, "description": description,
                     "value_type": vtype, "constraints": constraints or None, "is_secret": secret})

    # voltage (pu)
    add("threshold.voltage.normal_low", 0.95, "threshold", "Lower bound of normal voltage band (pu)", min=0.5, max=1.2)
    add("threshold.voltage.normal_high", 1.05, "threshold", "Upper bound of normal voltage band (pu)", min=0.8, max=1.5)
    add("threshold.voltage.warning_low", 0.90, "threshold", "Below this = critical undervoltage (pu)", min=0.5, max=1.2)
    add("threshold.voltage.warning_high", 1.10, "threshold", "Above this = critical overvoltage (pu)", min=0.8, max=1.5)
    # loading (%)
    add("threshold.loading.normal_max", 80, "threshold", "Loading % up to which state is normal", min=10, max=200)
    add("threshold.loading.warning_max", 90, "threshold", "Loading % up to which state is warning", min=10, max=200)
    add("threshold.loading.high_max", 100, "threshold", "Loading % up to which state is high (above = overloaded)", min=10, max=300)
    # frequency (Hz)
    add("threshold.frequency.low", 49.5, "threshold", "Frequency low warning (Hz)", min=45, max=55)
    add("threshold.frequency.high", 50.5, "threshold", "Frequency high warning (Hz)", min=45, max=55)
    add("threshold.frequency.critical_low", 49.0, "threshold", "Frequency critical low (Hz)", min=45, max=55)
    add("threshold.frequency.critical_high", 51.0, "threshold", "Frequency critical high (Hz)", min=45, max=55)
    add("threshold.pf.min", 0.90, "threshold", "Minimum acceptable power factor", min=0.1, max=1.0)
    add("threshold.loss.feeder_warn_pct", 10, "threshold", "Feeder loss warning (% of input energy)", min=0, max=100)
    add("threshold.loss.feeder_critical_pct", 15, "threshold", "Feeder loss critical (% of input energy)", min=0, max=100)
    # loss thresholds for the other levels of the energy-accounting tree (ANALYTICS; % of the node's input energy, input - billed)
    add("threshold.loss.dt_warn_pct", 8, "threshold", "Distribution-transformer loss warning (% of input energy)", min=0, max=100)
    add("threshold.loss.dt_critical_pct", 12, "threshold", "Distribution-transformer loss critical (% of input energy)", min=0, max=100)
    add("threshold.loss.substation_warn_pct", 6, "threshold", "Substation loss warning (% of input energy)", min=0, max=100)
    add("threshold.loss.substation_critical_pct", 10, "threshold", "Substation loss critical (% of input energy)", min=0, max=100)
    add("threshold.loss.network_warn_pct", 8, "threshold", "Network loss warning (% of input energy)", min=0, max=100)
    add("threshold.loss.network_critical_pct", 12, "threshold", "Network loss critical (% of input energy)", min=0, max=100)
    add("threshold.temp.dt_warn_c", 85, "threshold", "Transformer temperature warning (°C)", min=20, max=200)
    add("threshold.temp.dt_critical_c", 95, "threshold", "Transformer temperature critical (°C)", min=20, max=250)
    # health
    add("health.good_min", 80, "health", "Health score ≥ this = good", min=0, max=100)
    add("health.fair_min", 60, "health", "Health score ≥ this = fair", min=0, max=100)
    add("health.poor_min", 40, "health", "Health score ≥ this = poor (below = critical)", min=0, max=100)
    # telemetry / ingestion
    add("telemetry.stale_after_s", 120, "telemetry", "Seconds without data before an asset is flagged no-comms", min=5, max=86400)
    add("ingest.store_interval_s.ht", 60, "ingestion", "Raw-store interval for HT assets (s)", min=1, max=3600)
    add("ingest.store_interval_s.meter", 900, "ingestion", "Raw-store interval for smart meters (s)", min=1, max=86400)
    add("ingest.ws_throttle_hz", 2, "ingestion", "Max live WebSocket telemetry frames per asset per client (Hz)", min=0.1, max=20)
    # alerts
    add("alerts.reminder_after_min", 5, "alerts", "Reminder for unacknowledged alerts (min)", min=1, max=1440)
    add("alerts.escalate_after_min", 15, "alerts", "Escalate unacknowledged Critical/High alerts (min)", min=1, max=1440)
    add("alerts.dedupe_window_s", 300, "alerts", "Alert de-duplication window (s)", min=0, max=86400)
    # load flow
    add("loadflow.default_algorithm", "nr", "loadflow", "Default load-flow algorithm", "select", options=["nr", "bfsw", "iwamoto_nr", "gs"])
    add("loadflow.max_iter", 30, "loadflow", "Max iterations", "integer", min=1, max=1000)
    add("loadflow.tolerance_mva", 1e-8, "loadflow", "Convergence tolerance (MVA)", min=1e-12, max=1)
    # AI
    add("ai.provider", "none", "ai", "LLM provider", "select", options=["none", "openai_compatible", "ollama"])
    add("ai.base_url", "", "ai", "LLM base URL (OpenAI-compatible / Ollama)", "string")
    add("ai.model", "", "ai", "LLM model name", "string")
    add("ai.api_key", "", "ai", "LLM API key", "string", secret=True)
    add("ai.temperature", 0.1, "ai", "Sampling temperature", min=0, max=2)
    add("ai.max_tool_steps", 12, "ai", "Max tool-calling steps per request", "integer", min=1, max=100)
    # agents (AI-AGENTS stream): governance knobs — nothing here can switch on autonomous execution
    add("agents.auto_investigate", False, "ai", "Start an investigation-only agent run automatically for new Critical/High alerts (never executes anything)", "boolean")
    add("agents.auto_investigate_dedupe_min", 15, "ai", "Do not auto-investigate the same asset again within N minutes", "integer", min=1, max=1440)
    add("agents.proposal_ttl_min", 60, "ai", "Minutes a pending AI proposal stays approvable before it expires", "integer", min=1, max=10080)
    add("agents.verify_timeout_s", 45, "ai", "Seconds to wait for telemetry to confirm an executed switching action", "integer", min=1, max=600)
    add("agents.worker_threads", 4, "ai", "Concurrent agent runs (background worker pool size)", "integer", min=1, max=16)
    add("agents.max_issues_in_summary", 5, "ai", "Executive-summary workflow: maximum number of issues investigated in depth", "integer", min=1, max=25)
    # copilot (COPILOT stream): chat limits — the Copilot can never execute actions, whatever is configured here
    add("copilot.rate_limit_per_min", 30, "ai", "Copilot: maximum messages per user per minute (HTTP 429 above)", "integer", min=1, max=600)
    add("copilot.investigation_timeout_s", 240, "ai", "Copilot: how long a chat waits for an agent investigation before showing progress so far", "integer", min=10, max=1800)
    add("copilot.history_messages", 12, "ai", "Copilot: previous messages given to the optional LLM as conversation context", "integer", min=0, max=50)
    add("copilot.llm_enabled", True, "ai", "Copilot: allow the LLM tool-calling path when a provider is configured (false = always deterministic)", "boolean")
    # integration
    add("integration.sim.base_url", cfg.sim_base_url, "integration", "Simulator (external systems) base URL", "string")
    add("integration.sim.api_key", cfg.sim_api_key, "integration", "Simulator API key", "string", secret=True)
    add("integration.mqtt.host", cfg.mqtt_host, "integration", "MQTT broker host", "string")
    add("integration.mqtt.port", cfg.mqtt_port, "integration", "MQTT broker port", "integer", min=1, max=65535)
    add("integration.mqtt.user", cfg.mqtt_username, "integration", "MQTT username", "string")
    add("integration.mqtt.password", cfg.mqtt_password, "integration", "MQTT password", "string", secret=True)
    add("integration.outbound.max_attempts", 3, "integration", "Delivery attempts per outbound message (retry on 5xx/429/timeouts)", "integer", min=1, max=10)
    add("integration.outbound.backoff_s", 1.0, "integration", "Base back-off between outbound retries (s, doubles each attempt)", min=0.05, max=60)
    add("integration.outbound.mqtt_ack_timeout_s", 5, "integration", "Wait for the MQTT acknowledgement of an outbound insight (s)", min=1, max=60)
    add("integration.backfill_days", 14, "integration", "History backfill: days of HT telemetry loaded on start (chunked, newest first, resumable)", min=0.04, max=90)
    add("integration.backfill_meter_hours", 72, "integration", "History backfill: hours of smart-meter hourly intervals loaded on start", min=0, max=2160)
    add("dashboard.refresh_s", 5, "dashboard", "Dashboard auto-refresh interval (s)", "integer", min=1, max=3600)
    # --- dashboard analytics tunables (DASH stream; read with get_setting(key, default))
    add("dashboard.cache_ttl_s", 3, "dashboard", "Server-side cache of the dashboard summary (s)", "number", min=0, max=300)
    add("dashboard.range_cache_s", 15, "dashboard", "Freshness of range figures: energy, peak, losses (s); older values are served while refreshing", "number", min=1, max=600)
    add("dashboard.insights.ttl_s", 300, "dashboard", "AI-insight recomputation interval (s)", "number", min=30, max=86400)
    add("dashboard.insights.horizon_h", 24, "dashboard", "Overload forecast horizon (hours)", "integer", min=1, max=96)
    add("dashboard.insights.lookback_days", 14, "dashboard", "History analysed by the insight engines (days)", "number", min=2, max=90)
    add("dashboard.insights.top_n", 12, "dashboard", "Maximum insights per type", "integer", min=1, max=50)
    add("dashboard.insights.anomaly_recent_h", 12, "dashboard", "Only anomalies that ended within this many hours are reported", "number", min=1, max=168)
    add("dashboard.insights.voltage_margin_pu", 0.003, "dashboard", "A voltage-violation prediction must be outside the band by at least this margin (pu)", "number", min=0, max=0.05)
    add("dashboard.insights.assumed_age_years", 10, "dashboard", "Transformer age assumed by the health index when commissioning date is unknown (years)", "number", min=0, max=80)
    # analytics (ANALYTICS stream): energy cost ASSUMPTIONS (no tariff/PPA system is integrated), theft/metering screens, refresh
    add("energy.tariff.grid_rs_per_kwh", 5.5, "analytics", "ASSUMPTION: average grid purchase cost (Rs/kWh) used for the blended cost of supply", min=0, max=100)
    add("energy.tariff.solar_rs_per_kwh", 3.2, "analytics", "ASSUMPTION: solar (rooftop/PPA) energy cost (Rs/kWh)", min=0, max=100)
    add("energy.tariff.bess_rs_per_kwh", 6.0, "analytics", "ASSUMPTION: battery discharge energy cost incl. cycling (Rs/kWh)", min=0, max=100)
    add("analytics.theft.billing_ratio_min", 0.90, "analytics", "Consumers whose billed/metered energy ratio is below this are flagged (billing shortfall vs AMI)", min=0.1, max=1.0)
    add("analytics.theft.low_utilisation_pct", 5, "analytics", "Meters using less than this % of connected load over the window are flagged (zero/very low consumption)", min=0, max=100)
    add("analytics.theft.dt_unexplained_pp", 3, "analytics", "DT stage loss above the technical estimate by more than this many percentage points is flagged", min=0, max=100)
    add("analytics.theft.peer_z", 3.5, "analytics", "Robust z-score (vs same-category peers on the same DT) beyond which a meter is flagged", min=1, max=20)
    add("analytics.refresh_min", 30, "analytics", "Scheduled refresh interval of cached analytics (min)", "integer", min=1, max=1440)
    add("analytics.forecast.history_days", 21, "analytics", "History window used for load forecasts (days)", "integer", min=2, max=120)
    add("analytics.forecast.limit_fraction", 1.0, "analytics", "Overload limit as a fraction of rating for predicted-overload screening", min=0.5, max=1.5)
    add("analytics.forecast.min_loading_pct", 50, "analytics", "Only assets currently loaded above this % are screened with the full forecasting engine", min=0, max=150)
    return rows


# relations that must hold after any update:  (keys in strictly increasing order)
ORDER_RULES: list[tuple[str, list[str]]] = [
    ("voltage band", ["threshold.voltage.warning_low", "threshold.voltage.normal_low", "threshold.voltage.normal_high", "threshold.voltage.warning_high"]),
    ("loading bands", ["threshold.loading.normal_max", "threshold.loading.warning_max", "threshold.loading.high_max"]),
    ("frequency band", ["threshold.frequency.critical_low", "threshold.frequency.low", "threshold.frequency.high", "threshold.frequency.critical_high"]),
    ("loss thresholds", ["threshold.loss.feeder_warn_pct", "threshold.loss.feeder_critical_pct"]),
    ("DT loss thresholds", ["threshold.loss.dt_warn_pct", "threshold.loss.dt_critical_pct"]),
    ("substation loss thresholds", ["threshold.loss.substation_warn_pct", "threshold.loss.substation_critical_pct"]),
    ("network loss thresholds", ["threshold.loss.network_warn_pct", "threshold.loss.network_critical_pct"]),
    ("temperature thresholds", ["threshold.temp.dt_warn_c", "threshold.temp.dt_critical_c"]),
    ("health bands", ["health.poor_min", "health.fair_min", "health.good_min"]),
]


def seed_defaults(db: Session) -> int:
    """Insert any default setting that does not exist yet (never overwrites admin edits)."""
    existing = set(db.scalars(select(AppSetting.key)))
    n = 0
    for row in default_settings():
        if row["key"] not in existing:
            db.add(AppSetting(**row))
            n += 1
    db.flush()
    return n


# ---------------------------------------------------------------- validation
def validate_value(row: AppSetting, value: Any) -> Any:
    t, c = row.value_type, (row.constraints or {})
    try:
        if t in ("number", "integer"):
            if isinstance(value, bool) or value is None or value == "":
                raise ValueError("a number is required")
            value = float(value)
            if t == "integer":
                if value != int(value):
                    raise ValueError("an integer is required")
                value = int(value)
            if "min" in c and value < c["min"]:
                raise ValueError(f"must be ≥ {c['min']}")
            if "max" in c and value > c["max"]:
                raise ValueError(f"must be ≤ {c['max']}")
        elif t == "bool":
            if not isinstance(value, bool):
                raise ValueError("a boolean is required")
        elif t == "select":
            if value not in (c.get("options") or []):
                raise ValueError(f"must be one of {c.get('options')}")
        elif t == "string":
            if not isinstance(value, str):
                raise ValueError("a string is required")
    except ValueError as e:
        raise unprocessable(f"Invalid value for '{row.key}': {e}", "invalid_setting", {"key": row.key}) from e
    return value


def _check_order(values: dict[str, Any]) -> None:
    for label, keys in ORDER_RULES:
        seq = [values.get(k) for k in keys]
        if any(v is None for v in seq):
            continue
        for a, b, ka, kb in zip(seq, seq[1:], keys, keys[1:]):
            if not a < b:
                raise unprocessable(
                    f"Invalid {label}: '{ka}' ({a}) must be lower than '{kb}' ({b})", "invalid_setting_order",
                    {"keys": keys, "values": seq},
                )


# ---------------------------------------------------------------- cache
_cache: dict[str, Any] = {}
_cache_at: float = 0.0
_lock = threading.Lock()
_TTL = 5.0


def invalidate_cache() -> None:
    global _cache_at
    with _lock:
        _cache_at = 0.0


def _load() -> dict[str, Any]:
    global _cache, _cache_at
    with _lock:
        if _cache and time.monotonic() - _cache_at < _TTL:
            return _cache
        db = SessionLocal()
        try:
            data = {r.key: r.value for r in db.scalars(select(AppSetting))}
        finally:
            db.close()
        if not data:  # DB not seeded yet — fall back to defaults so nothing crashes
            data = {r["key"]: r["value"] for r in default_settings()}
        _cache, _cache_at = data, time.monotonic()
        return _cache


def get_setting(key: str, default: Any = None) -> Any:
    return _load().get(key, default)


def thresholds() -> dict[str, Any]:
    g = get_setting
    return {
        "voltage": {k: g(f"threshold.voltage.{k}") for k in ("normal_low", "normal_high", "warning_low", "warning_high")},
        "loading": {k: g(f"threshold.loading.{k}") for k in ("normal_max", "warning_max", "high_max")},
        "frequency": {k: g(f"threshold.frequency.{k}") for k in ("low", "high", "critical_low", "critical_high")},
        "power_factor": {"min": g("threshold.pf.min")},
        "loss": {"feeder_warn_pct": g("threshold.loss.feeder_warn_pct"), "feeder_critical_pct": g("threshold.loss.feeder_critical_pct")},
        "temperature": {"dt_warn_c": g("threshold.temp.dt_warn_c"), "dt_critical_c": g("threshold.temp.dt_critical_c")},
        "health": {"good_min": g("health.good_min"), "fair_min": g("health.fair_min"), "poor_min": g("health.poor_min")},
        "telemetry": {"stale_after_s": g("telemetry.stale_after_s")},
        "colors": COLORS,
    }


COLORS = {
    "normal": "#2e9e5b", "warning": "#e6c229", "high": "#f08a24", "critical": "#d64545",
    "no_comms": "#8b95a1", "de_energised": "#4b5563",
}


def classify_loading(pct: float | None) -> str:
    if pct is None:
        return "unknown"
    t = thresholds()["loading"]
    if pct < t["normal_max"]:
        return "normal"
    if pct < t["warning_max"]:
        return "warning"
    if pct <= t["high_max"]:
        return "high"
    return "critical"


def classify_voltage(pu: float | None) -> str:
    if pu is None:
        return "unknown"
    t = thresholds()["voltage"]
    if t["normal_low"] <= pu <= t["normal_high"]:
        return "normal"
    if t["warning_low"] <= pu < t["normal_low"] or t["normal_high"] < pu <= t["warning_high"]:
        return "warning"
    return "critical"


def classify_health(score: float | None) -> str:
    if score is None:
        return "unknown"
    h = thresholds()["health"]
    if score >= h["good_min"]:
        return "good"
    if score >= h["fair_min"]:
        return "fair"
    if score >= h["poor_min"]:
        return "poor"
    return "critical"


# ---------------------------------------------------------------- mutations
def serialize(row: AppSetting, reveal_secrets: bool = False) -> dict:
    masked = row.is_secret and not reveal_secrets
    return {
        "key": row.key,
        "value": ("********" if row.value else "") if masked else row.value,
        "category": row.category,
        "description": row.description,
        "value_type": row.value_type,
        "constraints": row.constraints,
        "is_secret": row.is_secret,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at,
    }


def update_settings(db: Session, actor: Principal, changes: dict[str, Any]) -> list[AppSetting]:
    if not changes:
        raise unprocessable("No settings supplied", "no_changes")
    rows = {r.key: r for r in db.scalars(select(AppSetting).where(AppSetting.key.in_(list(changes))))}
    missing = [k for k in changes if k not in rows]
    if missing:
        raise ApiError(404, "unknown_setting", f"Unknown setting(s): {', '.join(missing)}", {"keys": missing})
    merged = {r.key: r.value for r in db.scalars(select(AppSetting))}
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for key, raw in changes.items():
        row = rows[key]
        if row.is_secret and raw == "********":
            continue  # unchanged masked value echoed back by the UI
        val = validate_value(row, raw)
        before[key], after[key] = (None if row.is_secret else row.value), (None if row.is_secret else val)
        merged[key] = val
    _check_order(merged)
    updated = []
    for key in after:
        row = rows[key]
        row.value = merged[key]
        row.updated_by = actor.username
        updated.append(row)
    # audit_log.entity_id is varchar(128): a joined key list overflowed it (HTTP 500) once >~3 settings changed at once.
    keys = list(after)
    entity_id = ",".join(keys)
    if len(entity_id) > 120:
        entity_id = f"{keys[0]} (+{len(keys) - 1} more)"
    audit.record(db, actor, "settings.update", "app_settings", entity_id, before, after, detail={"keys": keys})
    db.commit()
    invalidate_cache()
    return updated
