"""Outages module lifecycle: bus subscriptions + a small restoration monitor."""
from __future__ import annotations

import logging
import threading

from app.core.bus import bus
from app.core.db import session_scope
from app.modules.alerts.workers import workers_enabled
from app.modules.outages import service as svc

log = logging.getLogger("discom.outages")
_unsubs: list = []
_stop = threading.Event()
_thread: threading.Thread | None = None
INTERVAL_S = 10.0


def _monitor() -> None:
    _stop.wait(5.0)
    while not _stop.is_set():
        try:
            with session_scope() as db:
                svc.evaluate_active(db)
        except Exception:  # noqa: BLE001
            log.exception("outage restoration monitor failed")
        _stop.wait(INTERVAL_S)


def on_startup(app) -> None:
    global _thread
    _unsubs.extend([bus.subscribe("alert.raised", svc.on_alert_raised), bus.subscribe("alert.updated", svc.on_alert_updated),
                    bus.subscribe("source.event", svc.on_source_event)])
    if workers_enabled():
        _stop.clear()
        _thread = threading.Thread(target=_monitor, name="outage-monitor", daemon=True)
        _thread.start()


def on_shutdown(app) -> None:
    _stop.set()
    while _unsubs:
        _unsubs.pop()()
