"""Auth dependencies: current_user, require()/require_any(), org-unit data scoping, pagination."""
from __future__ import annotations

import threading
import time
from typing import Callable

from fastapi import Depends, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.errors import forbidden, unauthorized
from app.core.principal import Principal
from app.core.security import decode_token
from app.models.security import User

_bearer = HTTPBearer(auto_error=False)

# ---- principal cache (permissions are re-read at most every _TTL seconds; admin mutations clear it)
_PRINCIPAL_TTL = 10.0
_pcache: dict[int, tuple[float, Principal]] = {}
_plock = threading.Lock()


def clear_principal_cache(user_id: int | None = None) -> None:
    with _plock:
        if user_id is None:
            _pcache.clear()
        else:
            _pcache.pop(user_id, None)


def build_principal(user: User) -> Principal:
    perms = frozenset(p.name for r in user.roles for p in r.permissions)
    return Principal(
        id=user.id, username=user.username, full_name=user.full_name, email=user.email,
        roles=tuple(sorted(r.name for r in user.roles)), permissions=perms,
        scope_unit_id=user.scope_org_unit_id, is_active=user.is_active, token_version=user.token_version,
    )


def load_principal(db: Session, user_id: int) -> Principal | None:
    now = time.monotonic()
    with _plock:
        hit = _pcache.get(user_id)
        if hit and now - hit[0] < _PRINCIPAL_TTL:
            return hit[1]
    user = db.get(User, user_id)
    if user is None:
        return None
    p = build_principal(user)
    with _plock:
        _pcache[user_id] = (now, p)
    return p


def principal_from_token(db: Session, token: str) -> Principal | None:
    payload = decode_token(token, "access")
    if not payload:
        return None
    try:
        uid = int(payload["sub"])
    except (KeyError, ValueError):
        return None
    p = load_principal(db, uid)
    if p is None or not p.is_active or p.token_version != payload.get("tv", -1):
        return None
    return p


def current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer), db: Session = Depends(get_db)
) -> Principal:
    if creds is None or not creds.credentials:
        raise unauthorized()
    p = principal_from_token(db, creds.credentials)
    if p is None:
        raise unauthorized("Invalid or expired token", "invalid_token")
    return p


def _deny(user: Principal, needed: tuple[str, ...], any_of: bool) -> None:
    audit.record_standalone(user, "access.denied", "permission", ",".join(needed), outcome="denied",
                            detail={"required": list(needed), "mode": "any" if any_of else "all"})
    raise forbidden(
        f"Missing permission: {' or '.join(needed) if any_of else ', '.join(needed)}",
        "forbidden", {"required": list(needed), "mode": "any" if any_of else "all"},
    )


def require(*perms: str) -> Callable[..., Principal]:
    """Dependency: caller must hold ALL listed permissions."""

    def dep(user: Principal = Depends(current_user)) -> Principal:
        if not user.has(*perms):
            _deny(user, perms, False)
        return user

    return dep


def require_any(*perms: str) -> Callable[..., Principal]:
    """Dependency: caller must hold AT LEAST ONE of the listed permissions."""

    def dep(user: Principal = Depends(current_user)) -> Principal:
        if not user.has_any(*perms):
            _deny(user, perms, True)
        return user

    return dep


# ---------------------------------------------------------------- data scope (org-unit hierarchy)
_scope_cache: dict[int, tuple[float, frozenset[int]]] = {}


def descendant_unit_ids(db: Session, root_id: int) -> frozenset[int]:
    now = time.monotonic()
    hit = _scope_cache.get(root_id)
    if hit and now - hit[0] < 30:
        return hit[1]
    rows = db.execute(
        text(
            "WITH RECURSIVE d(id) AS (SELECT id FROM org_units WHERE id=:r "
            "UNION ALL SELECT o.id FROM org_units o JOIN d ON o.parent_id=d.id) SELECT id FROM d"
        ),
        {"r": root_id},
    ).scalars()
    ids = frozenset(rows) or frozenset({root_id})
    _scope_cache[root_id] = (now, ids)
    return ids


def clear_scope_cache() -> None:
    _scope_cache.clear()


def scope_unit_ids(db: Session, user: Principal) -> frozenset[int] | None:
    """None = unrestricted; otherwise the set of org-unit ids the user may see (their unit + descendants)."""
    if user.scope_unit_id is None:
        return None
    return descendant_unit_ids(db, user.scope_unit_id)


# ---------------------------------------------------------------- pagination
class PageParams:
    def __init__(self, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=1000)):
        self.page = page
        self.page_size = page_size

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def page_response(items: list, total: int, p: PageParams) -> dict:
    return {"items": items, "total": total, "page": p.page, "page_size": p.page_size}
