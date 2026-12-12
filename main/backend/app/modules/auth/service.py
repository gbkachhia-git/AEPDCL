from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import get_settings
from app.core.deps import build_principal, clear_principal_cache
from app.core.errors import ApiError, unauthorized
from app.core.principal import Principal
from app.core.security import create_token, decode_token, hash_password, password_problems, verify_password
from app.models.assets import OrgUnit
from app.models.security import RefreshToken, User

_DUMMY_HASH = hash_password("not-a-real-password-1")


def me_payload(db: Session, user: User | Principal) -> dict[str, Any]:
    p = user if isinstance(user, Principal) else build_principal(user)
    scope = None
    if p.scope_unit_id:
        ou = db.get(OrgUnit, p.scope_unit_id)
        if ou:
            scope = {"unit_id": ou.unit_id, "level": ou.level, "name": ou.name}
    return {
        "id": p.id, "username": p.username, "full_name": p.full_name, "email": p.email,
        "roles": list(p.roles), "permissions": sorted(p.permissions), "scope": scope,
    }


def _issue_pair(db: Session, user: User) -> dict[str, Any]:
    s = get_settings()
    access, _, _ = create_token(user.id, user.username, user.token_version, "access")
    refresh, jti, exp = create_token(user.id, user.username, user.token_version, "refresh")
    db.add(RefreshToken(jti=jti, user_id=user.id, expires_at=exp))
    return {
        "access_token": access, "refresh_token": refresh, "token_type": "bearer",
        "expires_in": s.access_token_minutes * 60,
    }


def login(db: Session, username: str, password: str) -> dict[str, Any]:
    s = get_settings()
    now = datetime.now(timezone.utc)
    user = db.scalar(select(User).where(User.username == username.strip().lower()))
    if user is None:
        verify_password(password, _DUMMY_HASH)  # equalise timing
        audit.record(db, username, "auth.login", "user", username, outcome="failure", detail={"reason": "unknown_user"})
        db.commit()
        raise unauthorized("Invalid username or password", "invalid_credentials")
    if user.locked_until and user.locked_until > now:
        audit.record(db, user.username, "auth.login", "user", user.id, outcome="failure", detail={"reason": "locked"})
        db.commit()
        raise ApiError(429, "account_locked", "Account temporarily locked after repeated failed logins",
                       {"locked_until": user.locked_until.isoformat()})
    if not verify_password(password, user.password_hash):
        user.failed_attempts = (user.failed_attempts or 0) + 1
        detail = {"reason": "bad_password", "attempts": user.failed_attempts}
        if user.failed_attempts >= s.login_max_failures:
            user.locked_until = now + timedelta(minutes=s.login_lock_minutes)
            user.failed_attempts = 0
            detail["locked_until"] = user.locked_until.isoformat()
        audit.record(db, user.username, "auth.login", "user", user.id, outcome="failure", detail=detail)
        db.commit()
        raise unauthorized("Invalid username or password", "invalid_credentials")
    if not user.is_active:
        audit.record(db, user.username, "auth.login", "user", user.id, outcome="failure", detail={"reason": "inactive"})
        db.commit()
        raise ApiError(403, "account_disabled", "Account is disabled")
    user.failed_attempts, user.locked_until, user.last_login_at = 0, None, now
    tokens = _issue_pair(db, user)
    p = build_principal(user)
    audit.record(db, p, "auth.login", "user", user.id, detail={"roles": list(p.roles)})
    db.commit()
    return {**tokens, "user": me_payload(db, p)}


def refresh(db: Session, refresh_token: str) -> dict[str, Any]:
    payload = decode_token(refresh_token, "refresh")
    if not payload:
        raise unauthorized("Invalid refresh token", "invalid_token")
    row = db.scalar(select(RefreshToken).where(RefreshToken.jti == payload.get("jti")))
    now = datetime.now(timezone.utc)
    if row is None or row.revoked_at is not None or row.expires_at < now:
        raise unauthorized("Refresh token revoked or expired", "invalid_token")
    user = db.get(User, row.user_id)
    if user is None or not user.is_active or user.token_version != payload.get("tv", -1):
        raise unauthorized("Session no longer valid", "invalid_token")
    row.revoked_at = now  # rotation: each refresh token is single-use
    tokens = _issue_pair(db, user)
    audit.record(db, build_principal(user), "auth.refresh", "user", user.id)
    db.commit()
    return {**tokens, "user": me_payload(db, user)}


def logout(db: Session, user: Principal, refresh_token: str | None, everywhere: bool) -> None:
    now = datetime.now(timezone.utc)
    if everywhere:
        db.execute(update(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None)).values(revoked_at=now))
    elif refresh_token:
        payload = decode_token(refresh_token, "refresh")
        if payload:
            db.execute(update(RefreshToken).where(RefreshToken.jti == payload.get("jti"), RefreshToken.user_id == user.id).values(revoked_at=now))
    audit.record(db, user, "auth.logout", "user", user.id, detail={"everywhere": everywhere})
    db.commit()


def change_password(db: Session, principal: Principal, old: str, new: str) -> dict[str, Any]:
    user = db.get(User, principal.id)
    if user is None or not verify_password(old, user.password_hash):
        audit.record(db, principal, "auth.change_password", "user", principal.id, outcome="failure", detail={"reason": "bad_old_password"})
        db.commit()
        raise ApiError(400, "invalid_credentials", "Current password is incorrect")
    problems = password_problems(new)
    if problems:
        raise ApiError(422, "weak_password", "Password " + "; ".join(problems), {"problems": problems})
    if verify_password(new, user.password_hash):
        raise ApiError(422, "weak_password", "New password must differ from the current password")
    user.password_hash = hash_password(new)
    user.token_version += 1  # invalidates every outstanding access/refresh token
    now = datetime.now(timezone.utc)
    db.execute(update(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None)).values(revoked_at=now))
    tokens = _issue_pair(db, user)
    audit.record(db, principal, "auth.change_password", "user", user.id)
    db.commit()
    clear_principal_cache(user.id)
    return {**tokens, "user": me_payload(db, user)}
