"""Notification delivery, reminders and escalation (RFP: Alerts & Notifications §B).

* Recipients are resolved by permission (`alerts:ack` responders) + org-unit scope + per-user preferences; escalation targets
  the roles in `alerts.escalation_roles` (management).
* Channels are pluggable adapters: in-app (WebSocket frame, always available), e-mail (SMTP when `SMTP_HOST` is set, else a
  persisted log record), SMS (webhook when `SMS_WEBHOOK_URL` is set, else log record). Nothing here is required to start.
* Every delivery is a `notifications` row (status pending → sent | logged | failed) and is audit-logged.
* Network I/O happens AFTER the alert transaction commits (Emitter callbacks), on the caller's worker thread.
"""
from __future__ import annotations

import logging
import os
import smtplib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.db import session_scope
from app.core.principal import Principal
from app.core.ws_hub import hub
from app.models.base import utcnow
from app.models.security import User
from app.modules.alerts import catalog as cat
from app.modules.alerts import service as svc
from app.modules.alerts.models import Alert, Notification, NotificationPref

log = logging.getLogger("discom.alerts.notify")

SYNC = False  # tests set True to run outward publication inline
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="alert-publish")
OUTAGE_CATEGORIES = {"feeder_outage", "supply_loss", "transformer_failure"}
DEFAULT_PREF = {"inapp": True, "email": True, "sms": False, "min_severity": "medium"}


def _run(fn: Callable[[], Any]) -> None:
    if SYNC:
        fn()
    else:
        _pool.submit(_safe, fn)


def _safe(fn: Callable[[], Any]) -> None:
    try:
        fn()
    except Exception:  # noqa: BLE001
        log.exception("background notification task failed")


# ------------------------------------------------------------------ recipients
def _has_perm(u: User, perm: str) -> bool:
    return any(p.name == perm for r in u.roles for p in r.permissions)


def _in_scope(db: Session, u: User, org_unit_id: int | None) -> bool:
    if u.scope_org_unit_id is None:
        return True
    return u.scope_org_unit_id in svc.ancestors(db, org_unit_id)


def get_pref(db: Session, user_id: int) -> dict[str, Any]:
    p = db.get(NotificationPref, user_id)
    return dict(DEFAULT_PREF) if p is None else {"inapp": p.inapp, "email": p.email, "sms": p.sms, "min_severity": p.min_severity}


def responders(db: Session, a: Alert) -> list[User]:
    users = db.scalars(select(User).where(User.is_active.is_(True))).all()
    return [u for u in users if _has_perm(u, "alerts:ack") and _in_scope(db, u, a.org_unit_id)]


def escalation_targets(db: Session, a: Alert) -> list[User]:
    roles = {r.strip() for r in str(ss.get_setting("alerts.escalation_roles", "discom_admin,management_viewer") or "").split(",") if r.strip()}
    users = db.scalars(select(User).where(User.is_active.is_(True))).all()
    return [u for u in users if any(r.name in roles for r in u.roles) and _in_scope(db, u, a.org_unit_id)]


# ------------------------------------------------------------------ adapters
class Adapter:
    channel = ""

    def send(self, n: Notification, user: User | None) -> tuple[str, str | None]:  # (status, error)
        raise NotImplementedError


class InAppAdapter(Adapter):
    channel = "inapp"

    def send(self, n, user):
        hub.publish("alerts", {"type": "notification", "notification": notification_out(n), "_user_ids": [n.user_id]})
        return "sent", None


class EmailAdapter(Adapter):
    channel = "email"

    def send(self, n, user):
        host = os.environ.get("SMTP_HOST")
        if not host or not n.recipient:
            log.info("[email:log-sink] to=%s subject=%s", n.recipient, n.subject)
            return "logged", None
        try:
            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = os.environ.get("SMTP_FROM", "alerts@discom.example"), n.recipient, n.subject or "Alert"
            msg.set_content(n.body or "")
            with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "25")), timeout=5) as s:
                if os.environ.get("SMTP_USER"):
                    s.starttls()
                    s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
                s.send_message(msg)
            return "sent", None
        except Exception as e:  # noqa: BLE001
            return "failed", str(e)[:500]


class SmsAdapter(Adapter):
    channel = "sms"

    def send(self, n, user):
        url = os.environ.get("SMS_WEBHOOK_URL")
        if not url:
            log.info("[sms:log-sink] to=%s text=%s", n.recipient, (n.subject or "")[:120])
            return "logged", None
        try:
            import httpx

            r = httpx.post(url, json={"to": n.recipient, "text": n.subject, "alert_id": n.alert_id}, timeout=5)
            return ("sent", None) if r.status_code < 300 else ("failed", f"HTTP {r.status_code}")
        except Exception as e:  # noqa: BLE001
            return "failed", str(e)[:500]


