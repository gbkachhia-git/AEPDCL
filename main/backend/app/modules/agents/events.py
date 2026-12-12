"""Fan-out helpers: WebSocket `agents` frames, bus topics and in-app notification rows. Every function is best-effort and
never raises (a notification failure must not break an investigation)."""
from __future__ import annotations

import logging
from typing import Any, Optional

from app.core.bus import bus

log = logging.getLogger("agents.events")


def emit(type_: str, **payload: Any) -> None:
    """WebSocket frame on channel `agents` (docs/05 §4): run_started | step | run_finished | approval_required | proposal_updated."""
    try:
        from app.core.ws_hub import hub

        hub.publish("agents", {"type": type_, **payload})
    except Exception:  # noqa: BLE001
        log.debug("ws emit failed", exc_info=True)


def bus_publish(topic: str, payload: dict[str, Any]) -> None:
    try:
        bus.publish(topic, payload)
    except Exception:  # noqa: BLE001
        log.debug("bus publish failed", exc_info=True)


def notify_user(db, *, user_id: Optional[int], username: Optional[str], subject: str, body: str, kind: str = "agent", meta: Optional[dict] = None) -> None:
    """Persist an in-app notification (alerts `notifications` table) for a user — the RFP's "users shall receive
    notifications upon completion"."""
    if not username and not user_id:
        return
    try:
        from app.modules.alerts.models import Notification

        db.add(Notification(user_id=user_id, username=username, recipient=username, channel="inapp", kind=kind[:16], status="logged",
                            subject=subject[:255], body=body, meta=meta))
        db.flush()
    except Exception:  # noqa: BLE001
        log.debug("notification skipped", exc_info=True)
