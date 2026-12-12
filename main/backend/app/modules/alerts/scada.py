"""Ingest alarms/events received from external systems (SCADA) via the in-process bus (`source.alarm`, `source.event`).

An external alarm is linked to — not duplicated by — the alert our own rule engine raised for the same asset and category:
the alert gets a `scada_alarms` evidence entry and a timeline event, and keeps its own lifecycle. When no matching alert exists a
`source: "scada"` alert is created; it is cleared when the SCADA alarm clears.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import session_scope
from app.models.base import utcnow
from app.modules.alerts import catalog as cat
from app.modules.alerts import service as svc
from app.modules.alerts.models import Alert
from app.modules.telemetry import repository as repo

log = logging.getLogger("discom.alerts.scada")


def _ts(v: Any) -> datetime | None:
    try:
        return repo.parse_ts(v) if v else None
    except Exception:  # noqa: BLE001
        return None


def handle_alarm(db: Session, em: svc.Emitter, alarm: dict[str, Any], now: datetime | None = None) -> tuple[Alert | None, str]:
    """Process one SCADA alarm dict ({source, alarm_id, asset_id, type, severity, state, value, threshold, raised_at, cleared_at, message})."""
    now = now or utcnow()
    asset_id = alarm.get("asset_id")
    if not asset_id:
        return None, "ignored"
    source = str(alarm.get("source") or "SCADA")
    ref = f"{source}:{alarm.get('alarm_id')}"
    category = cat.SCADA_TYPE_TO_CATEGORY.get(str(alarm.get("type")), "scada_alarm")
    severity = cat.SCADA_SEVERITY.get(str(alarm.get("severity")), "medium")
    entry = {"alarm_id": alarm.get("alarm_id"), "type": alarm.get("type"), "severity": alarm.get("severity"), "state": alarm.get("state"), "value": alarm.get("value"),
             "threshold": alarm.get("threshold"), "message": alarm.get("message"), "raised_at": alarm.get("raised_at"), "cleared_at": alarm.get("cleared_at")}
    existing = svc.active_alert(db, asset_id, category)

    if str(alarm.get("state")) == "cleared":
        a = existing or db.scalar(select(Alert).where(Alert.external_ref == ref, Alert.condition_active.is_(True)).limit(1))
        if a is None:
            return None, "no_alert"
        svc.add_event(db, a.id, source, "scada_cleared", entry, now)
        if a.source == "scada":  # alerts we own end with the alarm; rule-engine alerts are cleared by their own hysteresis
            svc.clear_alert(db, em, a, now=now, reason="SCADA alarm cleared", actor=source)
            return a, "cleared"
        return a, "linked"

    a, action = svc.raise_alert(db, em, category=category, severity=severity, asset_id=asset_id, source="scada", data_class="measured", metric=alarm.get("type"),
                                value=_num(alarm.get("value")), threshold=_num(alarm.get("threshold")), unit=alarm.get("unit"), message=alarm.get("message") or None,
                                external_ref=ref, evidence={"scada_alarms": [entry], "ts": alarm.get("raised_at") or now.isoformat()}, now=now, actor=source)
    if action in ("updated", "recurred", "unchanged", "suppressed") and a.source != "scada":
        ev = dict(a.evidence or {})
        lst = list(ev.get("scada_alarms") or [])
        if not any(x.get("alarm_id") == entry["alarm_id"] for x in lst):
            lst.append(entry)
            ev["scada_alarms"] = lst[-10:]
            a.evidence = ev
            svc.add_event(db, a.id, source, "scada_alarm", entry, now)
            action = "linked"
    return a, action


def _num(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


EVENT_CATEGORY = {"distribution_transformer": "transformer_failure", "power_transformer": "transformer_failure", "feeder": "feeder_outage"}


def handle_event(db: Session, em: svc.Emitter, event: dict[str, Any], now: datetime | None = None) -> tuple[Alert | None, str]:
    """Only `equipment_fault` events become alerts (outage start/restore events are consumed by the outages module)."""
    if str(event.get("type")) != "equipment_fault" or not event.get("asset_id"):
        return None, "ignored"
    ctx = svc.ASSETS.get(db, event["asset_id"])
    category = EVENT_CATEGORY.get((ctx.asset_type if ctx else None) or event.get("asset_type") or "", "scada_alarm")
    severity = cat.SCADA_SEVERITY.get(str(event.get("severity")), "high")
    return svc.raise_alert(db, em, category=category, severity=severity, asset_id=event["asset_id"], source="scada", data_class="measured", title=event.get("title") or None,
                           message=(event.get("title") or "Equipment fault reported by SCADA"), external_ref=f"{event.get('source') or 'SCADA'}:event:{event.get('event_id')}",
                           evidence={"scada_event": event, "ts": event.get("ts")}, now=now or utcnow(), ctx=ctx)


# ------------------------------------------------------------------ bus handlers
def on_source_alarm(topic: str, payload: Any) -> None:
    if not isinstance(payload, dict):
        return
    with session_scope() as db:
        em = svc.Emitter()
        try:
            handle_alarm(db, em, payload)
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
            log.exception("SCADA alarm handling failed: %s", payload)
            return
    em.flush()


def on_source_event(topic: str, payload: Any) -> None:
    if not isinstance(payload, dict) or str(payload.get("type")) != "equipment_fault":
        return
    with session_scope() as db:
        em = svc.Emitter()
        try:
            handle_event(db, em, payload)
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
            log.exception("SCADA event handling failed: %s", payload)
            return
    em.flush()
