"""User, role and audit administration."""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import PageParams, clear_principal_cache, clear_scope_cache, current_user, page_response, require, require_any
from app.core.errors import ApiError, conflict, forbidden, not_found, unprocessable
from app.core.principal import Principal
from app.core.security import hash_password, password_problems
from app.models.assets import OrgUnit
from app.models.security import AuditLog, Permission, RefreshToken, Role, User, user_roles

router = APIRouter(prefix="/admin", tags=["admin"])

_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,63}$")


# ------------------------------------------------------------------ helpers
def _scope_obj(db: Session, user: User) -> dict | None:
    if not user.scope_org_unit_id:
        return None
    ou = db.get(OrgUnit, user.scope_org_unit_id)
    return {"unit_id": ou.unit_id, "level": ou.level, "name": ou.name} if ou else None


def user_out(db: Session, u: User) -> dict[str, Any]:
    return {
        "id": u.id, "username": u.username, "email": u.email, "full_name": u.full_name, "is_active": u.is_active,
        "roles": sorted(r.name for r in u.roles), "scope": _scope_obj(db, u),
        "last_login_at": u.last_login_at, "created_at": u.created_at, "locked_until": u.locked_until,
    }


def _roles_by_name(db: Session, names: list[str]) -> list[Role]:
    roles = list(db.scalars(select(Role).where(Role.name.in_(names))))
    missing = set(names) - {r.name for r in roles}
    if missing:
        raise unprocessable(f"Unknown role(s): {', '.join(sorted(missing))}", "unknown_role")
    return roles


def _guard_escalation(actor: Principal, roles: list[Role]) -> None:
    """An admin can only hand out roles whose permissions they themselves hold."""
    for r in roles:
        extra = {p.name for p in r.permissions} - set(actor.permissions)
        if extra:
            raise forbidden(
                f"Cannot assign role '{r.name}': it carries permissions you do not hold",
                "privilege_escalation", {"role": r.name, "permissions": sorted(extra)},
            )


def _active_admin_count(db: Session, exclude_user_id: int | None = None) -> int:
    stmt = (
        select(func.count(func.distinct(User.id)))
        .join(user_roles, user_roles.c.user_id == User.id)
        .join(Role, Role.id == user_roles.c.role_id)
        .where(Role.name == "system_admin", User.is_active.is_(True))
    )
    if exclude_user_id is not None:
        stmt = stmt.where(User.id != exclude_user_id)
    return int(db.scalar(stmt) or 0)


def _is_sysadmin(u: User) -> bool:
    return any(r.name == "system_admin" for r in u.roles)


def _resolve_scope(db: Session, unit_id: str | None) -> int | None:
    if unit_id in (None, ""):
        return None
    ou = db.scalar(select(OrgUnit).where(OrgUnit.unit_id == unit_id))
    if ou is None:
        raise unprocessable(f"Unknown org unit '{unit_id}'", "unknown_org_unit")
    return ou.id


def _get_user(db: Session, user_id: int) -> User:
    u = db.get(User, user_id)
    if u is None:
        raise not_found("User not found", "user_not_found")
    return u


def _invalidate(user_id: int | None = None) -> None:
    clear_principal_cache(user_id)
    clear_scope_cache()


# ------------------------------------------------------------------ users
class UserCreate(BaseModel):
    username: str
    password: str
    email: str | None = None
    full_name: str | None = None
    roles: list[str] = Field(min_length=1)
    scope_unit_id: str | None = None
    is_active: bool = True

    @field_validator("username")
    @classmethod
    def _uname(cls, v: str) -> str:
        v = v.strip().lower()
        if not _USERNAME_RE.match(v):
            raise ValueError("username must be 3-64 chars: lowercase letters, digits, . _ -")
        return v


class UserUpdate(BaseModel):
    email: str | None = None
    full_name: str | None = None
    is_active: bool | None = None
    scope_unit_id: str | None = None


class RolesIn(BaseModel):
    roles: list[str] = Field(min_length=1)


