"""Shared helpers for the ALERTS / OUTAGES tests (plain module — not conftest — so it is imported exactly once)."""
from __future__ import annotations

from datetime import datetime, timezone


def mkrow(asset_id: str, asset_type: str, ts: datetime | None = None, **values) -> dict:
    """A normalised telemetry row (the shape published on the bus topic `telemetry.batch`)."""
    return {"asset_id": asset_id, "asset_type": asset_type, "ts": ts or datetime.now(timezone.utc), "quality": "good", "origin": "simulator", **values}


def alerts_in_db(**filters):
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.modules.alerts.models import Alert

    db = SessionLocal()
    try:
        q = select(Alert).order_by(Alert.id)
        for k, v in filters.items():
            q = q.where(getattr(Alert, k) == v)
        rows = db.scalars(q).all()
        db.expunge_all()
        return rows
    finally:
        db.close()


def outages_in_db(**filters):
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.modules.outages.models import Outage

    db = SessionLocal()
    try:
        q = select(Outage).order_by(Outage.id)
        for k, v in filters.items():
            q = q.where(getattr(Outage, k) == v)
        rows = db.scalars(q).all()
        db.expunge_all()
        return rows
    finally:
        db.close()


def make_alert(asset="DT-0001", category="overloading", severity="high", **kw):
    """Create an alert through the service layer (as the engine would) and return its id."""
    from app.core.db import SessionLocal
    from app.modules.alerts import service as svc

    db = SessionLocal()
    try:
        em = svc.Emitter()
        a, _ = svc.raise_alert(db, em, category=category, severity=severity, asset_id=asset, metric="loading_pct", value=105.0, threshold=100.0, unit="%", rule_code="LOAD_OVER", **kw)
        db.commit()
        em.flush()
        return a.id
    finally:
        db.close()


def set_raised_at(alert_id: int, when) -> None:
    from sqlalchemy import text

    from app.core.db import get_engine

    with get_engine().begin() as c:
        c.execute(text("UPDATE alerts SET raised_at=:w WHERE id=:i"), {"w": when, "i": alert_id})


def notifications_in_db(**filters):
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.modules.alerts.models import Notification

    db = SessionLocal()
    try:
        q = select(Notification).order_by(Notification.id)
        for k, v in filters.items():
            q = q.where(getattr(Notification, k) == v)
        rows = db.scalars(q).all()
        db.expunge_all()
        return rows
    finally:
        db.close()