ADAPTERS: dict[str, Adapter] = {a.channel: a for a in (InAppAdapter(), EmailAdapter(), SmsAdapter())}


def notification_out(n: Notification) -> dict[str, Any]:
    return {"id": n.id, "alert_id": n.alert_id, "channel": n.channel, "kind": n.kind, "status": n.status, "subject": n.subject, "body": n.body,
            "created_at": svc.iso(n.created_at), "sent_at": svc.iso(n.sent_at), "read_at": svc.iso(n.read_at), "username": n.username, "meta": n.meta or {}}


# ------------------------------------------------------------------ creating + delivering
def _create(db: Session, a: Alert, u: User, channel: str, kind: str, subject: str, body: str, meta: dict | None = None) -> Notification:
    recipient = u.email if channel == "email" else (f"user:{u.username}" if channel == "sms" else u.username)
    n = Notification(alert_id=a.id, user_id=u.id, username=u.username, recipient=recipient, channel=channel, kind=kind, status="pending", subject=subject, body=body,
                     created_at=utcnow(), meta=meta)
    db.add(n)
    return n


def _deliver(ids: list[int]) -> None:
    """Send pending notifications (own session; runs after the alert transaction committed)."""
    if not ids:
        return
    with session_scope() as db:
        for n in db.scalars(select(Notification).where(Notification.id.in_(ids))):
            ad = ADAPTERS.get(n.channel)
            if ad is None:
                n.status, n.error = "failed", f"no adapter for {n.channel}"
                continue
            n.attempts += 1
            status, err = ad.send(n, None)
            n.status, n.error = status, err
            if status in ("sent", "logged"):
                n.sent_at = utcnow()
            audit.record(db, "system", "notification.deliver", "notification", n.id,
                         after={"channel": n.channel, "kind": n.kind, "status": status, "user": n.username, "alert_id": n.alert_id}, outcome="success" if status != "failed" else "failure")


def _queue(db: Session, em: svc.Emitter, rows: list[Notification]) -> None:
    if not rows:
        return
    db.flush()
    ids = [n.id for n in rows]
    em.callbacks.append(lambda: _deliver(ids))


def _body(a: Alert, lead: str) -> str:
    return (f"{lead}\n\n{a.title}\nSeverity: {a.severity.upper()}  ·  Category: {cat.category_label(a.category)}  ·  Asset: {a.asset_name or a.asset_id} ({a.asset_id})\n"
            f"{a.message or ''}\nRaised: {svc.iso(a.raised_at)}  ·  State: {a.state}  ·  Alert: ALR-{a.id:06d}")


def _channels_for(pref: dict, severity: str, category: str, kind: str) -> list[str]:
    ch: list[str] = []
    if pref["inapp"] or severity == "critical" or kind == "escalation":  # admin constraint: critical/escalations always reach the console
        ch.append("inapp")
    wants_multi = severity == "critical" or category in OUTAGE_CATEGORIES or kind in ("escalation", "reminder")
    if pref["email"] and wants_multi:
        ch.append("email")
    if pref["sms"] and (severity == "critical" or category in OUTAGE_CATEGORIES or kind == "escalation"):
        ch.append("sms")
    if kind == "escalation":  # RFP: escalation via e-mail/SMS regardless of preference
        for c in ("email", "sms"):
            if c not in ch:
                ch.append(c)
    return ch


def on_raise(db: Session, em: svc.Emitter, a: Alert, action: str) -> None:
    """Called by `raise_alert` for new alerts / severity increases / recurrences."""
    if action not in ("created", "recurred", "updated"):
        return
    if cat.rank(a.severity) >= cat.rank(str(ss.get_setting("alerts.notify_min_severity", "high"))):
        rows: list[Notification] = []
        for u in responders(db, a):
            pref = get_pref(db, u.id)
            if cat.rank(a.severity) < cat.rank(pref["min_severity"]):
                continue
            for ch in _channels_for(pref, a.severity, a.category, "new"):
                rows.append(_create(db, a, u, ch, "new", f"[{a.severity.upper()}] {a.title}", _body(a, "New alert raised"), {"action": action}))
        _queue(db, em, rows)
    if a.source != "scada" and bool(ss.get_setting("alerts.auto_publish_enabled", True)) \
            and cat.rank(a.severity) >= cat.rank(str(ss.get_setting("alerts.auto_publish_min_severity", "high"))):
        aid = a.id
        em.callbacks.append(lambda: _run(lambda: auto_publish(aid)))


