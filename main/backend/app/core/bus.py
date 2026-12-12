"""In-process publish/subscribe bus used to decouple backend modules.

Why: the ingestion pipeline (INTEG), the alert/outage engines (ALERTS), the AI agents and the
WebSocket hub must react to each other without importing each other.  Handlers run synchronously in
the *publisher's* thread, so they must be fast (hand heavy work to your own queue/thread). A handler
that raises never affects the publisher or other handlers (the error is logged and counted).

Canonical topics (payloads are plain dicts / lists of dicts, JSON-serialisable):

    telemetry.batch      list[dict]  normalised LIVE telemetry rows just persisted (keys per docs/03 `telemetry` columns + asset_id, asset_type, quality, origin, seq;
                                 `ts` is a timezone-aware datetime; historical/backfill rows are never published)
    telemetry.latest     dict        single latest row (same shape) — high-rate, prefer telemetry.batch
    source.alarm         dict        alarm received from an external system (SCADA) — {source, alarm_id, asset_id, type, severity, state, value, threshold, raised_at, cleared_at, message}
    source.event         dict        event received from an external system — {source, event_id, type, asset_id, severity, ts, title, details}
    topology.changed     dict        {reason, asset_ids:[...]} after asset/connectivity/switch changes
    alert.raised         dict        alert row (as API dict) after creation
    alert.updated        dict        alert row after ack/assign/resolve/clear/escalate
    outage.started       dict        outage record
    outage.restored      dict        outage record
    integration.acked    dict        outbound message acknowledged by the target system
    ai.approved          dict        an AI proposal approved by a human (carries proposal id, approver)

Wildcards: subscribe("alert.*", fn) receives every topic starting with "alert.".
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from typing import Any, Callable

log = logging.getLogger("discom.bus")

Handler = Callable[[str, Any], None]


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._exact: dict[str, list[Handler]] = defaultdict(list)
        self._prefix: dict[str, list[Handler]] = defaultdict(list)
        self.published: dict[str, int] = defaultdict(int)
        self.handler_errors: int = 0

    def subscribe(self, topic: str, handler: Handler) -> Callable[[], None]:
        """Register `handler(topic, payload)`; returns an unsubscribe function."""
        with self._lock:
            if topic.endswith("*"):
                self._prefix[topic[:-1]].append(handler)
            else:
                self._exact[topic].append(handler)

        def _unsub() -> None:
            with self._lock:
                for table, key in ((self._prefix, topic[:-1]), (self._exact, topic)):
                    if handler in table.get(key, []):
                        table[key].remove(handler)

        return _unsub

    def publish(self, topic: str, payload: Any) -> int:
        """Deliver to all matching handlers synchronously; returns number of handlers invoked."""
        with self._lock:
            handlers = list(self._exact.get(topic, []))
            for prefix, hs in self._prefix.items():
                if topic.startswith(prefix):
                    handlers.extend(hs)
            self.published[topic] += 1
        for h in handlers:
            try:
                h(topic, payload)
            except Exception:  # noqa: BLE001 - isolate subscribers
                self.handler_errors += 1
                log.exception("bus handler failed for topic %s", topic)
        return len(handlers)

    def clear(self) -> None:
        """Remove all subscriptions (tests)."""
        with self._lock:
            self._exact.clear()
            self._prefix.clear()


bus = EventBus()
