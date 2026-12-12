"""Alerts REST API (all under /api/v1). RBAC per docs/05 §2, org-scope filtered, audited."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.db import get_db
from app.core.deps import PageParams, page_response, require, require_any
from app.core.errors import conflict, not_found, unprocessable
from app.core.principal import Principal
from app.models.security import User
from app.models.telemetry import VALUE_COLUMNS
from app.modules.alerts import analytics, notifications as nt, service as svc
from app.modules.alerts import catalog as cat
from app.modules.alerts.models import AlertRule
from app.modules.alerts.rules import ENGINE, evaluate_comm_failure, resolve_levels
from app.modules.alerts.schemas import (
    AssignBody, BulkAckBody, CommentBody, MarkReadBody, NoteBody, PrefBody, ResolveBody, RuleCreate, RuleUpdate,
)

router = APIRouter(prefix="/alerts", tags=["alerts"])

AssetTypes = {"substation", "feeder", "power_transformer", "distribution_transformer", "smart_meter", "solar_pv", "bess", "wind", "other_der", "capacitor_bank", "busbar"}


# ====================================================================== lists / summary / catalogue
@router.get("", summary="List alerts (filters, search, paging)")
def list_alerts(
    severity: Optional[str] = Query(None, description="csv: critical,high,medium,low"), category: Optional[str] = None, state: Optional[str] = Query(None, description="csv: open,acknowledged,assigned,resolved,closed"),
    active: Optional[bool] = Query(None, description="true = condition present and alert not resolved/closed"), unacknowledged: Optional[bool] = None,
    asset_id: Optional[str] = None, feeder_id: Optional[str] = None, substation_id: Optional[str] = None, assigned_to: Optional[str] = None, source: Optional[str] = None,
    q: Optional[str] = None, range: Optional[str] = Query(None, description="15m|1h|6h|24h|7d|30d|90d|all"), from_: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None,
    sort: Optional[str] = Query(None, description="[-]raised_at|last_seen_at|severity|state|category|asset_id"), p: PageParams = Depends(),
    db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read")),
):
    frm, to_ = svc.resolve_window(range, from_, to)
    items, total = svc.list_alerts(db, user, sort=sort, offset=p.offset, limit=p.page_size, severity=severity, category=category, state=state, active=active, unacknowledged=unacknowledged,
                                   asset_id=asset_id, feeder_id=feeder_id, substation_id=substation_id, assigned_to=assigned_to, source=source, q=q, frm=frm, to=to_)
    return {**page_response(items, total, p), "data_class": "measured", "source": "alerts"}


@router.get("/summary", summary="Counts by severity/category/state for dashboards")
def summary(range: Optional[str] = "24h", from_: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, db: Session = Depends(get_db),
            user: Principal = Depends(require("alerts:read"))):
    frm, to_ = svc.resolve_window(range, from_, to, "24h")
    return svc.summary(db, user, frm, to_)


@router.get("/categories", summary="Alert categories, severities and rule catalogue")
def categories(user: Principal = Depends(require("alerts:read"))):
    return {"severities": list(reversed(cat.SEVERITIES)), "states": list(cat.ALL_STATES), "colors": ss.COLORS,
            "categories": [{"code": k, "label": v["label"], "delivery": v["delivery"], "mitigation": v["mitigation"], "trend_field": v["trend"]} for k, v in cat.CATEGORIES.items()]}


@router.get("/assignees", summary="Users who can be assigned an alert")
def assignees(db: Session = Depends(get_db), user: Principal = Depends(require_any("alerts:assign", "alerts:ack"))):
    out = []
    for u in db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.username)):
        if nt._has_perm(u, "alerts:ack"):
            out.append({"username": u.username, "full_name": u.full_name, "roles": sorted(r.name for r in u.roles)})
    return {"items": out}


@router.post("/bulk-ack", summary="Acknowledge several alerts")
def bulk_ack(body: BulkAckBody, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:ack"))):
    return svc.bulk_acknowledge(db, user, body.ids)


# ====================================================================== notifications (static paths before /{id})
@router.get("/notifications", summary="My in-app notifications")
def my_notifications(unread: bool = False, p: PageParams = Depends(), db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read"))):
    items, total = nt.list_notifications(db, user, unread, p.offset, p.page_size)
    return page_response(items, total, p)


@router.post("/notifications/read", summary="Mark notifications read (all when ids omitted)")
def read_notifications(body: MarkReadBody, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read"))):
    return {"marked": nt.mark_read(db, user, body.ids)}


@router.get("/notification-prefs", summary="My notification channel preferences")
def get_prefs(db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read"))):
    return {**nt.get_pref(db, user.id), "constraints": {"critical_alerts_always_in_app": True, "escalations_always_email_sms": True},
            "adapters": {"email": "smtp" if __import__("os").environ.get("SMTP_HOST") else "log-sink", "sms": "webhook" if __import__("os").environ.get("SMS_WEBHOOK_URL") else "log-sink"}}


@router.put("/notification-prefs", summary="Update my notification preferences (within admin constraints)")
def put_prefs(body: PrefBody, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read"))):
    return nt.set_pref(db, user, body.model_dump(exclude_none=True))


# ====================================================================== engine
@router.get("/engine/status", summary="Rule-engine / worker status")
def engine_status(db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read"))):
    from app.modules.alerts import workers

    return {"engine": {**ENGINE.stats, "rules_loaded": len(ENGINE.specs), "tracked_assets": len(ENGINE.state), "active_alerts_tracked": len(ENGINE.active_keys),
                       "watermark": svc.iso(ENGINE.watermark), "enabled": bool(ss.get_setting("alerts.engine.enabled", True))},
            "workers": workers.status(), "analytics_enabled": bool(ss.get_setting("alerts.analytics.enabled", True))}


@router.post("/engine/run", summary="Run analytics evaluators / communication check now")
def engine_run(rule: Optional[str] = Query(None, description="rule code (e.g. PRED_OVERLOAD); omit = all analytics rules + COMM_FAIL"), db: Session = Depends(get_db),
               user: Principal = Depends(require("alerts:configure"))):
    ENGINE.reload(db)
    out: dict[str, Any] = {}
    if rule in (None, "COMM_FAIL"):
        out["COMM_FAIL"] = evaluate_comm_failure(db)
    if rule is None:
        out.update(analytics.run_all(db))
    elif rule != "COMM_FAIL":
        if rule not in analytics.EVALUATORS:
            raise not_found(f"No evaluator for rule '{rule}'", "rule_not_found", {"available": ["COMM_FAIL", *analytics.EVALUATORS]})
        out[rule] = analytics.run_rule(db, rule)
    audit.record(db, user, "alert_engine.run", "alert_engine", rule or "all", detail=out)
    db.commit()
    return {"ran": out}


# ====================================================================== rules
def rule_out(r: AlertRule) -> dict[str, Any]:
    return {"id": r.id, "code": r.code, "name": r.name, "category": r.category, "category_label": cat.category_label(r.category), "kind": r.kind, "description": r.description,
            "enabled": r.enabled, "applies_to": r.applies_to or [], "metric": r.metric, "unit": r.unit, "levels": r.levels or [], "resolved_levels": resolve_levels(r.levels or []),
            "guards": r.guards or {}, "for_samples": r.for_samples, "for_seconds": r.for_seconds, "clear_samples": r.clear_samples, "clear_margin": r.clear_margin,
            "params": r.params or {}, "is_builtin": r.is_builtin, "updated_by": r.updated_by, "updated_at": svc.iso(r.updated_at)}


def _rule(db: Session, rid: int) -> AlertRule:
    r = db.get(AlertRule, rid)
    if r is None:
        raise not_found("Rule not found", "rule_not_found")
    return r


@router.get("/rules", summary="Alert rules (thresholds resolved against live settings)")
def list_rules(db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read"))):
    return {"items": [rule_out(r) for r in db.scalars(select(AlertRule).order_by(AlertRule.id))]}


@router.get("/rules/{rule_id:int}")
def get_rule(rule_id: int, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read"))):
    return rule_out(_rule(db, rule_id))


def _check_levels(levels, metric: str | None) -> list[dict]:
    out = []
    for lv in levels:
        d = lv.model_dump() if hasattr(lv, "model_dump") else dict(lv)
        if d.get("value") is None and not d.get("setting"):
            raise unprocessable("Each level needs a numeric value or a settings key", "invalid_levels")
        if d.get("setting") and ss.get_setting(d["setting"]) is None:
            raise unprocessable(f"Unknown setting '{d['setting']}'", "invalid_levels", {"setting": d["setting"]})
        out.append({k: v for k, v in d.items() if v is not None})
    return out


@router.put("/rules/{rule_id:int}", summary="Edit a rule (thresholds, persistence, hysteresis, scope, enable/disable)")
def update_rule(rule_id: int, body: RuleUpdate, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:configure"))):
    r = _rule(db, rule_id)
    before = rule_out(r)
    data = body.model_dump(exclude_none=True)
    if "applies_to" in data:
        bad = [t for t in data["applies_to"] if t not in AssetTypes]
        if bad:
            raise unprocessable(f"Unknown asset type(s): {bad}", "invalid_applies_to", {"allowed": sorted(AssetTypes)})
    if "levels" in data:
        data["levels"] = _check_levels(body.levels or [], r.metric)
    for k, v in data.items():
        setattr(r, k, v)
    r.updated_by = user.username
    audit.record(db, user, "alert_rule.update", "alert_rule", r.code, before, {k: v for k, v in data.items()})
    db.commit()
    ENGINE.reload(db)
    return rule_out(r)


@router.post("/rules/{rule_id:int}/reset", summary="Restore a built-in rule to its seeded defaults")
def reset_rule(rule_id: int, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:configure"))):
    r = _rule(db, rule_id)
    if not r.is_builtin or not r.defaults:
        raise conflict("Only built-in rules can be reset", "not_builtin")
    before = rule_out(r)
    for k, v in r.defaults.items():
        if k == "enabled":
            r.enabled = bool(v) if v is not None else True
        elif v is not None or k in ("guards", "params"):
            setattr(r, k, v)
    r.updated_by = user.username
    audit.record(db, user, "alert_rule.reset", "alert_rule", r.code, before, None)
    db.commit()
    ENGINE.reload(db)
    return rule_out(r)


@router.post("/rules", status_code=201, summary="Create a custom threshold rule")
def create_rule(body: RuleCreate, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:configure"))):
    if db.scalar(select(AlertRule.id).where(AlertRule.code == body.code)):
        raise conflict(f"Rule code '{body.code}' already exists", "duplicate_rule")
    if body.category not in cat.CATEGORIES:
        raise unprocessable(f"Unknown category '{body.category}'", "invalid_category", {"allowed": sorted(cat.CATEGORIES)})
    if body.metric not in VALUE_COLUMNS and body.metric != "i_unbalance_pct":
        raise unprocessable(f"Unknown telemetry metric '{body.metric}'", "invalid_metric", {"allowed": list(VALUE_COLUMNS)})
    bad = [t for t in body.applies_to if t not in AssetTypes]
    if bad:
        raise unprocessable(f"Unknown asset type(s): {bad}", "invalid_applies_to", {"allowed": sorted(AssetTypes)})
    r = AlertRule(code=body.code, name=body.name, category=body.category, kind="threshold", description=body.description, enabled=body.enabled, applies_to=body.applies_to,
                  metric=body.metric, unit=body.unit, levels=_check_levels(body.levels, body.metric), guards=body.guards, for_samples=body.for_samples, for_seconds=body.for_seconds,
                  clear_samples=body.clear_samples, clear_margin=body.clear_margin, params={}, is_builtin=False, updated_by=user.username)
    db.add(r)
    db.flush()
    audit.record(db, user, "alert_rule.create", "alert_rule", r.code, after=rule_out(r))
    db.commit()
    ENGINE.reload(db)
    return rule_out(r)


@router.delete("/rules/{rule_id:int}", status_code=204, summary="Delete a custom rule")
def delete_rule(rule_id: int, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:configure"))):
    r = _rule(db, rule_id)
    if r.is_builtin:
        raise conflict("Built-in rules cannot be deleted (disable them instead)", "builtin_rule")
    audit.record(db, user, "alert_rule.delete", "alert_rule", r.code, before=rule_out(r))
    db.delete(r)
    db.commit()
    ENGINE.reload(db)


# ====================================================================== single alert
@router.get("/{alert_id:int}", summary="Alert detail: evidence, timeline, comments, measured trend + limits")
def alert_detail(alert_id: int, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:read"))):
    return svc.detail(db, user, alert_id)


@router.post("/{alert_id:int}/ack")
def ack(alert_id: int, body: NoteBody = NoteBody(), db: Session = Depends(get_db), user: Principal = Depends(require("alerts:ack"))):
    return svc.acknowledge(db, user, alert_id, body.note)


@router.post("/{alert_id:int}/assign")
def assign(alert_id: int, body: AssignBody, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:assign"))):
    return svc.assign(db, user, alert_id, body.assignee, body.note)


@router.post("/{alert_id:int}/resolve")
def resolve(alert_id: int, body: ResolveBody, db: Session = Depends(get_db), user: Principal = Depends(require("alerts:resolve"))):
    return svc.resolve(db, user, alert_id, body.note)


@router.post("/{alert_id:int}/close")
def close(alert_id: int, body: NoteBody = NoteBody(), db: Session = Depends(get_db), user: Principal = Depends(require("alerts:resolve"))):
    return svc.close(db, user, alert_id, body.note)


@router.post("/{alert_id:int}/reopen")
def reopen(alert_id: int, body: NoteBody = NoteBody(), db: Session = Depends(get_db), user: Principal = Depends(require("alerts:resolve"))):
    return svc.reopen(db, user, alert_id, body.note)


@router.post("/{alert_id:int}/escalate", summary="Manually escalate to management")
def escalate(alert_id: int, body: NoteBody = NoteBody(), db: Session = Depends(get_db), user: Principal = Depends(require("alerts:assign"))):
    return svc.escalate_manual(db, user, alert_id, body.note)


@router.post("/{alert_id:int}/comments", status_code=201)
def comment(alert_id: int, body: CommentBody, db: Session = Depends(get_db), user: Principal = Depends(require_any("alerts:ack", "alerts:assign", "alerts:resolve"))):
    return svc.add_comment(db, user, alert_id, body.body)