def notify_assignment(db: Session, em: svc.Emitter, a: Alert, target: User, by: str, note: str | None) -> None:
    pref = get_pref(db, target.id)
    rows = [_create(db, a, target, "inapp", "assignment", f"Alert assigned to you: {a.title}", _body(a, f"{by} assigned this alert to you." + (f"\nNote: {note}" if note else "")))]
    if pref["email"]:
        rows.append(_create(db, a, target, "email", "assignment", f"Alert assigned to you: {a.title}", _body(a, f"{by} assigned this alert to you.")))
    _queue(db, em, rows)


def notify_escalation(db: Session, em: svc.Emitter, a: Alert, manual_by: str | None = None, note: str | None = None) -> int:
    rows = []
    lead = f"ESCALATION (level {a.escalation_level})" + (f" by {manual_by}" if manual_by else " — not acknowledged in time")
    for u in escalation_targets(db, a):
        pref = get_pref(db, u.id)
        for ch in _channels_for(pref, a.severity, a.category, "escalation"):
            rows.append(_create(db, a, u, ch, "escalation", f"ESCALATION [{a.severity.upper()}] {a.title}", _body(a, lead + (f"\nNote: {note}" if note else "")), {"level": a.escalation_level}))
    _queue(db, em, rows)
    return len(rows)


