"""Append-only audit trail. `record()` joins the caller's transaction; `record_standalone()` commits on its own
(for failures/denials, where the caller's transaction is rolled back)."""
from __future__ import annotations

import dataclasses
import decimal
import enum
import logging
from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.db import session_scope
from app.core.logging import client_ip_var, request_id_var
from app.core.principal import Principal
from app.models.security import AuditLog

log = logging.getLogger("app.audit")

_SENSITIVE = {"password", "password_hash", "new_password", "old_password", "api_key", "secret", "token", "refresh_token"}


def jsonable(obj: Any) -> Any:
    """Make arbitrary values JSON-safe and strip secrets."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): ("***" if str(k).lower() in _SENSITIVE else jsonable(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, decimal.Decimal):
        return float(obj)
    if isinstance(obj, enum.Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return jsonable(dataclasses.asdict(obj))
    if hasattr(obj, "model_dump"):
        return jsonable(obj.model_dump())
    return str(obj)


def _entry(actor: Principal | str | None, action: str, entity_type, entity_id, before, after, outcome, detail) -> AuditLog:
    if isinstance(actor, Principal):
        aid, aname = actor.id, actor.username
    else:
        aid, aname = None, actor
    return AuditLog(
        actor_id=aid,
        actor_name=aname,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        before=jsonable(before),
        after=jsonable(after),
        ip=client_ip_var.get(),
        outcome=outcome,
        request_id=request_id_var.get(),
        detail=jsonable(detail),
    )


def record(
    db: Session,
    actor: Principal | str | None,
    action: str,
    entity_type: str | None = None,
    entity_id: Any = None,
    before: Any = None,
    after: Any = None,
    outcome: str = "success",
    detail: Any = None,
) -> AuditLog:
    row = _entry(actor, action, entity_type, entity_id, before, after, outcome, detail)
    db.add(row)
    return row


def record_standalone(
    actor: Principal | str | None,
    action: str,
    entity_type: str | None = None,
    entity_id: Any = None,
    before: Any = None,
    after: Any = None,
    outcome: str = "failure",
    detail: Any = None,
) -> None:
    try:
        with session_scope() as db:
            db.add(_entry(actor, action, entity_type, entity_id, before, after, outcome, detail))
    except Exception:  # never let auditing break the request path
        log.exception("failed to write standalone audit record for %s", action)
