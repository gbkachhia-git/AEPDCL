"""Module lifecycle: seed defaults, install the WS audience filters, subscribe to the bus, start the workers."""
from __future__ import annotations

import logging

from app.core.bus import bus
from app.core.db import session_scope
from app.core.ws_hub import hub
from app.modules.alerts import scada, service as svc
from app.modules.alerts.rules import ENGINE, seed_defaults
from app.modules.alerts.workers import RUNTIME, workers_enabled

log = logging.getLogger("discom.alerts")
_unsubs: list = []


def events_filter(principal, payload) -> bool:
    """`events` is shared with other modules: frames without routing hints pass; hinted frames follow the alert scope rules."""
    if "_ancestors" not in payload and "_user_ids" not in payload:
        return True
    return svc.ws_filter(principal, payload)


def on_startup(app) -> None:
    with session_scope() as db:
        stats = seed_defaults(db)
        ENGINE.reload(db)
    if any(stats.values()):
        log.info("alerts: seeded %s", stats)
    hub.add_filter("alerts", svc.ws_filter)
    hub.add_filter("events", events_filter)
    _unsubs.extend([
        bus.subscribe("telemetry.batch", RUNTIME.enqueue),
        bus.subscribe("source.alarm", scada.on_source_alarm),
        bus.subscribe("source.event", scada.on_source_event),
        bus.subscribe("topology.changed", lambda t, p: svc.clear_caches()),
    ])
    if workers_enabled():
        RUNTIME.start()
    log.info("alerts module ready (workers=%s)", workers_enabled())


def on_shutdown(app) -> None:
    RUNTIME.stop()
    while _unsubs:
        _unsubs.pop()()
