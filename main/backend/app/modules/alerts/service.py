"""Alert lifecycle service: dedupe/raise/clear, acknowledge/assign/resolve/close/reopen/comment/escalate, queries.

Concurrency model: callers own the DB session. `raise_alert()` / `clear_alert()` / lifecycle functions never commit by
themselves except where noted; they collect outgoing WebSocket / bus messages in an `Emitter`, and the caller flushes it
AFTER a successful commit (`em.flush()`), so subscribers never see uncommitted state.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.bus import bus
from app.core.deps import scope_unit_ids
from app.core.errors import ApiError, conflict, not_found, unprocessable
from app.core.principal import Principal
from app.core.ws_hub import hub
from app.models.assets import Asset
from app.models.base import utcnow
from app.models.security import User
from app.modules.alerts import catalog as cat
from app.modules.alerts.models import Alert, AlertComment, AlertEvent

log = logging.getLogger("discom.alerts")

LIVE = cat.OPEN_STATES


def iso(v: datetime | None) -> str | None:
    return v.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if isinstance(v, datetime) else None


def as_utc(v: datetime | None) -> datetime | None:
    if v is None:
        return None
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ asset context cache
@dataclass
class AssetCtx:
    asset_id: str
    asset_type: str
    name: str
    feeder_id: str | None
    substation_id: str | None
    org_unit_id: int | None
    parent_asset_id: str | None
    voltage_kv: float | None
    rated_kva: float | None
    rated_a: float | None
    rated_kw: float | None
    commissioned_on: Any = None


class AssetCache:
    """Thread-safe snapshot of the asset registry (id → context); refreshed every `ttl` seconds or on topology changes."""

    def __init__(self, ttl: float = 60.0) -> None:
        self.ttl = ttl
        self._d: dict[str, AssetCtx] = {}
        self._at = 0.0
        self._lock = threading.Lock()

    def invalidate(self) -> None:
        with self._lock:
            self._at = 0.0

    def _ensure(self, db: Session) -> dict[str, AssetCtx]:
        with self._lock:
            if self._d and time.monotonic() - self._at < self.ttl:
                return self._d
        rows = db.execute(select(Asset.asset_id, Asset.asset_type, Asset.name, Asset.feeder_id, Asset.substation_id, Asset.org_unit_id,
                                 Asset.parent_asset_id, Asset.voltage_kv, Asset.rated_kva, Asset.rated_a, Asset.rated_kw, Asset.commissioned_on)
                          .where(Asset.deleted_at.is_(None))).all()
        d = {r[0]: AssetCtx(*r) for r in rows}
        with self._lock:
            self._d, self._at = d, time.monotonic()
        return d

    def get(self, db: Session, asset_id: str) -> AssetCtx | None:
        d = self._ensure(db)
        c = d.get(asset_id)
        if c is None and time.monotonic() - self._at > 2.0:  # unknown id: maybe a brand-new asset → one forced refresh
            self.invalidate()
            c = self._ensure(db).get(asset_id)
        return c

    def values(self, db: Session) -> Iterable[AssetCtx]:
        return self._ensure(db).values()

    def snapshot(self) -> list[AssetCtx]:
        """Currently cached contexts without touching the database (empty before the first load)."""
        with self._lock:
            return list(self._d.values())


ASSETS = AssetCache()
_anc_cache: dict[int, tuple[float, list[int]]] = {}


def ancestors(db: Session, org_unit_id: int | None) -> list[int]:
    """org unit + all its ancestors (a user whose scope root is in this list may see the alert)."""
    if org_unit_id is None:
        return []
    hit = _anc_cache.get(org_unit_id)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    rows = db.execute(text("WITH RECURSIVE a(id, parent_id) AS (SELECT id, parent_id FROM org_units WHERE id=:i UNION ALL "
                           "SELECT o.id, o.parent_id FROM org_units o JOIN a ON o.id = a.parent_id) SELECT id FROM a"), {"i": org_unit_id}).scalars().all()
    ids = list(rows) or [org_unit_id]
    _anc_cache[org_unit_id] = (time.monotonic(), ids)
    return ids


def clear_caches() -> None:
    ASSETS.invalidate()
    _anc_cache.clear()


# ------------------------------------------------------------------ serialisation
LIFECYCLE_ORDER = {"open": 0, "acknowledged": 1, "assigned": 2, "resolved": 3, "closed": 4}


def alert_out(a: Alert, detail: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": a.id, "alert_no": f"ALR-{a.id:06d}", "category": a.category, "category_label": cat.category_label(a.category),
        "severity": a.severity, "peak_severity": a.peak_severity, "title": a.title, "message": a.message, "source": a.source,
        "data_class": a.data_class, "rule_code": a.rule_code,
        "asset": {"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.asset_name},
        "asset_id": a.asset_id, "asset_type": a.asset_type, "asset_name": a.asset_name, "feeder_id": a.feeder_id,
        "substation_id": a.substation_id, "org_unit_id": a.org_unit_id,
        "state": a.state, "condition_active": a.condition_active, "active": bool(a.condition_active and a.state in LIVE),
        "metric": a.metric, "value": a.value, "threshold": a.threshold, "unit": a.unit, "occurrences": a.occurrences,
        "raised_at": iso(a.raised_at), "first_seen_at": iso(a.first_seen_at), "last_seen_at": iso(a.last_seen_at),
        "acknowledged_at": iso(a.acknowledged_at), "acknowledged_by": a.acknowledged_by,
        "assigned_to": a.assigned_to, "assigned_by": a.assigned_by, "assigned_at": iso(a.assigned_at),
        "resolved_at": iso(a.resolved_at), "resolved_by": a.resolved_by, "resolution_note": a.resolution_note,
        "closed_at": iso(a.closed_at), "cleared_at": iso(a.cleared_at),
        "escalation_level": a.escalation_level, "escalated_at": iso(a.escalated_at), "reminders_sent": a.reminders_sent,
        "published_at": iso(a.published_at), "publish_status": a.publish_status, "external_ref": a.external_ref,
        "links": a.links or {}, "mitigation": a.mitigation or [],
    }
    if detail:
        d["evidence"] = a.evidence or {}
    return d


# ------------------------------------------------------------------ outgoing messages (after commit)
class Emitter:
    """Collects WebSocket + bus messages; `flush()` after commit."""

    def __init__(self) -> None:
        self.items: list[tuple[str, dict, list[int]]] = []
        self.callbacks: list = []  # zero-arg callables run after commit (notification delivery, outward publication)

    def add(self, db: Session, kind: str, a: Alert) -> None:
        d = alert_out(a)
        d["event"] = kind
        self.items.append((kind, d, ancestors(db, a.org_unit_id)))

    def flush(self) -> int:
        n = 0
        for kind, d, anc in self.items:
            try:
                hub.publish("alerts", {"type": kind, "alert": d, "_ancestors": anc})
                bus.publish("alert.raised" if kind == "alert_new" else "alert.updated", d)
                n += 1
            except Exception:  # noqa: BLE001
                log.exception("alert emit failed (%s)", kind)
        self.items.clear()
        cbs, self.callbacks = self.callbacks, []
        for cb in cbs:
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.exception("post-commit callback failed")
        return n


def ws_filter(principal: Principal, payload: dict) -> bool:
    """Audience filter installed on the `alerts` (and `events`) hub channels."""
    uids = payload.get("_user_ids")
    if uids is not None:
        return principal.id in uids
    if principal.scope_unit_id is None:
        return True
    anc = payload.get("_ancestors")
    if not anc:  # system-level alert (no org unit) → visible to unscoped users only
        return False
    return principal.scope_unit_id in anc


# ------------------------------------------------------------------ events / audit helpers
def add_event(db: Session, alert_id: int, actor: str | None, action: str, detail: dict | None = None, ts: datetime | None = None) -> None:
    db.add(AlertEvent(alert_id=alert_id, ts=ts or utcnow(), actor=actor, action=action, detail=audit.jsonable(detail) if detail else None))


def _sys(actor: Principal | str | None) -> str:
    return actor.username if isinstance(actor, Principal) else (actor or "system")


# ------------------------------------------------------------------ raise / clear (engine side)
def raise_alert(db: Session, em: Emitter, *, category: str, severity: str, asset_id: str, source: str = "rule", data_class: str = "measured",
                rule_code: str | None = None, metric: str | None = None, value: float | None = None, threshold: float | None = None,
                unit: str | None = None, evidence: dict | None = None, mitigation: list[str] | None = None, title: str | None = None,
                message: str | None = None, extra: str | None = None, external_ref: str | None = None, now: datetime | None = None,
                actor: str = "system", ctx: AssetCtx | None = None, force_write: bool = False) -> tuple[Alert, str]:
    """Create an alert or update the existing one for (asset, category). Returns (alert, action) where action is
    created | updated | recurred | unchanged | suppressed."""
    now = now or utcnow()
    ctx = ctx or ASSETS.get(db, asset_id)
    if severity not in cat.SEV_RANK:
        raise ValueError(f"invalid severity {severity!r}")
    key = f"{asset_id}|{category}"
    window = float(ss.get_setting("alerts.dedupe_window_s", 300) or 0)
    min_interval = float(ss.get_setting("alerts.update_min_interval_s", 30) or 0)
    existing = db.scalar(select(Alert).where(Alert.dedupe_key == key, Alert.state.in_(LIVE)).order_by(Alert.id.desc()).limit(1))

    if existing is None:
        rec = db.scalar(select(Alert).where(Alert.dedupe_key == key, Alert.state == "resolved", Alert.condition_active.is_(True),
                                            Alert.resolved_at >= now - timedelta(seconds=window)).order_by(Alert.id.desc()).limit(1))
        if rec is not None:  # operator resolved it a moment ago and the condition still holds → don't spam a new alert
            rec.last_seen_at = now
            return rec, "suppressed"
        name = ctx.name if ctx else asset_id
        t, m = cat.describe(category, name, asset_id, value, threshold, unit, extra)
        a = Alert(
            dedupe_key=key, category=category, severity=severity, peak_severity=severity, title=title or t, message=message or m, source=source,
            data_class=data_class, rule_code=rule_code, asset_id=asset_id, asset_type=ctx.asset_type if ctx else None, asset_name=name,
            feeder_id=(ctx.feeder_id or (asset_id if ctx.asset_type == "feeder" else None)) if ctx else None,
            substation_id=(ctx.substation_id or (asset_id if ctx.asset_type == "substation" else None)) if ctx else None,
            org_unit_id=ctx.org_unit_id if ctx else None, state="open", condition_active=True, metric=metric, value=value, threshold=threshold,
            unit=unit, evidence=audit.jsonable(evidence) if evidence else None, mitigation=mitigation or cat.CATEGORIES.get(category, {}).get("mitigation"),
            links=cat.build_links(asset_id, ctx.feeder_id if ctx else None, ctx.substation_id if ctx else None), raised_at=now, first_seen_at=now,
            last_seen_at=now, external_ref=external_ref,
        )
        db.add(a)
        db.flush()
        add_event(db, a.id, actor, "raised", {"severity": severity, "value": value, "threshold": threshold, "source": source, "rule": rule_code}, now)
        audit.record(db, actor, "alert.raise", "alert", a.id, after={"category": category, "severity": severity, "asset_id": asset_id, "value": value, "source": source})
        em.add(db, "alert_new", a)
        _after_raise(db, em, a, "created")
        return a, "created"

    # ---- existing alert
    action = "unchanged"
    sev_changed = rank_diff(existing.severity, severity)
    if not existing.condition_active:  # cleared earlier, condition is back
        existing.condition_active = True
        existing.cleared_at = None
        existing.occurrences += 1
        add_event(db, existing.id, actor, "recurred", {"occurrences": existing.occurrences, "value": value}, now)
        audit.record(db, actor, "alert.recur", "alert", existing.id, after={"occurrences": existing.occurrences})
        action = "recurred"
    age = (now - as_utc(existing.last_seen_at)).total_seconds() if existing.last_seen_at else 1e9
    if sev_changed or action == "recurred" or force_write or age >= min_interval:
        if sev_changed:
            add_event(db, existing.id, actor, "severity_changed", {"from": existing.severity, "to": severity, "value": value}, now)
            existing.severity = severity
            existing.peak_severity = severity if cat.rank(severity) > cat.rank(existing.peak_severity) else existing.peak_severity
            action = "updated" if action == "unchanged" else action
        existing.value, existing.threshold = value, threshold
        if evidence is not None:
            existing.evidence = audit.jsonable(evidence)
        existing.last_seen_at = now
        if action == "unchanged":
            action = "updated"
        em.add(db, "alert_update", existing)
        if sev_changed > 0 or action == "recurred":
            _after_raise(db, em, existing, action)
    return existing, action


def rank_diff(old: str, new: str) -> int:
    return cat.rank(new) - cat.rank(old)


def _after_raise(db: Session, em: Emitter, a: Alert, action: str) -> None:
    """Delivery records + outward publication. Failures here must never break alert creation."""
    try:
        from app.modules.alerts import notifications as nt  # lazy: notifications imports this module

        nt.on_raise(db, em, a, action)
    except Exception:  # noqa: BLE001
        log.exception("notification fan-out failed for alert %s", a.id)


def clear_alert(db: Session, em: Emitter, a: Alert, *, now: datetime | None = None, reason: str = "condition ended", actor: str = "system") -> Alert:
    if not a.condition_active:
        return a
    now = now or utcnow()
    a.condition_active = False
    a.cleared_at = now
    if a.state == "resolved":
        a.state, a.closed_at = "closed", now
    add_event(db, a.id, actor, "cleared", {"reason": reason}, now)
    audit.record(db, actor, "alert.clear", "alert", a.id, after={"reason": reason, "state": a.state})
    em.add(db, "alert_cleared", a)
    return a


def active_alert(db: Session, asset_id: str, category: str) -> Alert | None:
    return db.scalar(select(Alert).where(Alert.dedupe_key == f"{asset_id}|{category}", Alert.state.in_(LIVE), Alert.condition_active.is_(True)).limit(1))


# ------------------------------------------------------------------ user-side lifecycle
def _scope_cond(db: Session, user: Principal):
    sc = scope_unit_ids(db, user)
    return None if sc is None else Alert.org_unit_id.in_(sc)


def get_alert(db: Session, user: Principal | None, alert_id: int, lock: bool = False) -> Alert:
    q = select(Alert).where(Alert.id == alert_id)
    if lock:
        q = q.with_for_update()
    a = db.scalar(q)
    if a is None:
        raise not_found("Alert not found", "alert_not_found")
    if user is not None:
        sc = scope_unit_ids(db, user)
        if sc is not None and a.org_unit_id not in sc:
            raise not_found("Alert not found", "alert_not_found")  # do not reveal out-of-scope alerts
    return a


def _snap(a: Alert) -> dict:
    return {"state": a.state, "assigned_to": a.assigned_to, "acknowledged_by": a.acknowledged_by, "severity": a.severity, "escalation_level": a.escalation_level}


def _finish(db: Session, em: Emitter, a: Alert) -> dict:
    em.add(db, "alert_update", a)
    db.commit()
    em.flush()
    return alert_out(a, detail=True)


def acknowledge(db: Session, user: Principal, alert_id: int, note: str | None = None) -> dict:
    a = get_alert(db, user, alert_id, lock=True)
    if a.state != "open":
        raise conflict(f"Alert is already {a.state}", "invalid_transition", {"state": a.state})
    before, now = _snap(a), utcnow()
    a.state, a.acknowledged_at, a.acknowledged_by = "acknowledged", now, user.username
    add_event(db, a.id, user.username, "acknowledged", {"note": note}, now)
    audit.record(db, user, "alert.acknowledge", "alert", a.id, before, _snap(a), detail={"note": note})
    return _finish(db, Emitter(), a)


def assign(db: Session, user: Principal, alert_id: int, assignee: str, note: str | None = None) -> dict:
    target = db.scalar(select(User).where(User.username == assignee, User.is_active.is_(True)))
    if target is None:
        raise unprocessable(f"Unknown or inactive user '{assignee}'", "unknown_assignee")
    em = Emitter()
    a = get_alert(db, user, alert_id, lock=True)
    if a.state in ("resolved", "closed"):
        raise conflict(f"Alert is {a.state}; reopen it first", "invalid_transition", {"state": a.state})
    before, now = _snap(a), utcnow()
    if a.acknowledged_at is None:  # assigning implies acknowledgement by the assigner
        a.acknowledged_at, a.acknowledged_by = now, user.username
    a.state, a.assigned_to, a.assigned_by, a.assigned_at = "assigned", target.username, user.username, now
    add_event(db, a.id, user.username, "assigned", {"assignee": target.username, "note": note}, now)
    audit.record(db, user, "alert.assign", "alert", a.id, before, _snap(a), detail={"note": note})
    try:
        from app.modules.alerts import notifications as nt

        nt.notify_assignment(db, em, a, target, user.username, note)
    except Exception:  # noqa: BLE001
        log.exception("assignment notification failed")
    return _finish(db, em, a)


def resolve(db: Session, user: Principal, alert_id: int, note: str) -> dict:
    if not note or len(note.strip()) < 3:
        raise unprocessable("A resolution note (≥ 3 characters) is required", "resolution_note_required")
    a = get_alert(db, user, alert_id, lock=True)
    if a.state in ("resolved", "closed"):
        raise conflict(f"Alert is already {a.state}", "invalid_transition", {"state": a.state})
    before, now = _snap(a), utcnow()
    if a.acknowledged_at is None:
        a.acknowledged_at, a.acknowledged_by = now, user.username
    a.state, a.resolved_at, a.resolved_by, a.resolution_note = "resolved", now, user.username, note.strip()
    add_event(db, a.id, user.username, "resolved", {"note": note}, now)
    audit.record(db, user, "alert.resolve", "alert", a.id, before, _snap(a), detail={"note": note})
    return _finish(db, Emitter(), a)


def close(db: Session, user: Principal, alert_id: int, note: str | None = None) -> dict:
    a = get_alert(db, user, alert_id, lock=True)
    if a.state == "closed":
        raise conflict("Alert is already closed", "invalid_transition", {"state": a.state})
    if a.state != "resolved" and a.condition_active:
        raise conflict("Only resolved alerts (or alerts whose condition has cleared) can be closed", "invalid_transition", {"state": a.state})
    before, now = _snap(a), utcnow()
    a.state, a.closed_at = "closed", now
    add_event(db, a.id, user.username, "closed", {"note": note}, now)
    audit.record(db, user, "alert.close", "alert", a.id, before, _snap(a), detail={"note": note})
    return _finish(db, Emitter(), a)


def reopen(db: Session, user: Principal, alert_id: int, note: str | None = None) -> dict:
    a = get_alert(db, user, alert_id, lock=True)
    if a.state not in ("resolved", "closed"):
        raise conflict(f"Alert is {a.state}; only resolved/closed alerts can be reopened", "invalid_transition", {"state": a.state})
    before, now = _snap(a), utcnow()
    a.state, a.resolved_at, a.closed_at, a.last_reminder_at, a.reminders_sent = "open", None, None, None, 0
    a.acknowledged_at, a.acknowledged_by = None, None
    a.raised_at = now  # escalation timers restart
    add_event(db, a.id, user.username, "reopened", {"note": note}, now)
    audit.record(db, user, "alert.reopen", "alert", a.id, before, _snap(a), detail={"note": note})
    return _finish(db, Emitter(), a)


def add_comment(db: Session, user: Principal, alert_id: int, body: str) -> dict:
    body = (body or "").strip()
    if not body:
        raise unprocessable("Comment text is required", "empty_comment")
    a = get_alert(db, user, alert_id)
    c = AlertComment(alert_id=a.id, author=user.username, body=body, ts=utcnow())
    db.add(c)
    add_event(db, a.id, user.username, "comment", {"length": len(body)})
    audit.record(db, user, "alert.comment", "alert", a.id, detail={"length": len(body)})
    db.commit()
    return {"id": c.id, "alert_id": a.id, "author": c.author, "body": c.body, "ts": iso(c.ts)}


def escalate_manual(db: Session, user: Principal, alert_id: int, note: str | None = None) -> dict:
    a = get_alert(db, user, alert_id, lock=True)
    if a.state in ("resolved", "closed"):
        raise conflict(f"Alert is {a.state}", "invalid_transition", {"state": a.state})
    before, now = _snap(a), utcnow()
    a.escalation_level += 1
    a.escalated_at = now
    add_event(db, a.id, user.username, "escalated", {"level": a.escalation_level, "manual": True, "note": note}, now)
    audit.record(db, user, "alert.escalate", "alert", a.id, before, _snap(a), detail={"note": note, "manual": True})
    em = Emitter()
    try:
        from app.modules.alerts import notifications as nt

        nt.notify_escalation(db, em, a, manual_by=user.username, note=note)
    except Exception:  # noqa: BLE001
        log.exception("manual escalation notification failed")
    return _finish(db, em, a)


def bulk_acknowledge(db: Session, user: Principal, ids: list[int]) -> dict:
    done, skipped = [], []
    for i in ids[:500]:
        try:
            acknowledge(db, user, i)
            done.append(i)
        except ApiError as e:
            db.rollback()
            skipped.append({"id": i, "reason": e.code})
    return {"acknowledged": done, "skipped": skipped}


# ------------------------------------------------------------------ queries
def _csv(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


RANGE_SECONDS = {"15m": 900, "1h": 3600, "6h": 21600, "24h": 86400, "7d": 604800, "30d": 2592000, "90d": 7776000}


def resolve_window(rng: str | None, frm: datetime | None, to: datetime | None, default: str | None = None) -> tuple[datetime | None, datetime | None]:
    """Wall-clock window for alert/outage queries (alerts are stamped with platform time, not simulator time)."""
    now = utcnow()
    if frm is not None:
        return as_utc(frm), as_utc(to) or now
    rng = rng or default
    if not rng or rng == "all":
        return None, None
    if rng not in RANGE_SECONDS:
        raise unprocessable(f"range must be one of {sorted(RANGE_SECONDS)}, 'all', or provide from/to", "invalid_range")
    return now - timedelta(seconds=RANGE_SECONDS[rng]), as_utc(to) or now


def _filters(db: Session, user: Principal, *, severity=None, category=None, state=None, active=None, asset_id=None, feeder_id=None, substation_id=None,
             q=None, frm=None, to=None, assigned_to=None, source=None, unacknowledged=None):
    conds = []
    sc = _scope_cond(db, user)
    if sc is not None:
        conds.append(sc)
    for col, val in ((Alert.severity, severity), (Alert.category, category), (Alert.state, state), (Alert.source, source)):
        vals = _csv(val)
        if vals:
            conds.append(col.in_(vals))
    if active is True:
        conds.append(and_(Alert.condition_active.is_(True), Alert.state.in_(LIVE)))
    elif active is False:
        conds.append(or_(Alert.condition_active.is_(False), Alert.state.notin_(LIVE)))
    if unacknowledged:
        conds.append(Alert.state == "open")
    if asset_id:
        conds.append(Alert.asset_id == asset_id)
    if feeder_id:
        conds.append(Alert.feeder_id == feeder_id)
    if substation_id:
        conds.append(Alert.substation_id == substation_id)
    if assigned_to:
        conds.append(Alert.assigned_to == assigned_to)
    if q:
        like = f"%{q.strip()}%"
        conds.append(or_(Alert.title.ilike(like), Alert.asset_id.ilike(like), Alert.asset_name.ilike(like), Alert.message.ilike(like)))
    if frm is not None:
        conds.append(Alert.raised_at >= frm)
    if to is not None:
        conds.append(Alert.raised_at <= to)
    return conds


_SEV_CASE = case(*[(Alert.severity == s, r) for s, r in cat.SEV_RANK.items()], else_=0)
SORTS = {"raised_at": Alert.raised_at, "last_seen_at": Alert.last_seen_at, "severity": _SEV_CASE, "state": Alert.state, "category": Alert.category,
         "asset_id": Alert.asset_id, "id": Alert.id}


def list_alerts(db: Session, user: Principal, *, sort: str | None, offset: int, limit: int, **filters) -> tuple[list[dict], int]:
    conds = _filters(db, user, **filters)
    total = db.scalar(select(func.count()).select_from(Alert).where(*conds)) or 0
    field, desc = ("raised_at", True)
    if sort:
        desc = sort.startswith("-")
        field = sort.lstrip("-+")
        if field not in SORTS:
            raise unprocessable(f"sort must be one of {sorted(SORTS)}", "invalid_sort")
    col = SORTS[field]
    order = [col.desc() if desc else col.asc()]
    if field != "id":
        order.append(Alert.id.desc())
    rows = db.scalars(select(Alert).where(*conds).order_by(*order).offset(offset).limit(limit)).all()
    return [alert_out(a) for a in rows], total


def summary(db: Session, user: Principal, frm: datetime | None = None, to: datetime | None = None) -> dict[str, Any]:
    base = _filters(db, user)
    live = [*base, Alert.condition_active.is_(True), Alert.state.in_(LIVE)]

    def counts(col, conds):
        return {k: n for k, n in db.execute(select(col, func.count()).where(*conds).group_by(col)).all()}

    by_state = counts(Alert.state, base)
    unacked = db.scalar(select(func.count()).where(*live, Alert.state == "open")) or 0
    rng = [*base]
    if frm is not None:
        rng.append(Alert.raised_at >= frm)
    if to is not None:
        rng.append(Alert.raised_at <= to)
    oldest = db.scalar(select(func.min(Alert.raised_at)).where(*live, Alert.state == "open"))
    top = db.execute(select(Alert.asset_id, func.max(Alert.asset_name), func.count(), func.max(_SEV_CASE)).where(*live).group_by(Alert.asset_id)
                     .order_by(func.max(_SEV_CASE).desc(), func.count().desc()).limit(8)).all()
    inv = {v: k for k, v in cat.SEV_RANK.items()}
    sev = {s: 0 for s in reversed(cat.SEVERITIES)}
    sev.update(counts(Alert.severity, live))
    return {
        "as_of": iso(utcnow()), "data_class": "measured", "source": "alerts",
        "totals": {"all": sum(by_state.values()), "active": sum(sev.values()), "unacknowledged": unacked,
                   "critical_active": sev.get("critical", 0), "escalated_active": db.scalar(select(func.count()).where(*live, Alert.escalation_level > 0)) or 0,
                   "raised_in_range": db.scalar(select(func.count()).where(*rng)) or 0},
        "by_severity": sev, "by_category": counts(Alert.category, live), "by_state": by_state,
        "oldest_unacknowledged_min": round((utcnow() - as_utc(oldest)).total_seconds() / 60, 1) if oldest else None,
        "top_assets": [{"asset_id": a, "name": n, "active_alerts": c, "worst_severity": inv.get(r, "low")} for a, n, c, r in top],
    }


def timeline(db: Session, alert_id: int) -> list[dict]:
    return [{"id": e.id, "ts": iso(e.ts), "actor": e.actor, "action": e.action, "detail": e.detail}
            for e in db.scalars(select(AlertEvent).where(AlertEvent.alert_id == alert_id).order_by(AlertEvent.ts, AlertEvent.id))]


def comments(db: Session, alert_id: int) -> list[dict]:
    return [{"id": c.id, "author": c.author, "body": c.body, "ts": iso(c.ts)}
            for c in db.scalars(select(AlertComment).where(AlertComment.alert_id == alert_id).order_by(AlertComment.ts, AlertComment.id))]


def trend(db: Session, a: Alert, hours_before: float = 3.0, hours_after: float = 1.5) -> dict[str, Any] | None:
    """Measured trend of the metric behind the alert (telemetry series around the event) + the limits that apply."""
    from app.modules.telemetry import repository as repo

    field = cat.CATEGORIES.get(a.category, {}).get("trend") or a.metric
    if not field or field not in repo.VALUE_COLUMNS:
        return None
    ev = a.evidence or {}
    anchor = None
    for k in ("ts", "data_ts", "first_ts"):
        if ev.get(k):
            try:
                anchor = repo.parse_ts(ev[k])
                break
            except Exception:  # noqa: BLE001
                pass
    anchor = anchor or as_utc(a.raised_at)
    frm, to = anchor - timedelta(hours=hours_before), anchor + timedelta(hours=hours_after)
    s = repo.series(db, a.asset_id, [field], frm, to, bucket="auto")
    limits: list[dict] = []
    if a.rule_code:
        from app.modules.alerts.models import AlertRule
        from app.modules.alerts.rules import resolve_levels

        r = db.scalar(select(AlertRule).where(AlertRule.code == a.rule_code))
        if r is not None and r.metric == field:
            limits = resolve_levels(r.levels or [])
    return {"field": field, "unit": a.unit, "bucket": s["bucket"], "from": iso(frm), "to": iso(to), "points": [{"ts": iso(p["ts"]), "value": p[field]} for p in s["points"]],
            "limits": limits, "data_class": "measured", "source": "telemetry"}


def detail(db: Session, user: Principal, alert_id: int) -> dict[str, Any]:
    a = get_alert(db, user, alert_id)
    d = alert_out(a, detail=True)
    d.update(timeline=timeline(db, a.id), comments=comments(db, a.id), trend=trend(db, a))
    related = db.scalars(select(Alert).where(Alert.asset_id == a.asset_id, Alert.id != a.id, Alert.state.in_(LIVE)).order_by(Alert.id.desc()).limit(10)).all()
    d["related"] = [{"id": r.id, "category": r.category, "severity": r.severity, "title": r.title, "state": r.state} for r in related]
    return d
