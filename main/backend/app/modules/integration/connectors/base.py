"""Connector framework: BaseConnector interface, REST client with latency tracking, status bookkeeping.

A connector row (`integration_connectors`) has `config.adapter` selecting the Python adapter; `config.base_url` /
`config.api_key` override the global `integration.sim.*` settings so any REST system that exposes the same shapes
can be plugged in."""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator

import httpx
from sqlalchemy import select

from app.core import settings_service as ss
from app.core.db import session_scope
from app.modules.integration.models import IntegrationConnector

log = logging.getLogger("integ.connectors")

# global API response-time window (ms) for the dashboard (p50/p95) — REST calls to external systems
_api_lat: deque[tuple[float, float]] = deque(maxlen=2000)  # (monotonic_ts, ms)
_lat_lock = threading.Lock()


def record_latency(ms: float) -> None:
    with _lat_lock:
        _api_lat.append((time.monotonic(), ms))


def latency_percentiles(window_s: float = 300.0) -> dict[str, float | None]:
    now = time.monotonic()
    with _lat_lock:
        vals = sorted(ms for t, ms in _api_lat if now - t <= window_s)
    if not vals:
        return {"p50": None, "p95": None, "n": 0}
    pick = lambda q: vals[min(len(vals) - 1, int(q * (len(vals) - 1) + 0.5))]  # noqa: E731
    return {"p50": round(pick(0.50), 1), "p95": round(pick(0.95), 1), "n": len(vals)}


@dataclass
class RunResult:
    read: int = 0
    ok: int = 0
    failed: int = 0
    detail: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    @property
    def status(self) -> str:
        if self.error and self.ok == 0:
            return "failed"
        return "partial" if (self.failed or self.error) else "ok"


class ExternalSystemError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def global_sim_settings() -> dict[str, Any]:
    return {
        "base_url": str(ss.get_setting("integration.sim.base_url", "http://127.0.0.1:8001/api/v1")).rstrip("/"),
        "api_key": ss.get_setting("integration.sim.api_key", "sim-demo-key-change-me"),
        "mqtt_host": ss.get_setting("integration.mqtt.host", "127.0.0.1"),
        "mqtt_port": int(ss.get_setting("integration.mqtt.port", 1883)),
        "mqtt_user": ss.get_setting("integration.mqtt.user", "") or None,
        "mqtt_password": ss.get_setting("integration.mqtt.password", "") or None,
    }


class RestClient:
    """Thin httpx wrapper: auth header, timing, error normalisation. Thread-safe (httpx.Client is)."""

    def __init__(self, base_url: str, api_key: str | None, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.headers = {"X-API-Key": api_key} if api_key else {}
        self._c = httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0), headers=self.headers)
        self._n, self._total_ms = 0, 0.0

    @property
    def avg_ms(self) -> float | None:
        """Mean response time of the calls made through this client (the connector's API latency, not job duration)."""
        return round(self._total_ms / self._n, 1) if self._n else None

    def _note(self, ms: float) -> None:
        self._n += 1
        self._total_ms += ms
        record_latency(ms)

    def close(self) -> None:
        self._c.close()

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        t0 = time.perf_counter()
        try:
            r = self._c.request(method, url, **kw)
        except httpx.HTTPError as e:
            self._note((time.perf_counter() - t0) * 1000)
            raise ExternalSystemError(f"{type(e).__name__}: {e}") from e
        self._note((time.perf_counter() - t0) * 1000)
        return r

    def get_json(self, path: str, params: dict | None = None) -> Any:
        r = self._req("GET", path, params=params)
        if r.status_code >= 400:
            raise ExternalSystemError(f"GET {path} → HTTP {r.status_code}: {r.text[:200]}", r.status_code)
        return r.json()

    def post_json(self, path: str, body: Any, headers: dict | None = None) -> httpx.Response:
        return self._req("POST", path, json=body, headers=headers)

    def paged(self, path: str, params: dict | None = None, page: int = 1000, max_items: int = 200_000) -> Iterator[dict]:
        """Iterate list endpoints returning {items,total,limit,offset}."""
        offset, n = 0, 0
        while n < max_items:
            data = self.get_json(path, {**(params or {}), "limit": page, "offset": offset})
            items = data.get("items", [])
            yield from items
            n += len(items)
            total = data.get("total")
            offset += len(items)
            if not items or (total is not None and offset >= total) or len(items) < page and total is None:
                break

    def stream_ndjson(self, path: str, params: dict | None = None) -> Iterator[dict]:
        import json

        url = f"{self.base_url}{path}"
        t0 = time.perf_counter()
        try:
            with self._c.stream("GET", url, params=params, timeout=httpx.Timeout(600.0, connect=5.0)) as r:
                if r.status_code >= 400:
                    r.read()
                    raise ExternalSystemError(f"GET {path} → HTTP {r.status_code}: {r.text[:200]}", r.status_code)
                self._note((time.perf_counter() - t0) * 1000)  # time to first byte
                for line in r.iter_lines():
                    if line:
                        yield json.loads(line)
        except httpx.HTTPError as e:
            raise ExternalSystemError(f"{type(e).__name__}: {e}") from e


