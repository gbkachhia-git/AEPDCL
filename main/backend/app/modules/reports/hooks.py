"""Reports lifecycle: a small scheduler thread that runs due report schedules (disabled with REPORTS_WORKERS=false, e.g. in tests)."""
from __future__ import annotations

import logging
import os
import threading

from app.core.db import session_scope

log = logging.getLogger("discom.reports")
_stop = threading.Event()
_thread: threading.Thread | None = None


def workers_enabled() -> bool:
    return os.environ.get("REPORTS_WORKERS", "true").lower() not in ("0", "false", "no")


def _loop() -> None:
    from app.modules.reports import service as svc

    interval = float(os.environ.get("REPORTS_SCHEDULER_INTERVAL_S", "30"))
    _stop.wait(10.0)
    while not _stop.is_set():
        try:
            with session_scope() as db:
                done = svc.run_due_schedules(db)
                if done:
                    log.info("ran report schedules: %s", done)
        except Exception:  # noqa: BLE001
            log.exception("report scheduler iteration failed")
        _stop.wait(interval)


def on_startup(app) -> None:
    global _thread
    if not workers_enabled():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="report-scheduler", daemon=True)
    _thread.start()


def on_shutdown(app) -> None:
    _stop.set()
