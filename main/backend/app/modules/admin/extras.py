"""Additive endpoints for the Administration UI (ADMIN-UI stream).

* ``POST /admin/users/{id}/unlock``           — clear a login lockout without touching ``is_active``
* ``POST /admin/users/{id}/revoke-sessions``  — force sign-out everywhere (token_version bump + refresh tokens revoked)
* ``GET  /admin/config``                      — settings for the editor: current value, seeded *default*, constraints,
  server-side ordering rules, and secrets **always masked** (the browser never receives a stored API key)

Everything mutating is audited; reads need ``admin:config`` / ``admin:users`` like the existing endpoints.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.db import get_db
from app.core.deps import clear_principal_cache, require
from app.core.errors import forbidden, not_found
from app.core.principal import Principal
from app.models.security import AppSetting, RefreshToken, User

router = APIRouter(tags=["admin"])

MASK = "********"


def _get_user(db: Session, user_id: int) -> User:
    u = db.get(User, user_id)
    if u is None:
        raise not_found("User not found", "user_not_found")
    return u


@router.post("/users/{user_id}/unlock")
def unlock_user(user_id: int, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    from app.modules.admin.router import user_out  # late import: router.py includes this module

    u = _get_user(db, user_id)
    was_locked = bool(u.locked_until) or (u.failed_attempts or 0) > 0
    before = {"failed_attempts": u.failed_attempts, "locked_until": u.locked_until}
    u.failed_attempts, u.locked_until = 0, None
    audit.record(db, actor, "user.unlock", "user", u.id, before=before, after={"failed_attempts": 0, "locked_until": None},
                 detail={"was_locked": was_locked})
    db.commit()
    clear_principal_cache(u.id)
    return user_out(db, u)


@router.post("/users/{user_id}/revoke-sessions")
def revoke_sessions(user_id: int, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    u = _get_user(db, user_id)
    if any(r.name == "system_admin" for r in u.roles) and "system_admin" not in actor.roles:
        raise forbidden("Only a system administrator can revoke a system administrator's sessions", "privilege_escalation")
    u.token_version += 1
    now = datetime.now(timezone.utc)
    res = db.execute(
        update(RefreshToken).where(RefreshToken.user_id == u.id, RefreshToken.revoked_at.is_(None)).values(revoked_at=now)
    )
    audit.record(db, actor, "user.revoke_sessions", "user", u.id, detail={"refresh_tokens_revoked": res.rowcount})
    db.commit()
    clear_principal_cache(u.id)
    return {"ok": True, "refresh_tokens_revoked": res.rowcount}


def _config_item(row: AppSetting, default, has_default: bool = True) -> dict:
    secret = bool(row.is_secret)
    has_value = bool(row.value) if secret else row.value not in (None, "")
    return {
        "key": row.key,
        "value": (MASK if row.value else "") if secret else row.value,
        "default": (MASK if default else "") if secret else default,
        # settings registered by other modules have no recorded default: never reported as "customised", cannot be reset
        "has_default": has_default,
        "is_default": (row.value == default) if has_default else True,
        "category": row.category,
        "description": row.description,
        "value_type": row.value_type,
        "constraints": row.constraints,
        "is_secret": secret,
        "has_value": has_value,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at,
    }


@router.get("/config")
def get_config(actor: Principal = Depends(require("admin:config")), db: Session = Depends(get_db)):
    defaults = {d["key"]: d["value"] for d in ss.default_settings()}
    rows = db.scalars(select(AppSetting).order_by(AppSetting.category, AppSetting.key)).all()
    return {
        "items": [_config_item(r, defaults.get(r.key), r.key in defaults) for r in rows],
        "order_rules": [{"label": label, "keys": keys} for label, keys in ss.ORDER_RULES],
        "mask": MASK,
    }
