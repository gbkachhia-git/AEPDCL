"""JSON sanitising + a small two-level result cache (in-process TTL, persisted copy in `analytics_results`)."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Optional

import numpy as np
import pandas as pd

from app.core.db import session_scope
from app.models.base import utcnow
from app.modules.analytics.models import AnalyticsResult

log = logging.getLogger("discom.analytics.cache")


def san(o: Any) -> Any:
    """Make any analytics payload strictly JSON-safe: NaN/inf -> None, numpy/pandas scalars -> python, datetimes -> ISO strings."""
    if o is None or isinstance(o, (str, bool, int)):
        return o
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, (np.floating,)):
        v = float(o)
        return v if math.isfinite(v) else None
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, Decimal):
        v = float(o)
        return v if math.isfinite(v) else None
    if isinstance(o, (pd.Timestamp, datetime)):
        return o.isoformat()
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, dict):
        return {str(k): san(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [san(v) for v in o]
    if isinstance(o, np.ndarray):
        return [san(v) for v in o.tolist()]
    if isinstance(o, pd.Series):
        return [san(v) for v in o.tolist()]
    if hasattr(o, "to_dict"):
        return san(o.to_dict())
    return str(o)


_mem: dict[str, tuple[float, Any]] = {}
_lock = threading.Lock()


def _key(kind: str, scope_key: str, params: Any) -> str:
    h = hashlib.md5(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return f"{kind}|{scope_key}|{h}"


def params_hash(params: Any) -> str:
    return hashlib.md5(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()[:16]


def cached(kind: str, scope_key: str, params: Any, ttl_s: float, fn: Callable[[], Any], *, refresh: bool = False, persist: bool = False) -> tuple[Any, dict]:
    """Return (payload, meta{computed_at, age_s, cached}). `persist` also stores the payload in analytics_results (default scope only)."""
    k = _key(kind, scope_key, params)
    now = time.time()
    if not refresh:
        with _lock:
            hit = _mem.get(k)
        if hit and now - hit[0] < ttl_s:
            return hit[1], {"computed_at": datetime.fromtimestamp(hit[0]).astimezone().isoformat(), "age_s": round(now - hit[0], 1), "cached": True}
        if persist and scope_key == "all":
            row = load_db(kind, scope_key, params_hash(params))
            if row is not None and (utcnow() - row["computed_at"]).total_seconds() < ttl_s:
                with _lock:
                    _mem[k] = (row["computed_at"].timestamp(), row["payload"])
                return row["payload"], {"computed_at": row["computed_at"].isoformat(), "age_s": round((utcnow() - row["computed_at"]).total_seconds(), 1), "cached": True}
    t0 = time.time()
    payload = san(fn())
    dur = (time.time() - t0) * 1000
    with _lock:
        _mem[k] = (time.time(), payload)
        if len(_mem) > 400:
            for old in sorted(_mem, key=lambda x: _mem[x][0])[:100]:
                _mem.pop(old, None)
    if persist and scope_key == "all":
        store_db(kind, scope_key, params_hash(params), payload, dur)
    return payload, {"computed_at": datetime.now().astimezone().isoformat(), "age_s": 0.0, "cached": False, "compute_ms": round(dur, 1)}


_inflight: dict[str, threading.Event] = {}


def _launch(k: str, kind: str, scope_key: str, params: Any, compute: Callable[[Any], Any], persist: bool) -> threading.Event:
    """Single-flight background computation (own DB session). Concurrent callers for the same key share one run."""
    with _lock:
        ev = _inflight.get(k)
        if ev is not None:
            return ev
        ev = threading.Event()
        _inflight[k] = ev

    def run() -> None:
        t0 = time.time()
        try:
            with session_scope() as db:
                payload = san(compute(db))
            dur = (time.time() - t0) * 1000
            with _lock:
                _mem[k] = (time.time(), payload)
            if persist and scope_key == "all":
                store_db(kind, scope_key, params_hash(params), payload, dur)
        except Exception as e:  # noqa: BLE001
            log.warning("analytics %s computation failed: %s", kind, e)
            with _lock:
                _errors[k] = str(e)[:300]
        finally:
            with _lock:
                _inflight.pop(k, None)
            ev.set()

    threading.Thread(target=run, name=f"analytics-{kind}", daemon=True).start()
    return ev


_errors: dict[str, str] = {}


def heavy(kind: str, scope_key: str, params: Any, ttl_s: float, compute: Callable[[Any], Any], *, refresh: bool = False, persist: bool = False,
          wait_s: float = 6.0) -> tuple[Any, dict]:
    """Never-blocking variant of `cached` for expensive screens (overload screening, anomaly scans, health).

    * fresh value (< ttl)           -> returned immediately
    * stale value (any age)         -> returned immediately with meta.stale=true while ONE background run refreshes it
    * nothing computed yet          -> background run is started (or joined); we wait up to `wait_s` seconds, then return
                                       (None, {"computing": True, ...}) so the first request never hangs for minutes; clients poll.
    `compute(db)` receives its own DB session (the request session is not used from the worker thread)."""
    k = _key(kind, scope_key, params)
    now = time.time()
    with _lock:
        hit = _mem.get(k)
    if hit is None and persist and scope_key == "all":
        row = load_db(kind, scope_key, params_hash(params))
        if row is not None:
            hit = (row["computed_at"].timestamp(), row["payload"])
            with _lock:
                _mem[k] = hit
    if hit is not None and not refresh:
        age = now - hit[0]
        meta = {"computed_at": datetime.fromtimestamp(hit[0]).astimezone().isoformat(), "age_s": round(age, 1), "cached": True}
        if age >= ttl_s:
            _launch(k, kind, scope_key, params, compute, persist)
            meta.update(stale=True, refreshing=True)
        return hit[1], meta
    ev = _launch(k, kind, scope_key, params, compute, persist)
    if ev.wait(wait_s):
        with _lock:
            fresh = _mem.get(k)
            err = _errors.pop(k, None)
        if fresh is not None:
            return fresh[1], {"computed_at": datetime.fromtimestamp(fresh[0]).astimezone().isoformat(), "age_s": round(time.time() - fresh[0], 1), "cached": False}
        return None, {"computing": False, "error": err or "computation failed", "retry_after_s": 30}
    return None, {"computing": True, "retry_after_s": 5, "message": f"{kind} analysis is being computed in the background; this view refreshes automatically"}


def clear_all() -> None:
    with _lock:
        _mem.clear()


def store_db(kind: str, scope_key: str, ph: str, payload: Any, duration_ms: float, status: str = "ok", error: Optional[str] = None) -> None:
    try:
        with session_scope() as db:
            row = db.query(AnalyticsResult).filter_by(kind=kind, scope_key=scope_key, params_hash=ph).one_or_none()
            if row is None:
                row = AnalyticsResult(kind=kind, scope_key=scope_key, params_hash=ph)
                db.add(row)
            row.payload, row.status, row.error, row.duration_ms, row.computed_at = payload, status, error, duration_ms, utcnow()
            row.n_items = len(payload.get("items", [])) if isinstance(payload, dict) and isinstance(payload.get("items"), list) else None
            row.history_hours = (payload.get("history_days") * 24) if isinstance(payload, dict) and isinstance(payload.get("history_days"), (int, float)) else None
    except Exception:  # noqa: BLE001 - persistence is best-effort
        log.exception("could not persist analytics result %s", kind)


def load_db(kind: str, scope_key: str, ph: str) -> Optional[dict]:
    try:
        with session_scope() as db:
            row = db.query(AnalyticsResult).filter_by(kind=kind, scope_key=scope_key, params_hash=ph, status="ok").one_or_none()
            if row is None or row.payload is None:
                return None
            return {"payload": row.payload, "computed_at": row.computed_at}
    except Exception:  # noqa: BLE001
        return None


def status_rows() -> list[dict]:
    with session_scope() as db:
        rows = db.query(AnalyticsResult).order_by(AnalyticsResult.computed_at.desc()).limit(50).all()
        return [{"kind": r.kind, "scope": r.scope_key, "status": r.status, "error": r.error, "n_items": r.n_items, "history_hours": r.history_hours,
                 "duration_ms": r.duration_ms, "computed_at": r.computed_at.isoformat()} for r in rows]