class PasswordIn(BaseModel):
    new_password: str


_USER_SORT = {"username": User.username, "full_name": User.full_name, "email": User.email,
              "last_login_at": User.last_login_at, "created_at": User.created_at, "is_active": User.is_active}


@router.get("/users")
def list_users(
    q: str | None = None, role: str | None = None, active: bool | None = None, sort: str | None = None,
    p: PageParams = Depends(), user: Principal = Depends(require("admin:users")), db: Session = Depends(get_db),
):
    stmt = select(User)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(User.username.ilike(like), User.full_name.ilike(like), User.email.ilike(like)))
    if role:
        stmt = stmt.where(User.id.in_(select(user_roles.c.user_id).join(Role, Role.id == user_roles.c.role_id).where(Role.name == role)))
    if active is not None:
        stmt = stmt.where(User.is_active == active)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    col = _USER_SORT.get((sort or "").lstrip("-"))
    order = (col.desc().nulls_last() if sort and sort.startswith("-") else col.asc().nulls_last()) if col is not None else User.username
    rows = db.scalars(stmt.order_by(order, User.id).offset(p.offset).limit(p.page_size)).all()
    return page_response([user_out(db, u) for u in rows], total, p)


@router.post("/users", status_code=201)
def create_user(body: UserCreate, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    if db.scalar(select(User.id).where(User.username == body.username)):
        raise conflict(f"Username '{body.username}' already exists", "username_taken")
    problems = password_problems(body.password)
    if problems:
        raise ApiError(422, "weak_password", "Password " + "; ".join(problems), {"problems": problems})
    roles = _roles_by_name(db, body.roles)
    _guard_escalation(actor, roles)
    u = User(
        username=body.username, email=body.email, full_name=body.full_name, is_active=body.is_active,
        password_hash=hash_password(body.password), scope_org_unit_id=_resolve_scope(db, body.scope_unit_id),
    )
    u.roles = roles
    db.add(u)
    db.flush()
    audit.record(db, actor, "user.create", "user", u.id, after={"username": u.username, "roles": body.roles, "scope": body.scope_unit_id})
    db.commit()
    return user_out(db, u)


@router.get("/users/{user_id}")
def get_user(user_id: int, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    return user_out(db, _get_user(db, user_id))


@router.put("/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    u = _get_user(db, user_id)
    before = user_out(db, u)
    fields = body.model_fields_set
    if "is_active" in fields and body.is_active is False:
        if u.id == actor.id:
            raise ApiError(400, "cannot_deactivate_self", "You cannot deactivate your own account")
        if _is_sysadmin(u) and "system_admin" not in actor.roles:
            raise forbidden("Only a system administrator can deactivate a system administrator", "privilege_escalation")
        if _is_sysadmin(u) and _active_admin_count(db, exclude_user_id=u.id) == 0:
            raise ApiError(400, "last_admin", "Cannot deactivate the last active system administrator")
    if "email" in fields:
        u.email = body.email
    if "full_name" in fields:
        u.full_name = body.full_name
    if "scope_unit_id" in fields:
        u.scope_org_unit_id = _resolve_scope(db, body.scope_unit_id)
    if "is_active" in fields and body.is_active is not None:
        u.is_active = body.is_active
        if not body.is_active:
            u.token_version += 1  # kills outstanding tokens immediately
    db.flush()
    audit.record(db, actor, "user.update", "user", u.id, before=before, after=user_out(db, u))
    db.commit()
    _invalidate(u.id)
    return user_out(db, u)


@router.post("/users/{user_id}/activate")
def activate_user(user_id: int, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    u = _get_user(db, user_id)
    u.is_active, u.failed_attempts, u.locked_until = True, 0, None
    audit.record(db, actor, "user.activate", "user", u.id)
    db.commit()
    _invalidate(u.id)
    return user_out(db, u)


@router.post("/users/{user_id}/deactivate")
def deactivate_user(user_id: int, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    u = _get_user(db, user_id)
    if u.id == actor.id:
        raise ApiError(400, "cannot_deactivate_self", "You cannot deactivate your own account")
    if _is_sysadmin(u) and "system_admin" not in actor.roles:
        raise forbidden("Only a system administrator can deactivate a system administrator", "privilege_escalation")
    if _is_sysadmin(u) and _active_admin_count(db, exclude_user_id=u.id) == 0:
        raise ApiError(400, "last_admin", "Cannot deactivate the last active system administrator")
    u.is_active = False
    u.token_version += 1
    audit.record(db, actor, "user.deactivate", "user", u.id)
    db.commit()
    _invalidate(u.id)
    return user_out(db, u)


@router.put("/users/{user_id}/roles")
def set_user_roles(user_id: int, body: RolesIn, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    u = _get_user(db, user_id)
    new_roles = _roles_by_name(db, body.roles)
    _guard_escalation(actor, new_roles)
    # also protect the target: a non-sysadmin cannot strip a sysadmin's role
    if _is_sysadmin(u) and "system_admin" not in body.roles:
        if "system_admin" not in actor.roles:
            raise forbidden("Only a system administrator can change a system administrator's roles", "privilege_escalation")
        if _active_admin_count(db, exclude_user_id=u.id) == 0:
            raise ApiError(400, "last_admin", "Cannot remove the last system administrator")
    before = sorted(r.name for r in u.roles)
    u.roles = new_roles
    u.token_version += 1  # permissions changed → force re-login
    audit.record(db, actor, "user.set_roles", "user", u.id, before={"roles": before}, after={"roles": sorted(body.roles)})
    db.commit()
    _invalidate(u.id)
    return user_out(db, u)


@router.post("/users/{user_id}/reset-password")
def reset_password(user_id: int, body: PasswordIn, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    u = _get_user(db, user_id)
    if _is_sysadmin(u) and "system_admin" not in actor.roles:
        raise forbidden("Only a system administrator can reset a system administrator's password", "privilege_escalation")
    problems = password_problems(body.new_password)
    if problems:
        raise ApiError(422, "weak_password", "Password " + "; ".join(problems), {"problems": problems})
    u.password_hash = hash_password(body.new_password)
    u.token_version += 1
    u.failed_attempts, u.locked_until = 0, None
    db.execute(update(RefreshToken).where(RefreshToken.user_id == u.id, RefreshToken.revoked_at.is_(None)).values(revoked_at=datetime.now(timezone.utc)))
    audit.record(db, actor, "user.reset_password", "user", u.id)
    db.commit()
    _invalidate(u.id)
    return {"ok": True}


@router.delete("/users/{user_id}")
def delete_user(user_id: int, actor: Principal = Depends(require("admin:users")), db: Session = Depends(get_db)):
    u = _get_user(db, user_id)
    if u.id == actor.id:
        raise ApiError(400, "cannot_delete_self", "You cannot delete your own account")
    if _is_sysadmin(u) and (_active_admin_count(db, exclude_user_id=u.id) == 0 or "system_admin" not in actor.roles):
        raise ApiError(400, "last_admin", "Cannot delete the last (or, as a non-sysadmin, any) system administrator")
    snapshot = user_out(db, u)
    db.delete(u)
    audit.record(db, actor, "user.delete", "user", user_id, before=snapshot)
    db.commit()
    _invalidate(user_id)
    return {"ok": True}


# ------------------------------------------------------------------ roles & permissions
class RoleCreate(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{2,47}$")
    description: str | None = None
    permissions: list[str] = []
    note: str | None = Field(None, max_length=500)  # free-text justification stored in the audit record


class RoleUpdate(BaseModel):
    description: str | None = None
    permissions: list[str] | None = None
    note: str | None = Field(None, max_length=500)


def _note_detail(note: str | None) -> dict | None:
    note = (note or "").strip()
    return {"note": note} if note else None


def _role_out(db: Session, r: Role) -> dict:
    n = db.scalar(select(func.count()).select_from(user_roles).where(user_roles.c.role_id == r.id)) or 0
    return {"name": r.name, "description": r.description, "is_system": r.is_system,
            "permissions": sorted(p.name for p in r.permissions), "user_count": n}


def _perms(db: Session, names: list[str]) -> list[Permission]:
    found = list(db.scalars(select(Permission).where(Permission.name.in_(names))))
    missing = set(names) - {p.name for p in found}
    if missing:
        raise unprocessable(f"Unknown permission(s): {', '.join(sorted(missing))}", "unknown_permission")
    return found


@router.get("/permissions")
def list_permissions(user: Principal = Depends(require_any("admin:users", "admin:roles")), db: Session = Depends(get_db)):
    return {"items": [{"name": p.name, "description": p.description} for p in db.scalars(select(Permission).order_by(Permission.name))]}


@router.get("/roles")
def list_roles(user: Principal = Depends(require_any("admin:users", "admin:roles")), db: Session = Depends(get_db)):
    return {"items": [_role_out(db, r) for r in db.scalars(select(Role).order_by(Role.name))]}


@router.post("/roles", status_code=201)
def create_role(body: RoleCreate, actor: Principal = Depends(require("admin:roles")), db: Session = Depends(get_db)):
    if db.scalar(select(Role.id).where(Role.name == body.name)):
        raise conflict(f"Role '{body.name}' already exists", "role_exists")
    perms = _perms(db, body.permissions)
    role = Role(name=body.name, description=body.description, is_system=False)
    role.permissions = perms
    db.add(role)
    db.flush()
    audit.record(db, actor, "role.create", "role", role.name,
                 after={"description": body.description, "permissions": sorted(body.permissions)}, detail=_note_detail(body.note))
    db.commit()
    return _role_out(db, role)


@router.put("/roles/{name}")
def update_role(name: str, body: RoleUpdate, actor: Principal = Depends(require("admin:roles")), db: Session = Depends(get_db)):
    role = db.scalar(select(Role).where(Role.name == name))
    if role is None:
        raise not_found("Role not found", "role_not_found")
    before = _role_out(db, role)
    if body.description is not None:
        role.description = body.description
    if body.permissions is not None:
        if role.name == "system_admin":
            raise ApiError(400, "protected_role", "The system_admin role always holds every permission")
        role.permissions = _perms(db, body.permissions)
    db.flush()
    db.refresh(role)
    after = _role_out(db, role)
    audit.record(db, actor, "role.update", "role", role.name,
                 before={"description": before["description"], "permissions": before["permissions"]},
                 after={"description": after["description"], "permissions": after["permissions"]}, detail=_note_detail(body.note))
    db.commit()
    _invalidate()
    return _role_out(db, role)


@router.delete("/roles/{name}")
def delete_role(name: str, note: str | None = Query(None, max_length=500), actor: Principal = Depends(require("admin:roles")),
                db: Session = Depends(get_db)):
    role = db.scalar(select(Role).where(Role.name == name))
    if role is None:
        raise not_found("Role not found", "role_not_found")
    if role.is_system:
        raise ApiError(400, "protected_role", "Built-in roles cannot be deleted")
    in_use = db.scalar(select(func.count()).select_from(user_roles).where(user_roles.c.role_id == role.id)) or 0
    if in_use:
        raise conflict(f"Role is assigned to {in_use} user(s)", "role_in_use")
    snapshot = _role_out(db, role)
    db.delete(role)
    audit.record(db, actor, "role.delete", "role", name, before={"description": snapshot["description"], "permissions": snapshot["permissions"]},
                 detail=_note_detail(note))
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ audit trail
def _audit_filters(stmt, actor, action, entity_type, entity_id, outcome, frm, to, q):
    if actor:
        stmt = stmt.where(AuditLog.actor_name == actor)
    if action:
        stmt = stmt.where(AuditLog.action.ilike(action.replace("*", "%")) if "*" in action else AuditLog.action == action)
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    if entity_id:
        stmt = stmt.where(AuditLog.entity_id == entity_id)
    if outcome:
        stmt = stmt.where(AuditLog.outcome == outcome)
    if frm:
        stmt = stmt.where(AuditLog.ts >= frm)
    if to:
        stmt = stmt.where(AuditLog.ts <= to)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(AuditLog.action.ilike(like), AuditLog.entity_id.ilike(like), AuditLog.actor_name.ilike(like)))
    return stmt


def _audit_row(a: AuditLog) -> dict:
    return {"id": a.id, "ts": a.ts, "actor_id": a.actor_id, "actor_name": a.actor_name, "action": a.action,
            "entity_type": a.entity_type, "entity_id": a.entity_id, "before": a.before, "after": a.after,
            "ip": a.ip, "outcome": a.outcome, "request_id": a.request_id, "detail": a.detail}


@router.get("/audit")
def list_audit(
    actor: str | None = None, action: str | None = None, entity_type: str | None = None, entity_id: str | None = None,
    outcome: str | None = None, frm: datetime | None = Query(None, alias="from"), to: datetime | None = None,
    q: str | None = None, p: PageParams = Depends(), user: Principal = Depends(require("audit:read")), db: Session = Depends(get_db),
):
    stmt = _audit_filters(select(AuditLog), actor, action, entity_type, entity_id, outcome, frm, to, q)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(AuditLog.id.desc()).offset(p.offset).limit(p.page_size)).all()
    return page_response([_audit_row(a) for a in rows], total, p)


@router.get("/audit/actions")
def audit_actions(user: Principal = Depends(require("audit:read")), db: Session = Depends(get_db)):
    return {"actions": list(db.scalars(select(AuditLog.action).distinct().order_by(AuditLog.action))),
            "entity_types": [e for e in db.scalars(select(AuditLog.entity_type).distinct().order_by(AuditLog.entity_type)) if e],
            "actors": [a for a in db.scalars(select(AuditLog.actor_name).distinct().order_by(AuditLog.actor_name)) if a],
            "outcomes": [o for o in db.scalars(select(AuditLog.outcome).distinct().order_by(AuditLog.outcome)) if o]}


@router.get("/audit/export")
def export_audit(
    format: str = Query("csv", pattern="^(csv|xlsx|json)$"),
    actor: str | None = None, action: str | None = None, entity_type: str | None = None, entity_id: str | None = None,
    outcome: str | None = None, frm: datetime | None = Query(None, alias="from"), to: datetime | None = None,
    q: str | None = None, limit: int = Query(20000, ge=1, le=50000),
    user: Principal = Depends(require("audit:read")), db: Session = Depends(get_db),
):
    stmt = _audit_filters(select(AuditLog), actor, action, entity_type, entity_id, outcome, frm, to, q)
    rows = [_audit_row(a) for a in db.scalars(stmt.order_by(AuditLog.id.desc()).limit(limit))]
    audit.record(db, user, "audit.export", "audit_log", None, detail={"format": format, "rows": len(rows)})
    db.commit()
    cols = ["id", "ts", "actor_name", "action", "entity_type", "entity_id", "outcome", "ip", "request_id", "before", "after", "detail"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    def cell(v):
        if isinstance(v, (dict, list)):
            import json as _j
            return _j.dumps(v, default=str)
        return v.isoformat() if isinstance(v, datetime) else v

    if format == "json":
        import json
        return Response(json.dumps(rows, default=str), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="audit_{stamp}.json"'})
    if format == "xlsx":
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "audit"
        ws.append(cols)
        for r in rows:
            ws.append([cell(r.get(c)) for c in cols])
        buf = io.BytesIO()
        wb.save(buf)
        return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="audit_{stamp}.xlsx"'})
    sio = io.StringIO()
    w = csv.writer(sio)
    w.writerow(cols)
    for r in rows:
        w.writerow([cell(r.get(c)) for c in cols])
    return Response(sio.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="audit_{stamp}.csv"'})


# ------------------------------------------------------------------ additive endpoints used by the Administration UI
from app.modules.admin.extras import router as _extras_router  # noqa: E402  (defined after the base routes on purpose)

router.include_router(_extras_router)
