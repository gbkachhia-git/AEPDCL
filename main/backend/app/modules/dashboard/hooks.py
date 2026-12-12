"""Background refresh of the dashboard AI insights (disabled with DASHBOARD_INSIGHTS_BG=false; tests disable it)."""
from __future__ import annotations

import logging
import os
import threading

log = logging.getLogger("discom.dashboard")
_stop = threading.Event()
_thread: threading.Thread | None = None


def _loop() -> None:
    from app.core import settings_service as ss
    from app.modules.dashboard import insights

    if _stop.wait(5):  # let the app settle first
        return
    from app.modules.dashboard import service

    while not _stop.is_set():
        for rng in ("1h", "24h", "7d"):  # keep the common, unscoped range figures warm so the first dashboard load is instant
            try:
                service.refresh_range(None, rng)
            except Exception:  # noqa: BLE001
                log.exception("range warm-up failed for %s", rng)
        try:
            insights.trigger(force=False)
        except Exception:  # noqa: BLE001
            log.exception("insight refresh trigger failed")
        ttl = float(ss.get_setting("dashboard.insights.ttl_s", 300) or 300)
        _stop.wait(min(max(10.0, ttl / 20), 30.0))


def on_startup(app) -> None:  # noqa: ARG001
    global _thread
    if os.environ.get("DASHBOARD_INSIGHTS_BG", "true").strip().lower() not in ("1", "true", "yes", "on"):
        log.info("DASHBOARD_INSIGHTS_BG disabled — insights computed on demand only")
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="dashboard-insights-refresh", daemon=True)
    _thread.start()


def on_shutdown(app) -> None:  # noqa: ARG001
    _stop.set()
