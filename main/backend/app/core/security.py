"""Password hashing (argon2id) and JWT helpers."""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import get_settings

_ph = PasswordHasher()


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    try:
        return _ph.verify(hashed, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_problems(password: str) -> list[str]:
    problems = []
    if len(password) < 8:
        problems.append("must be at least 8 characters")
    if not re.search(r"[A-Za-z]", password):
        problems.append("must contain a letter")
    if not re.search(r"\d", password):
        problems.append("must contain a digit")
    return problems


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_token(user_id: int, username: str, token_version: int, kind: str = "access") -> tuple[str, str, datetime]:
    s = get_settings()
    ttl = timedelta(minutes=s.access_token_minutes) if kind == "access" else timedelta(days=s.refresh_token_days)
    exp = _now() + ttl
    jti = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "sub": str(user_id), "usr": username, "typ": kind, "tv": token_version, "jti": jti,
        "iat": int(_now().timestamp()), "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_alg), jti, exp


def decode_token(token: str, expected_kind: str | None = "access") -> dict[str, Any] | None:
    s = get_settings()
    try:
        payload = jwt.decode(token, s.jwt_secret, algorithms=[s.jwt_alg])
    except jwt.PyJWTError:
        return None
    if expected_kind and payload.get("typ") != expected_kind:
        return None
    return payload