# ---------------------------------------------------------------- connector rows & status
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def connector_config(row: IntegrationConnector) -> dict[str, Any]:
    g = global_sim_settings()
    cfg = dict(row.config or {})
    cfg.setdefault("base_url", g["base_url"])
    cfg.setdefault("api_key", g["api_key"])
    return cfg


def touch_connector(key: str, *, ok: bool | None = None, error: str | None = None, detail: str | None = None,
                    records_in: int = 0, records_failed: int = 0, records_out: int = 0, latency_ms: float | None = None,
                    status: str | None = None) -> None:
    """Update status/counters of a connector (never raises)."""
    try:
        with session_scope() as db:
            c = db.scalar(select(IntegrationConnector).where(IntegrationConnector.key == key))
            if c is None:
                return
            now = utcnow()
            c.last_attempt_at = now
            if ok is True:
                c.last_success_at = now
                c.status = status or "connected"
                c.status_detail = detail
                c.last_error = None if status is None else c.last_error
            elif ok is False:
                c.last_error, c.last_error_at = error, now
                c.status = status or "error"
                c.status_detail = detail or error
            elif status:
                c.status, c.status_detail = status, detail
            c.records_in = (c.records_in or 0) + records_in
            c.records_failed = (c.records_failed or 0) + records_failed
            c.records_out = (c.records_out or 0) + records_out
            if latency_ms is not None:
                c.avg_latency_ms = latency_ms if c.avg_latency_ms is None else round(0.8 * c.avg_latency_ms + 0.2 * latency_ms, 2)
    except Exception:  # noqa: BLE001
        log.exception("could not update connector %s", key)


class BaseConnector:
    """Interface implemented by every adapter. Methods not supported by an adapter raise NotImplementedError."""

    adapter = "base"
    system = ""
    supports = frozenset()  # subset of {"sync_master","pull","subscribe","push"}

    def __init__(self, row: IntegrationConnector):
        self.key = row.key
        self.row_id = row.id
        self.cfg = connector_config(row)
        self.client = RestClient(self.cfg["base_url"], self.cfg.get("api_key"), float(self.cfg.get("timeout_s", 60)))

    def close(self) -> None:
        self.client.close()

    # ---- interface
    def test_connection(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            self._probe()
            ms = (time.perf_counter() - t0) * 1000
            return {"ok": True, "latency_ms": round(ms, 1), "detail": f"{self.cfg['base_url']} reachable"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "detail": str(e)}

    def _probe(self) -> None:  # override with a cheap authenticated GET
        self.client.get_json("/sim/status")

    def sync_master(self, db, actor) -> RunResult:  # noqa: ANN001
        raise NotImplementedError

    def pull(self, db, since: str | None = None) -> RunResult:  # noqa: ANN001
        raise NotImplementedError

    def subscribe(self) -> None:
        raise NotImplementedError

    def push(self, body: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError
