"""Integration Hub API (`/api/v1/integration/*`). Permissions: integration:read | integration:manage | integration:publish."""
from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import PageParams, require
from app.core.errors import ApiError, conflict, not_found, unprocessable
from app.core.principal import Principal
from app.modules.ingestion import backfill as bf
from app.modules.ingestion.pipeline import pipeline
from app.modules.ingestion.stats import stats
from app.modules.integration import csv_import, mapping as mp, publisher, service, sync
from app.modules.integration.connectors import sim as adapters
from app.modules.integration.models import (
    BillingRecord, ExternalAlarm, ExternalEvent, ExternalOutage, ExternalWorkOrder, IngestionSample, IntegrationConnector, IntegrationDeadLetter,
    IntegrationMapping, IntegrationMessage, IntegrationRoute, IntegrationRun, SYSTEMS,
)
from app.modules.integration.runtime import runtime
from app.modules.telemetry import repository as repo

router = APIRouter(prefix="/integration", tags=["integration"])
READ, MANAGE, PUBLISH = require("integration:read"), require("integration:manage"), require("integration:publish")


def _page(db: Session, q, model, out, page: PageParams, order=None) -> dict[str, Any]:
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(order if order is not None else desc(model.id)).offset((page.page - 1) * page.page_size).limit(page.page_size)).all()
    return {"items": [out(r) for r in rows], "total": total, "page": page.page, "page_size": page.page_size}


# ------------------------------------------------------------------ overview / stats
@router.get("/overview")
def get_overview(db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    return service.overview(db)


@router.get("/stats")
def get_stats(minutes: int = Query(30, ge=1, le=1440), db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    from datetime import datetime, timedelta, timezone

    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    rows = db.scalars(select(IngestionSample).where(IngestionSample.ts >= since).order_by(IngestionSample.ts)).all()
    return {"live": stats.snapshot(), "samples": [{"ts": r.ts, "received": r.received, "stored_rows": r.stored_rows, "failed": r.failed, "duplicates": r.duplicates,
                                                   "gaps": r.gaps, "queue_depth": r.queue_depth, "rate_per_s": r.rate_per_s, "api_p50_ms": r.api_p50_ms,
                                                   "api_p95_ms": r.api_p95_ms} for r in rows]}


# ------------------------------------------------------------------ connectors
class ConnectorIn(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{1,46}$")
    name: str
    system: str
    protocol: str = "rest"
    direction: str = "inbound"
    description: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class ConnectorUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    direction: str | None = None
    enabled: bool | None = None
    config: dict[str, Any] | None = None


def _get_connector(db: Session, key: str) -> IntegrationConnector:
    c = db.scalar(select(IntegrationConnector).where(IntegrationConnector.key == key))
    if c is None:
        raise not_found(f"Connector '{key}' not found", "connector_not_found")
    return c


@router.get("/connectors")
def list_connectors(db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    rows = db.scalars(select(IntegrationConnector).order_by(IntegrationConnector.id)).all()
    return {"items": [service.connector_out(r) for r in rows], "total": len(rows)}


@router.get("/connectors/{key}")
def get_connector(key: str, db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    c = _get_connector(db, key)
    runs = db.scalars(select(IntegrationRun).where(IntegrationRun.connector_key == key).order_by(desc(IntegrationRun.id)).limit(10)).all()
    return {**service.connector_out(c), "recent_runs": [_run_out(r) for r in runs]}


@router.post("/connectors", status_code=201)
def create_connector(body: ConnectorIn, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    if body.system not in SYSTEMS:
        raise unprocessable(f"system must be one of {SYSTEMS}", "invalid_system")
    if body.protocol not in ("rest", "mqtt", "ws", "csv"):
        raise unprocessable("protocol must be rest|mqtt|ws|csv", "invalid_protocol")
    if db.scalar(select(IntegrationConnector.id).where(IntegrationConnector.key == body.key)):
        raise conflict(f"Connector '{body.key}' already exists", "connector_exists")
    adapter = body.config.get("adapter")
    if adapter and adapter not in adapters.ADAPTERS and adapter not in ("generic", "csv"):
        raise unprocessable(f"unknown adapter '{adapter}' (known: {sorted(adapters.ADAPTERS)})", "unknown_adapter")
    c = IntegrationConnector(key=body.key, name=body.name, system=body.system, protocol=body.protocol, direction=body.direction, description=body.description,
                             config=body.config, enabled=body.enabled, builtin=False, status="never" if body.enabled else "disabled")
    db.add(c)
    audit.record(db, user, "integration.connector.create", "connector", body.key, after=body.model_dump())
    db.commit()
    return service.connector_out(c)


@router.put("/connectors/{key}")
def update_connector(key: str, body: ConnectorUpdate, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    c = _get_connector(db, key)
    before = service.connector_out(c)
    if body.name is not None:
        c.name = body.name
    if body.description is not None:
        c.description = body.description
    if body.direction is not None:
        c.direction = body.direction
    if body.config is not None:
        cfg = dict(c.config or {})
        for k, v in body.config.items():
            if v == "********":
                continue  # masked secret echoed back — keep the stored value
            cfg[k] = v
        c.config = cfg
    if body.enabled is not None:
        c.enabled = body.enabled
        c.status = "never" if body.enabled and c.status == "disabled" else ("disabled" if not body.enabled else c.status)
    audit.record(db, user, "integration.connector.update", "connector", key, before=before, after=body.model_dump(exclude_none=True))
    db.commit()
    runtime._last.pop(f"{key}:pull", None)  # noqa: SLF001 — re-evaluate schedules right away
    runtime._last.pop(f"{key}:sync", None)  # noqa: SLF001
    return service.connector_out(c)


@router.delete("/connectors/{key}", status_code=204)
def delete_connector(key: str, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> None:
    c = _get_connector(db, key)
    if c.builtin:
        raise conflict("Built-in connectors cannot be deleted (disable them instead)", "builtin_connector")
    audit.record(db, user, "integration.connector.delete", "connector", key, before=service.connector_out(c))
    db.delete(c)
    db.commit()


@router.post("/connectors/{key}/test")
def test_connector(key: str, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    c = _get_connector(db, key)
    db.expunge(c)
    try:
        conn = adapters.build(c)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": str(e)}
    try:
        res = conn.test_connection()
    finally:
        conn.close()
    from app.modules.integration.connectors.base import touch_connector

    touch_connector(key, ok=res["ok"], error=None if res["ok"] else res["detail"], latency_ms=res.get("latency_ms"), detail=res["detail"] if res["ok"] else None)
    audit.record_standalone(user, "integration.connector.test", "connector", key, outcome="success" if res["ok"] else "failure", detail=res)
    return res


class SyncIn(BaseModel):
    kind: str = "auto"  # auto | sync_master | pull


@router.post("/connectors/{key}/sync")
def sync_connector(key: str, body: SyncIn | None = None, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    c = _get_connector(db, key)
    kind = (body.kind if body else "auto")
    sup = service._supports(c)  # noqa: SLF001
    if kind == "auto":
        kind = "sync_master" if "sync_master" in sup else "pull"
    if kind not in sup:
        raise unprocessable(f"connector '{key}' does not support '{kind}' (supports: {sorted(sup) or 'nothing'})", "unsupported_operation")
    audit.record(db, user, f"integration.connector.{kind}", "connector", key)
    db.commit()
    return {"connector": key, "kind": kind, **runtime.run_now(key, kind, user)}


@router.post("/connectors/{key}/enable")
def enable_connector(key: str, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    return update_connector(key, ConnectorUpdate(enabled=True), db, user)


@router.post("/connectors/{key}/disable")
def disable_connector(key: str, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    return update_connector(key, ConnectorUpdate(enabled=False), db, user)


# ------------------------------------------------------------------ runs & messages
def _run_out(r: IntegrationRun) -> dict[str, Any]:
    return {"id": r.id, "connector_key": r.connector_key, "kind": r.kind, "status": r.status, "started_at": r.started_at, "finished_at": r.finished_at,
            "duration_ms": r.duration_ms, "records_read": r.records_read, "records_ok": r.records_ok, "records_failed": r.records_failed,
            "triggered_by": r.triggered_by, "detail": r.detail, "error": r.error}


@router.get("/runs")
def list_runs(connector_key: str | None = None, kind: str | None = None, status: str | None = None, page: PageParams = Depends(),
              db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    q = select(IntegrationRun)
    for col, v in ((IntegrationRun.connector_key, connector_key), (IntegrationRun.kind, kind), (IntegrationRun.status, status)):
        if v:
            q = q.where(col == v)
    return _page(db, q, IntegrationRun, _run_out, page)


@router.get("/messages")
def list_messages(direction: str | None = None, system: str | None = None, status: str | None = None, kind: str | None = None, asset_id: str | None = None,
                  verified: bool | None = None, q: str | None = None, frm: datetime | None = Query(None, alias="from"), to: datetime | None = None,
                  page: PageParams = Depends(), db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    stmt = select(IntegrationMessage)
    for col, v in ((IntegrationMessage.direction, direction), (IntegrationMessage.system, system.upper() if system else None), (IntegrationMessage.status, status),
                   (IntegrationMessage.kind, kind), (IntegrationMessage.asset_id, asset_id), (IntegrationMessage.verified, verified)):
        if v is not None and v != "":
            stmt = stmt.where(col == v)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(IntegrationMessage.title.ilike(like), IntegrationMessage.message_id.ilike(like), IntegrationMessage.receipt_id.ilike(like),
                              IntegrationMessage.asset_id.ilike(like), IntegrationMessage.correlation_id.ilike(like)))
    if frm:
        stmt = stmt.where(IntegrationMessage.created_at >= frm)
    if to:
        stmt = stmt.where(IntegrationMessage.created_at <= to)
    return _page(db, stmt, IntegrationMessage, service.message_out, page)


@router.get("/messages/{msg_id}")
def get_message(msg_id: int, db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    m = db.get(IntegrationMessage, msg_id)
    if m is None:
        raise not_found("Message not found", "message_not_found")
    return service.message_out(m, full=True)


@router.post("/messages/{msg_id}/retry")
def retry_message(msg_id: int, db: Session = Depends(get_db), user: Principal = Depends(PUBLISH)) -> dict[str, Any]:
    m = db.get(IntegrationMessage, msg_id)
    if m is None or m.direction != "outbound":
        raise not_found("Outbound message not found", "message_not_found")
    if m.status == "acked":
        raise conflict("Message is already acknowledged", "already_acked")
    audit.record(db, user, "integration.message.retry", "integration_message", msg_id, detail={"message_id": m.message_id, "system": m.system})
    db.commit()
    res = publisher.retry_message(msg_id)
    return res.as_dict() if res else {"status": "failed", "error": "nothing to retry"}


class PublishIn(BaseModel):
    kind: str = "alert"
    severity: str = "medium"
    asset_id: str | None = None
    asset_type: str | None = None
    title: str = Field(min_length=3, max_length=300)
    summary: str = ""
    recommendation: dict[str, Any] | None = None
    evidence: dict[str, Any] | None = None
    data_class: str = "ai_inferred"
    targets: list[str] | None = None  # e.g. ["SCADA","OMS"]; null → routes
    protocol: str | None = None  # rest | mqtt (applies to `targets`)


@router.post("/outbound/publish")
def outbound_publish(body: PublishIn, db: Session = Depends(get_db), user: Principal = Depends(PUBLISH)) -> dict[str, Any]:
    if body.kind not in publisher.KINDS:
        raise unprocessable(f"kind must be one of {publisher.KINDS}", "invalid_kind")
    if body.severity not in publisher.SEVERITIES:
        raise unprocessable(f"severity must be one of {publisher.SEVERITIES}", "invalid_severity")
    targets = None
    if body.targets:
        bad = [t for t in body.targets if t.upper() not in publisher.TARGET_SYSTEMS]
        if bad:
            raise unprocessable(f"unknown target system(s) {bad}; allowed {publisher.TARGET_SYSTEMS}", "invalid_target")
        targets = [(t.upper(), body.protocol or "rest") for t in body.targets]
    audit.record(db, user, "integration.outbound.publish", "insight", body.asset_id, detail={"kind": body.kind, "targets": body.targets, "title": body.title})
    db.commit()
    results = publisher.publish_insight(kind=body.kind, severity=body.severity, asset_id=body.asset_id, asset_type=body.asset_type, title=body.title,
                                        summary=body.summary, recommendation=body.recommendation, evidence=body.evidence, data_class=body.data_class,
                                        generated_by=f"user:{user.username}", approved_by=user.username, approval_ref=f"MANUAL-{int(time.time())}",
                                        targets=targets, created_by=user.username)
    return {"results": [r.as_dict() for r in results], "all_acked": all(r.status == "acked" for r in results)}


# ------------------------------------------------------------------ dead letters
def _dl_out(d: IntegrationDeadLetter) -> dict[str, Any]:
    return {"id": d.id, "connector_key": d.connector_key, "system": d.system, "entity": d.entity, "reason": d.reason, "payload": d.payload, "status": d.status,
            "attempts": d.attempts, "created_at": d.created_at, "resolved_at": d.resolved_at}


@router.get("/dead-letters")
def list_dead_letters(status: str | None = "open", entity: str | None = None, page: PageParams = Depends(), db: Session = Depends(get_db),
                      user: Principal = Depends(READ)) -> dict[str, Any]:
    q = select(IntegrationDeadLetter)
    if status and status != "all":
        q = q.where(IntegrationDeadLetter.status == status)
    if entity:
        q = q.where(IntegrationDeadLetter.entity == entity)
    return _page(db, q, IntegrationDeadLetter, _dl_out, page)


@router.post("/dead-letters/{dl_id}/replay")
def replay_dead_letter(dl_id: int, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    d = db.get(IntegrationDeadLetter, dl_id)
    if d is None:
        raise not_found("Dead letter not found", "dead_letter_not_found")
    if d.status != "open":
        raise conflict(f"Dead letter is already {d.status}", "not_open")
    d.attempts += 1
    payload = d.payload or {}
    ok, error = False, None
    if d.entity == "telemetry" and isinstance(payload, dict) and payload.get("asset_id"):
        try:
            res = pipeline.process([("telemetry", payload, d.connector_key, "replay")], store_all=True)
            ok = res["failed"] == 0
            error = None if ok else "record still fails validation"
        except Exception as e:  # noqa: BLE001
            error = str(e)
    else:
        error = f"entity '{d.entity}' cannot be replayed automatically — fix the source row and re-import"
    if ok:
        d.status, d.resolved_at = "replayed", datetime.now(__import__("datetime").timezone.utc)
    audit.record(db, user, "integration.dead_letter.replay", "dead_letter", dl_id, outcome="success" if ok else "failure", detail={"error": error})
    db.commit()
    return {"id": dl_id, "replayed": ok, "error": error, "status": d.status}


@router.post("/dead-letters/{dl_id}/discard")
def discard_dead_letter(dl_id: int, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    d = db.get(IntegrationDeadLetter, dl_id)
    if d is None:
        raise not_found("Dead letter not found", "dead_letter_not_found")
    d.status, d.resolved_at = "discarded", datetime.now(__import__("datetime").timezone.utc)
    audit.record(db, user, "integration.dead_letter.discard", "dead_letter", dl_id)
    db.commit()
    return {"id": dl_id, "status": d.status}


# ------------------------------------------------------------------ mappings
class MappingIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    connector_key: str | None = None
    entity: str = "telemetry"
    source_field: str
    target_field: str
    transform: str = "none"
    params: dict[str, Any] | None = None
    required: bool = False
    enabled: bool = True
    position: int = 0


def _map_out(m: IntegrationMapping) -> dict[str, Any]:
    return {"id": m.id, "name": m.name, "connector_key": m.connector_key, "entity": m.entity, "source_field": m.source_field, "target_field": m.target_field,
            "transform": m.transform, "params": m.params or {}, "required": m.required, "enabled": m.enabled, "position": m.position}


@router.get("/mappings/meta")
def mapping_meta(user: Principal = Depends(READ)) -> dict[str, Any]:
    return {"transforms": list(mp.TRANSFORMS), "unit_conversions": {k: v[0] for k, v in mp.UNIT_CONVERSIONS.items()},
            "entities": ["telemetry", "event", "alarm", "asset", "consumer"], "telemetry_value_fields": list(repo.VALUE_COLUMNS)}


@router.get("/mappings")
def list_mappings(entity: str | None = None, connector_key: str | None = None, db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    q = select(IntegrationMapping)
    if entity:
        q = q.where(IntegrationMapping.entity == entity)
    if connector_key:
        q = q.where(IntegrationMapping.connector_key == connector_key)
    rows = db.scalars(q.order_by(IntegrationMapping.connector_key, IntegrationMapping.entity, IntegrationMapping.position, IntegrationMapping.id)).all()
    return {"items": [_map_out(m) for m in rows], "total": len(rows)}


def _check_mapping(b: MappingIn) -> None:
    err = mp.validate_rule(b.transform, b.params)
    if err:
        raise unprocessable(err, "invalid_mapping")


@router.post("/mappings", status_code=201)
def create_mapping(body: MappingIn, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    _check_mapping(body)
    m = IntegrationMapping(**body.model_dump())
    db.add(m)
    db.flush()
    audit.record(db, user, "integration.mapping.create", "mapping", m.id, after=body.model_dump())
    db.commit()
    mp.rule_cache.invalidate()
    return _map_out(m)


@router.put("/mappings/{mid}")
def update_mapping(mid: int, body: MappingIn, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    m = db.get(IntegrationMapping, mid)
    if m is None:
        raise not_found("Mapping not found", "mapping_not_found")
    _check_mapping(body)
    before = _map_out(m)
    for k, v in body.model_dump().items():
        setattr(m, k, v)
    audit.record(db, user, "integration.mapping.update", "mapping", mid, before=before, after=body.model_dump())
    db.commit()
    mp.rule_cache.invalidate()
    return _map_out(m)


@router.delete("/mappings/{mid}", status_code=204)
def delete_mapping(mid: int, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> None:
    m = db.get(IntegrationMapping, mid)
    if m is None:
        raise not_found("Mapping not found", "mapping_not_found")
    audit.record(db, user, "integration.mapping.delete", "mapping", mid, before=_map_out(m))
    db.delete(m)
    db.commit()
    mp.rule_cache.invalidate()


class MappingTestIn(BaseModel):
    entity: str = "telemetry"
    connector_key: str | None = None
    sample: dict[str, Any]
    rules: list[MappingIn] | None = None  # ad-hoc rules; null → stored enabled rules for entity/connector


@router.post("/mappings/test")
def test_mapping(body: MappingTestIn, db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    if body.rules is not None:
        rules = []
        for r in body.rules:
            err = mp.validate_rule(r.transform, r.params)
            if err:
                raise unprocessable(f"{r.source_field}→{r.target_field}: {err}", "invalid_mapping")
            rules.append(mp.MappingRule(r.source_field, r.target_field, r.transform, r.params or {}, r.required))
    else:
        mp.rule_cache.invalidate()
        rules = mp.rule_cache.get(body.entity, body.connector_key)
    out, errors = mp.apply_rules(rules, body.sample)
    result: dict[str, Any] = {"input": body.sample, "output": out, "errors": errors, "rules_applied": len(rules)}
    if body.entity == "telemetry" and not errors:
        try:
            row = repo.normalize_message(out)
            result["normalized_row"] = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in row.items() if v is not None}
            result["valid"] = True
        except Exception as e:  # noqa: BLE001
            result.update(valid=False, validation_error=str(e))
    return result


# ------------------------------------------------------------------ routes
class RouteIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    kind: str
    min_severity: str = "info"
    target_system: str
    protocol: str = "rest"
    enabled: bool = True


def _route_out(r: IntegrationRoute) -> dict[str, Any]:
    return {"id": r.id, "name": r.name, "kind": r.kind, "min_severity": r.min_severity, "target_system": r.target_system, "protocol": r.protocol, "enabled": r.enabled}


def _check_route(b: RouteIn) -> None:
    if b.kind != "*" and b.kind not in publisher.KINDS:
        raise unprocessable(f"kind must be '*' or one of {publisher.KINDS}", "invalid_kind")
    if b.min_severity not in publisher.SEVERITIES:
        raise unprocessable(f"min_severity must be one of {publisher.SEVERITIES}", "invalid_severity")
    if b.target_system.upper() not in publisher.TARGET_SYSTEMS:
        raise unprocessable(f"target_system must be one of {publisher.TARGET_SYSTEMS}", "invalid_target")
    if b.protocol not in ("rest", "mqtt", "both"):
        raise unprocessable("protocol must be rest|mqtt|both", "invalid_protocol")


@router.get("/routes")
def list_routes(db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    rows = db.scalars(select(IntegrationRoute).order_by(IntegrationRoute.kind, IntegrationRoute.target_system)).all()
    return {"items": [_route_out(r) for r in rows], "total": len(rows), "kinds": list(publisher.KINDS), "severities": list(publisher.SEVERITIES),
            "target_systems": list(publisher.TARGET_SYSTEMS)}


@router.post("/routes", status_code=201)
def create_route(body: RouteIn, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    _check_route(body)
    r = IntegrationRoute(**{**body.model_dump(), "target_system": body.target_system.upper()})
    db.add(r)
    db.flush()
    audit.record(db, user, "integration.route.create", "route", r.id, after=body.model_dump())
    db.commit()
    return _route_out(r)


@router.put("/routes/{rid}")
def update_route(rid: int, body: RouteIn, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    r = db.get(IntegrationRoute, rid)
    if r is None:
        raise not_found("Route not found", "route_not_found")
    _check_route(body)
    before = _route_out(r)
    for k, v in {**body.model_dump(), "target_system": body.target_system.upper()}.items():
        setattr(r, k, v)
    audit.record(db, user, "integration.route.update", "route", rid, before=before, after=body.model_dump())
    db.commit()
    return _route_out(r)


@router.delete("/routes/{rid}", status_code=204)
def delete_route(rid: int, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> None:
    r = db.get(IntegrationRoute, rid)
    if r is None:
        raise not_found("Route not found", "route_not_found")
    audit.record(db, user, "integration.route.delete", "route", rid, before=_route_out(r))
    db.delete(r)
    db.commit()


# ------------------------------------------------------------------ master sync / backfill
class MasterSyncIn(BaseModel):
    systems: list[str] | None = None
    wait: bool = False


@router.post("/sync/master", status_code=202)
def sync_master(body: MasterSyncIn | None = None, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    systems = body.systems if body else None
    wait = bool(body and body.wait)
    audit.record(db, user, "integration.sync.master", "integration", None, detail={"systems": systems})
    db.commit()

    def job() -> dict:
        client = runtime.sim_client()
        try:
            from app.core.db import session_scope

            with session_scope() as s:
                return sync.run_master_sync(s, client, systems, by=user.username)
        finally:
            client.close()

    if wait:
        return {"started": True, "result": job()}
    runtime._submit_job("master-sync", job)  # noqa: SLF001
    return {"started": True, "message": "master-data sync started in the background; see /integration/runs"}


class BackfillIn(BaseModel):
    days: float = Field(14, gt=0, le=90)
    meter_hours: float = Field(72, ge=0, le=2160)


@router.get("/backfill")
def backfill_state(user: Principal = Depends(READ)) -> dict[str, Any]:
    return dict(bf.state)


@router.post("/backfill", status_code=202)
def start_backfill(body: BackfillIn, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    if bf.state["running"]:
        raise conflict("A backfill is already running", "backfill_running")
    audit.record(db, user, "integration.backfill.start", "integration", None, detail=body.model_dump())
    db.commit()

    def job() -> None:
        client = runtime.sim_client()
        try:
            bf.run_backfill(client, days=body.days, meter_hours=body.meter_hours, by=user.username)
        finally:
            client.close()

    runtime._submit_job("backfill", job)  # noqa: SLF001
    return {"started": True, "days": body.days, "meter_hours": body.meter_hours}


# ------------------------------------------------------------------ CSV import
@router.get("/import/csv/entities")
def csv_entities(user: Principal = Depends(READ)) -> dict[str, Any]:
    return {k: {"fields": v["fields"], "required": v["required"]} for k, v in csv_import.ENTITIES.items()}


@router.get("/import/csv/template/{entity}", response_class=PlainTextResponse)
def csv_template(entity: str, user: Principal = Depends(READ)) -> str:
    if entity not in csv_import.ENTITIES:
        raise not_found("Unknown entity", "unknown_entity")
    spec = csv_import.ENTITIES[entity]
    cols = spec["required"] + [f for f in spec["fields"] if f not in spec["required"]][:10]
    return ",".join(cols) + "\n"


def _parse_mapping(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        v = json.loads(raw)
        if not isinstance(v, dict):
            raise ValueError
        return v
    except Exception:  # noqa: BLE001
        raise unprocessable("mapping must be a JSON object {target_field: column | {column, transform, params}}", "invalid_mapping") from None


@router.post("/import/csv/preview")
async def csv_preview(file: UploadFile = File(...), entity: str = Form(...), mapping: str | None = Form(None), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    raw = await file.read()
    try:
        return csv_import.preview(entity, raw, _parse_mapping(mapping))
    except ValueError as e:
        raise unprocessable(str(e), "invalid_import") from e


@router.post("/import/csv")
async def csv_run(file: UploadFile = File(...), entity: str = Form(...), mapping: str | None = Form(None), dry_run: bool = Form(False),
                  db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    raw = await file.read()
    try:
        return csv_import.run_import(db, user, entity, raw, _parse_mapping(mapping), file.filename, dry_run)
    except ValueError as e:
        raise unprocessable(str(e), "invalid_import") from e


# ------------------------------------------------------------------ generic JSON ingest
class IngestIn(BaseModel):
    entity: str = "telemetry"  # telemetry | event | alarm | asset | consumer
    connector: str | None = None  # whose mapping rules to apply
    records: list[dict[str, Any]] = Field(min_length=1, max_length=20000)


@router.post("/ingest/{system}")
def ingest(system: str, body: IngestIn, db: Session = Depends(get_db), user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    if system not in SYSTEMS:
        raise unprocessable(f"system must be one of {SYSTEMS}", "invalid_system")
    if body.entity not in ("telemetry", "event", "alarm", "asset", "consumer"):
        raise unprocessable("entity must be telemetry|event|alarm|asset|consumer", "invalid_entity")
    t0 = time.perf_counter()
    rules = mp.rule_cache.get(body.entity, body.connector) if body.connector else []
    good: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for i, rec in enumerate(body.records):
        out, errs = mp.apply_rules(rules, rec) if rules else (rec, [])
        if not errs and body.entity == "telemetry":
            try:
                repo.normalize_message(out)
            except Exception as e:  # noqa: BLE001
                errs = [str(e)]
        if errs:
            errors.append({"index": i, "errors": errs})
            pipeline._dead_letter(body.connector, system, body.entity, "; ".join(errs), rec)  # noqa: SLF001
        else:
            good.append(out)
    result: dict[str, Any] = {"system": system, "entity": body.entity, "received": len(body.records), "accepted": len(good), "rejected": len(errors),
                              "errors": errors[:50]}
    if good:
        if body.entity == "telemetry":
            items = [("telemetry", {**g, "historical": bool(g.get("historical", False))}, body.connector, "api") for g in good]
            res = pipeline.process(items, store_all=True, apply_mapping=False)  # already mapped above
            result["stored_rows"], result["latest_updated"] = res["rows"], res["latest"]
            stats.inc("received", len(good), "api")
        elif body.entity in ("event", "alarm"):
            pipeline.process([(body.entity, g, body.connector, "api") for g in good])
        else:
            payload = {"source_system": system.upper(), "assets" if body.entity == "asset" else "consumers": good}
            result["bulk"] = {k: {kk: (vv if kk != "errors" else vv[:10]) for kk, vv in v.items()} for k, v in bulk_result(db, user, payload).items() if isinstance(v, dict)}
    ms = round((time.perf_counter() - t0) * 1000, 1)
    db.add(IntegrationMessage(direction="inbound", system=system.upper(), connector_key=body.connector, protocol="rest", endpoint=f"/integration/ingest/{system}",
                              kind=body.entity, title=f"{len(good)} accepted / {len(errors)} rejected ({body.entity})", status="received" if good else "rejected",
                              latency_ms=ms, request_body={"entity": body.entity, "records": len(body.records), "sample": body.records[:3]}, response_body=result,
                              created_by=user.username, attempts=1, http_status=200))
    audit.record(db, user, "integration.ingest", "integration", system, detail={"entity": body.entity, "accepted": len(good), "rejected": len(errors)})
    db.commit()
    result["latency_ms"] = ms
    return result


def bulk_result(db: Session, user: Principal, payload: dict) -> dict:
    from app.modules.assets.bulk import bulk_upsert

    return bulk_upsert(db, user, payload)


# ------------------------------------------------------------------ ingested external data explorer
_DATA = {
    "events": (ExternalEvent, lambda r: {"id": r.id, "source": r.source, "event_id": r.event_id, "ts": r.ts, "type": r.type, "severity": r.severity,
                                         "asset_id": r.asset_id, "title": r.title}, ExternalEvent.ts),
    "alarms": (ExternalAlarm, lambda r: {"id": r.id, "source": r.source, "alarm_id": r.alarm_id, "raised_at": r.raised_at, "cleared_at": r.cleared_at,
                                         "state": r.state, "asset_id": r.asset_id, "type": r.type, "severity": r.severity, "value": r.value,
                                         "threshold": r.threshold, "unit": r.unit, "message": r.message}, ExternalAlarm.raised_at),
    "outages": (ExternalOutage, lambda r: {"id": r.id, "outage_id": r.outage_id, "asset_id": r.asset_id, "feeder_id": r.feeder_id, "state": r.state,
                                           "start_ts": r.start_ts, "end_ts": r.end_ts, "cause": r.cause, "affected_consumers": r.affected_consumers,
                                           "duration_s": r.duration_s}, ExternalOutage.start_ts),
    "work-orders": (ExternalWorkOrder, lambda r: {"id": r.id, "wo_id": r.wo_id, "asset_id": r.asset_id, "kind": r.kind, "status": r.status, "priority": r.priority,
                                                  "created_at": r.created_at, "closed_at": r.closed_at, "est_cost": r.est_cost}, ExternalWorkOrder.created_at),
    "billing": (BillingRecord, lambda r: {"id": r.id, "consumer_id": r.consumer_id, "month": r.month, "category": r.category, "dt_id": r.dt_id,
                                          "feeder_id": r.feeder_id, "metered_kwh": r.metered_kwh, "billed_kwh": r.billed_kwh, "amount": r.amount}, BillingRecord.month),
}


@router.get("/data/{entity}")
def external_data(entity: str, page: PageParams = Depends(), db: Session = Depends(get_db), user: Principal = Depends(READ)) -> dict[str, Any]:
    if entity not in _DATA:
        raise not_found(f"entity must be one of {sorted(_DATA)}", "unknown_entity")
    model, out, order = _DATA[entity]
    return _page(db, select(model), model, out, page, order=desc(order))
