"""Authentication & authorisation: portal JWT users and scoped API keys (docs/04 §1)."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request, WebSocket
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m
from .config import get_settings
from .db import get_db

ROLE_SCOPES = {
    "sim_admin": {"read", "publish", "control", "admin"},
    "sim_operator": {"read", "publish", "control"},
    "sim_viewer": {"read"},
}
ALL_KEY_SCOPES = ["read", "publish", "control"]
_PBKDF2_ITERS = 120_000


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, _PBKDF2_ITERS)
    return f"pbkdf2${_PBKDF2_ITERS}${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, iters, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(calc.hex(), dk)
    except Exception:
        return False


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_api_key() -> str:
    return "sk_sim_" + secrets.token_urlsafe(32)


def create_token(user: m.User) -> tuple[str, int]:
    s = get_settings()
    exp = datetime.now(timezone.utc) + timedelta(minutes=s.jwt_expire_minutes)
    tok = jwt.encode({"sub": user.username, "role": user.role, "uid": user.id, "exp": exp}, s.jwt_secret, algorithm="HS256")
    return tok, s.jwt_expire_minutes * 60


@dataclass
class Principal:
    kind: str                       # user | key
    name: str
    role: str | None = None
    scopes: set[str] = field(default_factory=set)


_key_cache: dict[str, tuple[float, Principal | None]] = {}


def invalidate_key_cache() -> None:
    _key_cache.clear()


def _principal_from_key(db: Session, key: str) -> Principal | None:
    h = hash_key(key)
    hit = _key_cache.get(h)
    now = time.time()
    if hit and now - hit[0] < 20:
        return hit[1]
    row = db.execute(select(m.ApiKey).where(m.ApiKey.key_hash == h, m.ApiKey.active.is_(True))).scalar_one_or_none()
    p = Principal("key", row.name, None, set(row.scopes or [])) if row else None
    if row:
        row.last_used_at = datetime.now(timezone.utc)
        db.commit()
    _key_cache[h] = (now, p)
    return p


def _principal_from_token(db: Session, token: str) -> Principal | None:
    try:
        data = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    role = data.get("role", "sim_viewer")
    return Principal("user", data.get("sub", "?"), role, set(ROLE_SCOPES.get(role, {"read"})))


def authenticate(db: Session, authorization: str | None, api_key: str | None) -> Principal | None:
    if api_key:
        p = _principal_from_key(db, api_key)
        if p:
            return p
    if authorization and authorization.lower().startswith("bearer "):
        return _principal_from_token(db, authorization[7:].strip())
    return None


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    p = authenticate(db, request.headers.get("authorization"), request.headers.get("x-api-key"))
    if not p:
        raise HTTPException(status_code=401, detail="missing or invalid credentials (Bearer token or X-API-Key)")
    request.state.principal = p
    if p.kind == "key":
        from .runtime import runtime  # local import: runtime does not depend on security
        runtime.touch_external(p.name, request.url.path)
    return p


def require(scope: str):
    def dep(p: Principal = Depends(get_principal)) -> Principal:
        if scope not in p.scopes:
            raise HTTPException(status_code=403, detail=f"'{scope}' scope required")
        return p
    return dep


def ws_principal(ws: WebSocket, db: Session) -> Principal | None:
    return authenticate(db, "Bearer " + ws.query_params["token"] if ws.query_params.get("token") else ws.headers.get("authorization"),
                        ws.query_params.get("api_key") or ws.headers.get("x-api-key"))


def seed_security(db: Session) -> None:
    """Idempotent: default portal users and the default API key (from SIM_API_KEY)."""
    s = get_settings()
    # SECURITY: the portal can run scenarios and switching on the simulator. The documented default is for local demos only;
    # any server deployment must set SIM_SEED_PASSWORD (deploy/linux/generate-env.sh generates a random one).
    seed_pw = os.environ.get("SIM_SEED_PASSWORD") or "Sim@12345"
    for username, role in (("simadmin", "sim_admin"), ("simoperator", "sim_operator"), ("simviewer", "sim_viewer")):
        if not db.execute(select(m.User).where(m.User.username == username)).scalar_one_or_none():
            db.add(m.User(username=username, password_hash=hash_password(seed_pw), role=role))
    if not db.execute(select(m.ApiKey).where(m.ApiKey.name == "default")).scalar_one_or_none():
        db.add(m.ApiKey(name="default", key_hash=hash_key(s.api_key), prefix=s.api_key[:8], scopes=list(ALL_KEY_SCOPES)))
    db.commit()
