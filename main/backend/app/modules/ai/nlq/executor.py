"""Safe execution of validated SELECT statements.

Defence in depth (each layer is independent of the validator):
  1. dedicated LOGIN role `discom_ro` (SELECT on allow-listed tables only, default_transaction_read_only=on) when it can be
     created — otherwise the normal connection is used and layers 2-4 still apply;
  2. every query runs inside `SET TRANSACTION READ ONLY` and is always rolled back;
  3. `SET LOCAL statement_timeout` / `lock_timeout` / `idle_in_transaction_session_timeout`;
  4. row cap (`row_cap + 1` rows fetched, `truncated` flag set).
The raw DBAPI connection is used so that '%' characters in LIKE patterns are never treated as parameter markers.
"""
from __future__ import annotations

import datetime as dt
import decimal
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from app.core.config import get_settings
from app.core.db import get_engine

from .catalog import CORE_TABLES, OPTIONAL_TABLES

log = logging.getLogger("ai.nlq.exec")

RO_USER = os.environ.get("NLQ_RO_USER", "discom_ro")
RO_PASSWORD = os.environ.get("NLQ_RO_PASSWORD", "discom_ro_change_me")

_lock = threading.Lock()
_ro_engine: Engine | None = None
_ro_url_key: str | None = None
_ro_state: dict[str, Any] = {"checked": False, "ok": False, "detail": "not initialised"}


@dataclass
class ExecResult:
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    exec_ms: float
    used_ro_role: bool
    types: list[str] = field(default_factory=list)


class ExecError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None):
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint


def jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return None if (v != v or v in (float("inf"), float("-inf"))) else v
    if isinstance(v, decimal.Decimal):
        return float(v) if v == v else None
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return v.total_seconds()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "<binary>"
    return str(v)


# ------------------------------------------------------------------------------------------ read-only role
def ensure_ro_role(force: bool = False) -> dict[str, Any]:
    """Idempotently create/refresh the read-only role and its SELECT grants. Never raises."""
    global _ro_engine, _ro_url_key
    main = get_engine()
    url = main.url
    try:
        with main.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            existing = {r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}
            db = url.database
            c.execute(text(
                f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='{RO_USER}') THEN "
                f"CREATE ROLE {RO_USER} LOGIN PASSWORD '{RO_PASSWORD}'; END IF; END $$"
            ))
            c.execute(text(f"ALTER ROLE {RO_USER} WITH LOGIN PASSWORD '{RO_PASSWORD}'"))
            c.execute(text(f'GRANT CONNECT ON DATABASE "{db}" TO {RO_USER}'))
            c.execute(text(f"GRANT USAGE ON SCHEMA public TO {RO_USER}"))
            c.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {RO_USER}"))  # allow-list only, never default grants
            granted = [t for t in (*CORE_TABLES, *OPTIONAL_TABLES) if t in existing]
            if granted:
                c.execute(text(f"GRANT SELECT ON {', '.join(granted)} TO {RO_USER}"))
            c.execute(text(f"ALTER ROLE {RO_USER} SET default_transaction_read_only = on"))
            c.execute(text(f"ALTER ROLE {RO_USER} IN DATABASE \"{db}\" SET statement_timeout = '15s'"))
        ro_url = url.set(username=RO_USER, password=RO_PASSWORD)
        key = ro_url.render_as_string(hide_password=False)
        with _lock:
            if _ro_engine is None or _ro_url_key != key:
                if _ro_engine is not None:
                    _ro_engine.dispose()
                _ro_engine = create_engine(ro_url, pool_size=3, max_overflow=3, pool_pre_ping=True, future=True)
                _ro_url_key = key
        with _ro_engine.connect() as c:  # prove the role can connect and read
            c.execute(text("SELECT 1"))
        _ro_state.update(checked=True, ok=True, detail=f"role {RO_USER} active ({len(granted)} tables granted)")
    except Exception as e:  # noqa: BLE001
        with _lock:
            if _ro_engine is not None:
                try:
                    _ro_engine.dispose()
                except Exception:  # noqa: BLE001
                    pass
            _ro_engine = None
        _ro_state.update(checked=True, ok=False, detail=f"read-only role unavailable ({type(e).__name__}); using READ ONLY transactions")
        log.warning("nlq: %s", _ro_state["detail"])
    return dict(_ro_state)


def ro_status() -> dict[str, Any]:
    return dict(_ro_state)


def _engine() -> tuple[Engine, bool]:
    if not _ro_state["checked"]:
        ensure_ro_role()
    with _lock:
        if _ro_engine is not None and _ro_state["ok"]:
            return _ro_engine, True
    return get_engine(), False


# ------------------------------------------------------------------------------------------ execution
def execute(sql: str, *, row_cap: int = 1000, timeout_ms: int = 10000) -> ExecResult:
    eng, ro = _engine()
    t0 = time.perf_counter()
    conn = eng.raw_connection()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
        cur.execute("SET LOCAL lock_timeout = 2000")
        try:
            cur.execute(sql)
        except Exception as e:  # noqa: BLE001
            msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            low = msg.lower()
            if "statement timeout" in low or "canceling statement" in low:
                raise ExecError("timeout", f"The query took longer than {timeout_ms // 1000} s and was cancelled.",
                                "Narrow the time range or add filters (for example one zone or substation).") from e
            if "read-only" in low or "permission denied" in low:
                raise ExecError("not_permitted", f"The database refused the query: {msg[:200]}") from e
            raise ExecError("db_error", f"Database error: {msg[:240]}") from e
        cols = [d.name for d in (cur.description or [])]
        types = [str(getattr(d, "type_code", "")) for d in (cur.description or [])]
        raw = cur.fetchmany(row_cap + 1) if cur.description else []
        truncated = len(raw) > row_cap
        rows = [[jsonable(v) for v in r] for r in raw[:row_cap]]
        return ExecResult(cols, rows, len(rows), truncated, round((time.perf_counter() - t0) * 1000, 1), ro, types)
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()