def run_escalation_cycle(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Reminders (default after 5 min, repeated up to `alerts.max_reminders`) and escalation of unacknowledged Critical/High alerts
    (default after 15 min). Time is injectable for tests."""
    now = now or utcnow()
    rem_s = float(ss.get_setting("alerts.reminder_after_min", 5)) * 60.0
    esc_s = float(ss.get_setting("alerts.escalate_after_min", 15)) * 60.0
    max_rem = int(ss.get_setting("alerts.max_reminders", 3))
    min_rem = cat.rank(str(ss.get_setting("alerts.reminder_min_severity", "medium")))
    min_esc = cat.rank(str(ss.get_setting("alerts.escalate_min_severity", "high")))
    em = svc.Emitter()
    reminders = escalations = 0
    for a in db.scalars(select(Alert).where(Alert.state == "open", Alert.condition_active.is_(True)).with_for_update(skip_locked=True)):
        age = (now - svc.as_utc(a.raised_at)).total_seconds()
        if cat.rank(a.severity) >= min_esc and a.escalation_level == 0 and age >= esc_s:
            a.escalation_level, a.escalated_at = 1, now
            svc.add_event(db, a.id, "system", "escalated", {"level": 1, "after_min": round(age / 60, 1)}, now)
            audit.record(db, "system", "alert.escalate", "alert", a.id, after={"level": 1, "age_min": round(age / 60, 1)})
            notify_escalation(db, em, a)
            em.add(db, "alert_update", a)
            escalations += 1
        elif cat.rank(a.severity) >= min_rem and a.reminders_sent < max_rem and age >= rem_s * (a.reminders_sent + 1):
            a.reminders_sent += 1
            a.last_reminder_at = now
            svc.add_event(db, a.id, "system", "reminder", {"n": a.reminders_sent, "age_min": round(age / 60, 1)}, now)
            rows = []
            for u in responders(db, a):
                pref = get_pref(db, u.id)
                if cat.rank(a.severity) < cat.rank(pref["min_severity"]):
                    continue
                for ch in _channels_for(pref, a.severity, a.category, "reminder"):
                    rows.append(_create(db, a, u, ch, "reminder", f"Reminder: unacknowledged alert — {a.title}", _body(a, f"Alert still unacknowledged after {round(age / 60)} min."),
                                        {"n": a.reminders_sent}))
            _queue(db, em, rows)
            audit.record(db, "system", "alert.reminder", "alert", a.id, after={"n": a.reminders_sent})
            em.add(db, "alert_update", a)
            reminders += 1
    db.commit()
    em.flush()
    return {"reminders": reminders, "escalations": escalations}


def housekeeping(db: Session, now: datetime | None = None) -> int:
    """Close alerts that cleared and were left untouched for `alerts.auto_close_cleared_h` hours (and old resolved ones)."""
    now = now or utcnow()
    hours = float(ss.get_setting("alerts.auto_close_cleared_h", 24) or 24)
    cutoff = now - timedelta(hours=hours)
    n = 0
    em = svc.Emitter()
    q = select(Alert).where(Alert.state != "closed", ((Alert.condition_active.is_(False)) & (Alert.cleared_at < cutoff)) | ((Alert.state == "resolved") & (Alert.resolved_at < cutoff)))
    for a in db.scalars(q):
        a.state, a.closed_at = "closed", now
        svc.add_event(db, a.id, "system", "closed", {"reason": "auto-closed (cleared/resolved and idle)"}, now)
        audit.record(db, "system", "alert.close", "alert", a.id, after={"reason": "auto"})
        em.add(db, "alert_update", a)
        n += 1
    db.commit()
    em.flush()
    return n


# ------------------------------------------------------------------ outward publication (Integration Hub)
def auto_publish(alert_id: int) -> str:
    """Publish an alert to external systems through the Integration Hub's publisher (guarded import)."""
    with session_scope() as db:
        a = db.get(Alert, alert_id)
        if a is None:
            return "missing"
        try:
            from app.modules.integration.publisher import publish_insight  # type: ignore
        except Exception:  # noqa: BLE001 — INTEG not present/ready
            a.publish_status = "unavailable"
            svc.add_event(db, a.id, "system", "publish_skipped", {"reason": "integration publisher not available"})
            return "unavailable"
        try:
            res = publish_insight(kind=cat.CATEGORIES.get(a.category, {}).get("publish_kind", "alert"), severity=a.severity, asset_id=a.asset_id, asset_type=a.asset_type,
                                  title=a.title, summary=a.message or a.title, recommendation={"actions": [{"type": "mitigation", "detail": m} for m in (a.mitigation or [])]},
                                  evidence=a.evidence or {}, data_class=a.data_class, generated_by="alerts.engine", correlation_id=f"alert:{a.id}")
            results = [r.as_dict() if hasattr(r, "as_dict") else r for r in (res if isinstance(res, (list, tuple)) else [res])]
            ok = [r for r in results if isinstance(r, dict) and r.get("status") == "acked"]
            status = "sent" if results and len(ok) == len(results) else ("partial" if ok else "failed")
            a.publish_status = status
            if ok:
                a.published_at = utcnow()
            svc.add_event(db, a.id, "system", "published" if ok else "publish_failed", {"targets": [
                {k: r.get(k) for k in ("target_system", "protocol", "status", "receipt_id", "verified", "latency_ms", "error")} for r in results if isinstance(r, dict)]})
            return status
        except Exception as e:  # noqa: BLE001
            a.publish_status = "failed"
            svc.add_event(db, a.id, "system", "publish_failed", {"error": str(e)[:300]})
            log.warning("publishing alert %s failed: %s", alert_id, e)
            return "failed"


# ------------------------------------------------------------------ user-facing helpers (API)
def list_notifications(db: Session, user: Principal, unread_only: bool, offset: int, limit: int) -> tuple[list[dict], int]:
    conds = [Notification.user_id == user.id, Notification.channel == "inapp"]
    if unread_only:
        conds.append(Notification.read_at.is_(None))
    total = db.scalar(select(func.count()).select_from(Notification).where(*conds)) or 0
    rows = db.scalars(select(Notification).where(*conds).order_by(Notification.created_at.desc(), Notification.id.desc()).offset(offset).limit(limit)).all()
    return [notification_out(n) for n in rows], total


def mark_read(db: Session, user: Principal, ids: list[int] | None) -> int:
    q = select(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None), Notification.channel == "inapp")
    if ids:
        q = q.where(Notification.id.in_(ids))
    n = 0
    for x in db.scalars(q):
        x.read_at = utcnow()
        n += 1
    db.commit()
    return n


def set_pref(db: Session, user: Principal, data: dict[str, Any]) -> dict[str, Any]:
    p = db.get(NotificationPref, user.id) or NotificationPref(user_id=user.id)
    for k in ("inapp", "email", "sms"):
        if k in data and data[k] is not None:
            setattr(p, k, bool(data[k]))
    if data.get("min_severity"):
        if data["min_severity"] not in cat.SEV_RANK:
            from app.core.errors import unprocessable

            raise unprocessable("min_severity must be low|medium|high|critical", "invalid_severity")
        p.min_severity = data["min_severity"]
    db.add(p)
    audit.record(db, user, "notification.prefs", "user", user.id, after=data)
    db.commit()
    return {**get_pref(db, user.id), "constraints": {"critical_alerts_always_in_app": True, "escalations_always_email_sms": True}}
