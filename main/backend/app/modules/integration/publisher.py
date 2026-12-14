"""Outbound publisher — AI insights / alerts / recommendations → external DISCOM systems (bidirectional integration).

    from app.modules.integration.publisher import publish_insight
    results = publish_insight(kind="overload_prediction", severity="high", asset_id="DT-0042",
                              asset_type="distribution_transformer", title="…", summary="…",
                              recommendation={...}, evidence={...}, generated_by="agent:grid_monitoring",
                              approved_by="operator", approval_ref="APR-…", correlation_id="run-…")

Contract (docs/04 §9): every message carries an idempotent `message_id`; the receiver must answer with an ack whose
`stored` is true and whose `checksum` equals the SHA-256 of the canonical JSON of the body WE SENT. A message is only
marked `acked` when all of that verifies — if the target is unreachable / rejects / returns a wrong checksum the log row
is `failed` (never a faked success). Transient failures (5xx, 429, timeouts) are retried with exponential back-off.
`publish_insight` never raises; it returns one `PublishResult` per target system (and per protocol)."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import select

from app.core import settings_service as ss
from app.core.bus import bus
from app.core.db import session_scope
from app.core.ws_hub import hub
from app.modules.integration.connectors import sim as adapters
from app.modules.integration.connectors.base import ExternalSystemError, touch_connector
from app.modules.integration.models import IntegrationConnector, IntegrationMessage, IntegrationRoute

log = logging.getLogger("integ.publisher")

SEVERITIES = ("info", "low", "medium", "high", "critical")
TARGET_SYSTEMS = ("SCADA", "OMS", "GIS", "MDMS", "ERP", "ASSET", "BILLING")
SYSTEM_TO_CONNECTOR = {"SCADA": "scada", "OMS": "oms", "GIS": "gis", "MDMS": "ami", "ERP": "erp", "ASSET": "assetmgmt", "BILLING": "billing"}
KINDS = ("alert", "overload_prediction", "fault_detection", "voltage_violation", "power_loss", "asset_health", "recommendation",
         "agent_report", "restoration_plan")
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="publish")


@dataclass
class PublishResult:
    message_id: str
    log_id: int | None
    target_system: str
    protocol: str
    status: str  # acked | failed
    verified: bool = False
    attempts: int = 0
    latency_ms: float | None = None
    receipt_id: str | None = None
    ack: dict[str, Any] | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- body / checksum
def canonical_json(body: Any) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def body_checksum(body: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# The outbound schema (docs/04 §insight inbox) only knows these three labels. Alerts raised by threshold rules / SCADA alarms carry
# the internal label "measured" (the trigger is a measured value); on the wire they are a platform-derived ("calculated") insight, and the
# original label is kept in `evidence.source_data_class` so provenance is not lost. (Before this mapping the receivers answered HTTP 422
# for every rule-based alert, so those were never delivered.)
OUTBOUND_DATA_CLASSES = ("ai_inferred", "calculated", "forecast")


def outbound_data_class(data_class: str | None, evidence: dict | None) -> tuple[str, dict]:
    ev = dict(evidence or {})
    dc = (data_class or "ai_inferred").lower()
    if dc in OUTBOUND_DATA_CLASSES:
        return dc, ev
    ev.setdefault("source_data_class", dc)
    return "calculated", ev


def build_body(*, target_system: str, kind: str, severity: str, asset_id: str | None, asset_type: str | None, title: str, summary: str,
               recommendation: dict | None, evidence: dict | None, data_class: str, generated_by: str, approved_by: str | None,
               approval_ref: str | None, correlation_id: str | None, message_id: str | None = None) -> dict[str, Any]:
    data_class, evidence = outbound_data_class(data_class, evidence)
    return {
        "message_id": message_id or str(uuid.uuid4()), "correlation_id": correlation_id, "target_system": target_system,
        "kind": kind, "severity": severity, "asset_id": asset_id, "asset_type": asset_type, "title": title, "summary": summary,
        "recommendation": recommendation or {}, "evidence": evidence or {}, "data_class": data_class, "generated_at": _now(),
        "generated_by": generated_by, "approved_by": approved_by, "approval_ref": approval_ref, "schema_version": "1.0",
    }


# ---------------------------------------------------------------- routing
def _sev_rank(s: str | None) -> int:
    return SEVERITIES.index(s) if s in SEVERITIES else 0


def resolve_targets(kind: str, severity: str, targets: Iterable[Any] | None = None) -> list[tuple[str, str]]:
    """→ [(TARGET_SYSTEM, protocol)] from explicit `targets` or the editable `integration_routes` table."""
    if targets:
        out = []
        for t in targets:
            sysname, proto = (t if isinstance(t, (tuple, list)) else (t, "rest"))
            out.append((str(sysname).upper(), proto))
        return out
    with session_scope() as db:
        rows = db.scalars(select(IntegrationRoute).where(IntegrationRoute.enabled.is_(True))).all()
        chosen: dict[str, str] = {}
        for r in rows:
            if r.kind in (kind, "*") and _sev_rank(severity) >= _sev_rank(r.min_severity):
                prev = chosen.get(r.target_system)
                chosen[r.target_system] = "both" if prev and prev != r.protocol else r.protocol
    pairs = list(chosen.items()) or [("SCADA", "rest")]
    return pairs


# ---------------------------------------------------------------- delivery
def _setting(key: str, default: float) -> float:
    try:
        return float(ss.get_setting(key, default))
    except Exception:  # noqa: BLE001
        return default


def _connector_for(system: str) -> IntegrationConnector | None:
    want = SYSTEM_TO_CONNECTOR.get(system)
    with session_scope() as db:
        rows = db.scalars(select(IntegrationConnector).where(IntegrationConnector.system == want, IntegrationConnector.protocol == "rest")
                          .order_by(IntegrationConnector.id)).all()
        for r in rows:
            db.expunge(r)
        return rows[0] if rows else None


def _update(log_id: int, **fields: Any) -> None:
    with session_scope() as db:
        m = db.get(IntegrationMessage, log_id)
        if m is not None:
            for k, v in fields.items():
                setattr(m, k, v)


def _announce(log_id: int, res: PublishResult, body: dict) -> None:
    payload = {"id": log_id, "message_id": res.message_id, "target_system": res.target_system, "protocol": res.protocol, "status": res.status,
               "verified": res.verified, "attempts": res.attempts, "latency_ms": res.latency_ms, "receipt_id": res.receipt_id,
               "kind": body.get("kind"), "asset_id": body.get("asset_id"), "title": body.get("title"), "error": res.error}
    hub.publish("integration", {"type": "message_acked" if res.status == "acked" else "message_failed", "message": payload})
    if res.status == "acked":
        bus.publish("integration.acked", {**payload, "ack": res.ack})


def _deliver_rest(log_id: int, body: dict[str, Any], system: str, max_attempts: int, backoff: float) -> PublishResult:
    expected = body_checksum(body)
    res = PublishResult(message_id=body["message_id"], log_id=log_id, target_system=system, protocol="rest", status="failed")
    row = _connector_for(system)
    attempts_log: list[dict[str, Any]] = []
    if row is None or not row.enabled:
        res.error = f"no enabled REST connector for target system {system}"
        _update(log_id, status="failed", error=res.error, attempts=0, verified=False)
        return res
    connector = adapters.build(row)
    _update(log_id, connector_key=row.key)
    try:
        for n in range(1, max_attempts + 1):
            res.attempts = n
            t0 = time.perf_counter()
            entry: dict[str, Any] = {"n": n, "at": _now()}
            retryable, error, http = True, None, None
            try:
                out = connector.push(body)
                http, ack = out["http_status"], out["body"]
                entry.update(http=http, latency_ms=out["latency_ms"])
                res.latency_ms = out["latency_ms"]
                _update(log_id, endpoint=out["endpoint"], http_status=http, response_body=ack, latency_ms=res.latency_ms)
                if 200 <= http < 300 and isinstance(ack, dict) and ack.get("ack") is True:
                    problems = []
                    if ack.get("stored") is not True:
                        problems.append("receiver did not report stored=true")
                    if ack.get("checksum") != expected:
                        problems.append(f"checksum mismatch (sent {expected[:23]}…, receiver {str(ack.get('checksum'))[:23]}…)")
                    if ack.get("message_id") not in (None, body["message_id"]):
                        problems.append("ack message_id differs")
                    res.ack, res.receipt_id = ack, ack.get("receipt_id")
                    if not problems:
                        res.status, res.verified, res.error = "acked", True, None
                        entry["status"] = "acked"
                        attempts_log.append(entry)
                        _update(log_id, status="acked", verified=True, receipt_id=res.receipt_id, ack_checksum=ack.get("checksum"),
                                request_checksum=expected, acked_at=datetime.now(timezone.utc), attempts=n, attempt_log=attempts_log, error=None)
                        return res
                    error, retryable = "; ".join(problems), False  # integrity problem: not a transient failure
                    _update(log_id, ack_checksum=ack.get("checksum"), receipt_id=res.receipt_id, verified=False)
                elif http in (429,) or http >= 500:
                    error = f"HTTP {http}: {str(ack)[:200]}"
                else:
                    error, retryable = f"HTTP {http}: {str(ack)[:300]}", False  # 4xx: validation/auth — retrying cannot help
            except ExternalSystemError as e:
                error = str(e)
                entry["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            entry.update(status="failed", error=error)
            attempts_log.append(entry)
            res.error = error
            if not retryable or n == max_attempts:
                break
            _update(log_id, status="retrying", attempts=n, error=error, attempt_log=attempts_log)
            time.sleep(backoff * (2 ** (n - 1)))
        _update(log_id, status="failed", verified=False, attempts=res.attempts, error=res.error, attempt_log=attempts_log, request_checksum=expected)
        return res
    finally:
        connector.close()


def _deliver_mqtt(log_id: int, body: dict[str, Any], system: str, timeout_s: float) -> PublishResult:
    from app.modules.ingestion.mqtt_hub import mqtt_hub

    expected = body_checksum(body)
    res = PublishResult(message_id=body["message_id"], log_id=log_id, target_system=system, protocol="mqtt", status="failed", attempts=1)
    topic, ack_topic = f"{mqtt_hub.prefix}/ai-insights", f"{mqtt_hub.prefix}/ai-insights/ack"
    waiter = _AckWaiter(body["message_id"])
    _ack_waiters[body["message_id"]] = waiter
    t0 = time.perf_counter()
    try:
        _ensure_ack_handler()
        if not mqtt_hub.publish(topic, body, qos=1):
            res.error = "MQTT broker not connected"
        elif not waiter.event.wait(timeout_s):
            res.error = f"no ack on {ack_topic} within {timeout_s:g}s"
        else:
            ack = waiter.ack or {}
            res.ack, res.receipt_id = ack, ack.get("receipt_id")
            problems = []
            if ack.get("ack") is not True or ack.get("stored") is not True:
                problems.append("receiver did not confirm storage")
            if ack.get("checksum") != expected:
                problems.append("checksum mismatch")
            if problems:
                res.error = "; ".join(problems)
            else:
                res.status, res.verified = "acked", True
        res.latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        _update(log_id, status=res.status, verified=res.verified, endpoint=topic, response_body=res.ack, receipt_id=res.receipt_id,
                ack_checksum=(res.ack or {}).get("checksum"), request_checksum=expected, latency_ms=res.latency_ms, attempts=1,
                error=res.error, acked_at=datetime.now(timezone.utc) if res.status == "acked" else None,
                attempt_log=[{"n": 1, "at": _now(), "status": res.status, "latency_ms": res.latency_ms, "error": res.error}])
        return res
    finally:
        _ack_waiters.pop(body["message_id"], None)


class _AckWaiter:
    def __init__(self, message_id: str) -> None:
        self.message_id, self.event, self.ack = message_id, threading.Event(), None


_ack_waiters: dict[str, _AckWaiter] = {}
_ack_handler_installed = False


def _ensure_ack_handler() -> None:
    global _ack_handler_installed
    if _ack_handler_installed:
        return
    from app.modules.ingestion.mqtt_hub import mqtt_hub

    def on_ack(topic: str, body: dict) -> None:
        w = _ack_waiters.get(str((body or {}).get("message_id")))
        if w is not None:
            w.ack = body
            w.event.set()

    mqtt_hub.add_handler(f"{mqtt_hub.prefix}/ai-insights/ack", on_ack)
    _ack_handler_installed = True


def _new_log(body: dict, system: str, protocol: str, by: str | None) -> int:
    with session_scope() as db:
        m = IntegrationMessage(direction="outbound", system=system, protocol=protocol, message_id=body["message_id"], correlation_id=body.get("correlation_id"),
                               kind=body.get("kind"), severity=body.get("severity"), asset_id=body.get("asset_id"), title=(body.get("title") or "")[:300],
                               status="sending", request_body=body, request_checksum=body_checksum(body), created_by=by,
                               connector_key=None)
        db.add(m)
        db.flush()
        return m.id


def _run_delivery(log_id: int, body: dict, system: str, protocol: str) -> PublishResult:
    attempts = int(_setting("integration.outbound.max_attempts", 3))
    backoff = _setting("integration.outbound.backoff_s", 1.0)
    try:
        if protocol == "mqtt":
            res = _deliver_mqtt(log_id, body, system, _setting("integration.outbound.mqtt_ack_timeout_s", 5.0))
        else:
            res = _deliver_rest(log_id, body, system, max(1, attempts), backoff)
    except Exception as e:  # noqa: BLE001 — publisher must never raise
        log.exception("publish failed unexpectedly")
        res = PublishResult(message_id=body["message_id"], log_id=log_id, target_system=system, protocol=protocol, status="failed", error=f"{type(e).__name__}: {e}")
        _update(log_id, status="failed", error=res.error)
    conn = _connector_for(system)
    if conn is not None:
        touch_connector(conn.key, ok=res.status == "acked", error=res.error, records_out=1 if res.status == "acked" else 0,
                        records_failed=0 if res.status == "acked" else 1, latency_ms=res.latency_ms, status=None if res.status == "acked" else "degraded")
    _announce(log_id, res, body)
    return res


# ---------------------------------------------------------------- public API
def publish_insight(*, kind: str, severity: str, asset_id: str | None, asset_type: str | None, title: str, summary: str,
                    recommendation: dict | None = None, evidence: dict | None = None, data_class: str = "ai_inferred",
                    generated_by: str, approved_by: str | None = None, approval_ref: str | None = None,
                    correlation_id: str | None = None, targets: Iterable[Any] | None = None, created_by: str | None = None) -> list[PublishResult]:
    """Publish one insight to every routed target system. Blocks until each delivery is acked/failed; never raises."""
    results: list[PublishResult] = []
    try:
        pairs = resolve_targets(kind, severity, targets)
    except Exception as e:  # noqa: BLE001
        log.exception("route resolution failed")
        return [PublishResult(message_id="", log_id=None, target_system="?", protocol="rest", status="failed", error=f"route resolution failed: {e}")]
    for system, proto in pairs:
        for protocol in (("rest", "mqtt") if proto == "both" else (proto,)):
            try:
                body = build_body(target_system=system, kind=kind, severity=severity, asset_id=asset_id, asset_type=asset_type, title=title, summary=summary,
                                  recommendation=recommendation, evidence=evidence, data_class=data_class, generated_by=generated_by,
                                  approved_by=approved_by, approval_ref=approval_ref, correlation_id=correlation_id)
                log_id = _new_log(body, system, protocol, created_by or approved_by or generated_by)
                results.append(_run_delivery(log_id, body, system, protocol))
            except Exception as e:  # noqa: BLE001
                log.exception("publish_insight target %s failed", system)
                results.append(PublishResult(message_id="", log_id=None, target_system=system, protocol=protocol, status="failed", error=f"{type(e).__name__}: {e}"))
    return results


def publish_insight_async(**kwargs: Any) -> Future:
    """Fire-and-track variant for callers that must not block (alert engine). Returns a Future[list[PublishResult]]."""
    return _pool.submit(publish_insight, **kwargs)


def retry_message(log_id: int) -> PublishResult | None:
    """Re-send a failed outbound message with the SAME message_id (receiver idempotency prevents duplicates)."""
    with session_scope() as db:
        m = db.get(IntegrationMessage, log_id)
        if m is None or m.direction != "outbound":
            return None
        body, system, protocol = dict(m.request_body or {}), m.system, m.protocol
        if body.get("data_class") not in OUTBOUND_DATA_CLASSES:  # messages built before the label mapping existed (rejected 422 by receivers)
            body["data_class"], body["evidence"] = outbound_data_class(body.get("data_class"), body.get("evidence"))
            m.request_body, m.request_checksum = body, body_checksum(body)
        m.status, m.error = "sending", None
    if not body:
        return None
    return _run_delivery(log_id, body, system, protocol)
