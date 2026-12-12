"""Scheduled refresh of the heavy analytics (overloads, anomalies, health, network forecast, loss bundle).

Runs in one daemon thread every `analytics.refresh_min` minutes (first run ~20 s after start so the app is responsive).
Disabled with env ANALYTICS_AUTOSTART=false (tests). Failures are recorded in `analytics_results` (status=error) — never raised."""
from __future__ import annotations

import logging
import os
import threading
import time

from app.core import settings_service as ss
from app.core.db import session_scope
from app.modules.analytics import forecasting as FC
from app.modules.analytics import losses as L
from app.modules.analytics.cache import cached, params_hash, store_db

log = logging.getLogger("discom.analytics.worker")
_stop = threading.Event()
_thread: threading.Thread | None = None


def autostart() -> bool:
    return os.environ.get("ANALYTICS_AUTOSTART", "true").lower() not in ("0", "false", "no")


def refresh_all() -> dict:
    """Recompute the default (unscoped) results; returns {kind: ok|error}. Safe to call from any thread."""
    out: dict = {}
    jobs = [
        ("overloads", {"h": 24, "r": "low", "t": None}, lambda db: FC.overload_screen(db, None, 24, None, "low", None)),
        ("anomalies", {"k": "loading", "l": 40}, lambda db: FC.anomaly_scan(db, None, "loading", 40)),
        ("anomalies", {"k": "voltage", "l": 40}, lambda db: FC.anomaly_scan(db, None, "voltage", 40)),
        ("health", {"k": "all"}, lambda db: FC.health_scan(db, None, "all")),
        ("forecast", {"s": "network", "m": "p_kw", "h": 24, "d": None}, lambda db: FC.run_forecast(db, None, "network", "p_kw", 24, None)),
    ]
    for kind, params, fn in jobs:
        key = f"{kind}:{params.get('k') or ''}"
        t0 = time.time()
        try:
            with session_scope() as db:
                cached(kind, "all", params, 0.0, lambda: fn(db), refresh=True, persist=True)
            out[key] = "ok"
        except Exception as e:  # noqa: BLE001
            log.warning("analytics refresh %s failed: %s", key, e)
            store_db(kind, "all", params_hash(params), None, (time.time() - t0) * 1000, "error", str(e)[:500])
            out[key] = "error"
    try:
        with session_scope() as db:
            L.get_bundle(db, None, "24h")  # warm the loss bundle
        out["losses"] = "ok"
    except Exception as e:  # noqa: BLE001
        log.warning("analytics loss warm-up failed: %s", e)
        out["losses"] = "error"
    return out


def _loop() -> None:
    if _stop.wait(8.0):  # first warm-up shortly after start; user requests meanwhile use analytics.cache.heavy (never blocks)
        return
    while not _stop.is_set():
        try:
            res = refresh_all()
            log.info("analytics refresh: %s", res)
        except Exception:  # noqa: BLE001
            log.exception("analytics refresh loop")
        minutes = max(1.0, float(ss.get_setting("analytics.refresh_min", 30)))
        if _stop.wait(minutes * 60.0):
            break


def on_startup(app) -> None:
    global _thread
    if not autostart():
        log.info("analytics worker disabled (ANALYTICS_AUTOSTART=false)")
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="analytics-refresh", daemon=True)
    _thread.start()


def on_shutdown(app) -> None:
    _stop.set()
