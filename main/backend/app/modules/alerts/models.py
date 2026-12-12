"""Alert & event management tables (docs/03 §4 — ALERTS stream).

alerts            one row per alert instance (deduplicated per asset+category while the condition persists)
alert_events      append-only timeline of an alert (raised, updated, acknowledged, escalated, published, ...)
alert_comments    operator comments
alert_rules       editable rule definitions (thresholds reference `app_settings` unless overridden)
notifications     delivery records (in-app / e-mail / SMS) — reminders, escalations, assignments, new critical alerts
notification_prefs per-user channel preferences (within admin constraints)
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(String(160), index=True)  # "<asset_id>|<category>"
    category: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str] = mapped_column(String(10), index=True)  # critical|high|medium|low (current)
    peak_severity: Mapped[str] = mapped_column(String(10), default="low")
    title: Mapped[str] = mapped_column(String(255))
    message: Mapped[Optional[str]] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16), default="rule", index=True)  # rule|analytics|scada|manual
    data_class: Mapped[str] = mapped_column(String(16), default="measured")  # measured|calculated|forecast|ai_inferred|simulator
    rule_code: Mapped[Optional[str]] = mapped_column(String(48), index=True)

    asset_id: Mapped[str] = mapped_column(String(64), index=True)
    asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    asset_name: Mapped[Optional[str]] = mapped_column(String(255))
    feeder_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    substation_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    org_unit_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)  # scoping + role-based delivery

    state: Mapped[str] = mapped_column(String(16), default="open", index=True)  # open|acknowledged|assigned|resolved|closed
    condition_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)  # False once the condition ended (cleared)

    metric: Mapped[Optional[str]] = mapped_column(String(32))
    value: Mapped[Optional[float]] = mapped_column(Float)
    threshold: Mapped[Optional[float]] = mapped_column(Float)
    unit: Mapped[Optional[str]] = mapped_column(String(16))
    evidence: Mapped[Optional[Any]] = mapped_column(JSONType)
    mitigation: Mapped[Optional[Any]] = mapped_column(JSONType)  # list[str]
    links: Mapped[Optional[Any]] = mapped_column(JSONType)  # {"asset": "/assets/..", "gis": .., "sld": .., "loadflow": ..}

    occurrences: Mapped[int] = mapped_column(Integer, default=1)  # 1 + number of recurrences after a clear
    raised_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    first_seen_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    acknowledged_by: Mapped[Optional[str]] = mapped_column(String(64))
    assigned_to: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    assigned_by: Mapped[Optional[str]] = mapped_column(String(64))
    assigned_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    resolved_by: Mapped[Optional[str]] = mapped_column(String(64))
    resolution_note: Mapped[Optional[str]] = mapped_column(Text)
    closed_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    cleared_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)

    escalation_level: Mapped[int] = mapped_column(Integer, default=0)
    escalated_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    last_reminder_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0)
    published_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    publish_status: Mapped[Optional[str]] = mapped_column(String(24))  # sent|failed|skipped|unavailable
    external_ref: Mapped[Optional[str]] = mapped_column(String(96), index=True)  # e.g. SCADA alarm id
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)

    __table_args__ = (
        Index("ix_alerts_key_state", "dedupe_key", "state"),
        Index("ix_alerts_active", "condition_active", "state", "severity"),
    )


class AlertEvent(Base):
    __tablename__ = "alert_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    actor: Mapped[Optional[str]] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(32))
    detail: Mapped[Optional[Any]] = mapped_column(JSONType)


class AlertComment(Base):
    __tablename__ = "alert_comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    author: Mapped[str] = mapped_column(String(64))
    body: Mapped[str] = mapped_column(Text)


class AlertRule(Base):
    __tablename__ = "alert_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    category: Mapped[str] = mapped_column(String(40), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="threshold")  # threshold|supply|stale|analytics
    description: Mapped[Optional[str]] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    applies_to: Mapped[Optional[Any]] = mapped_column(JSONType)  # list of asset types
    metric: Mapped[Optional[str]] = mapped_column(String(32))
    unit: Mapped[Optional[str]] = mapped_column(String(16))
    # [{"severity": "high", "op": "gt|ge|lt|le|abs_lt", "value": 1.1 | null, "setting": "threshold.voltage.warning_high" | null}]
    # `value` (explicit override) wins; otherwise the value is read live from app_settings[setting].
    levels: Mapped[Optional[Any]] = mapped_column(JSONType)
    guards: Mapped[Optional[Any]] = mapped_column(JSONType)  # {"value_min":..,"value_max":..,"min_abs_p_kw":..}
    for_samples: Mapped[int] = mapped_column(Integer, default=1)
    for_seconds: Mapped[int] = mapped_column(Integer, default=0)
    clear_samples: Mapped[int] = mapped_column(Integer, default=2)
    clear_margin: Mapped[float] = mapped_column(Float, default=0.0)
    params: Mapped[Optional[Any]] = mapped_column(JSONType)  # kind-specific (interval_s, thresholds, ...)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=True)
    defaults: Mapped[Optional[Any]] = mapped_column(JSONType)  # snapshot used by "reset to defaults"
    updated_by: Mapped[Optional[str]] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[Optional[int]] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64))
    recipient: Mapped[Optional[str]] = mapped_column(String(255))  # e-mail address / phone / username
    channel: Mapped[str] = mapped_column(String(8))  # inapp|email|sms
    kind: Mapped[str] = mapped_column(String(16))  # new|reminder|escalation|assignment
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending|sent|logged|failed
    subject: Mapped[Optional[str]] = mapped_column(String(255))
    body: Mapped[Optional[str]] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    read_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    meta: Mapped[Optional[Any]] = mapped_column(JSONType)


class NotificationPref(Base):
    __tablename__ = "notification_prefs"
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    inapp: Mapped[bool] = mapped_column(Boolean, default=True)
    email: Mapped[bool] = mapped_column(Boolean, default=True)
    sms: Mapped[bool] = mapped_column(Boolean, default=False)
    min_severity: Mapped[str] = mapped_column(String(10), default="medium")
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
