"""Receivers: the simulated external SCADA/OMS/GIS/MDMS… systems that RECEIVE AI insights from the main platform.

Every accepted message is persisted to `received_insights` (nothing is faked): the ack carries the receipt id and a SHA-256 of the
canonical JSON of the body so the sender can verify what was stored.
canonical(body) = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select

from . import models as m
from .db import session_scope

TARGETS = ("SCADA", "OMS", "GIS", "MDMS", "ERP", "ASSET", "BILLING")
KINDS = ("alert", "overload_prediction", "fault_detection", "voltage_violation", "power_loss", "asset_health", "recommendation",
         "agent_report", "restoration_plan")
ALIAS_TARGET = {"scada": "SCADA", "oms": "OMS", "gis": "GIS", "ami": "MDMS", "erp": "ERP", "assetmgmt": "ASSET", "billing": "BILLING"}


class InsightIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    message_id: str = Field(min_length=8, max_length=64)
    correlation_id: str | None = None
    target_system: Literal["SCADA", "OMS", "GIS", "MDMS", "ERP", "ASSET", "BILLING"]
    kind: Literal["alert", "overload_prediction", "fault_detection", "voltage_violation", "power_loss", "asset_health", "recommendation",
                  "agent_report", "restoration_plan"]
    severity: Literal["info", "low", "medium", "high", "critical"] = "info"
    asset_id: str | None = None
    asset_type: str | None = None
    title: str = Field(min_length=1, max_length=300)
    summary: str | None = None
    recommendation: dict | None = None
    evidence: dict | None = None
    data_class: Literal["ai_inferred", "calculated", "forecast"] = "ai_inferred"
    generated_at: datetime | None = None
    generated_by: str | None = None
    approved_by: str | None = None
    approval_ref: str | None = None
    schema_version: str = "1.0"


def canonical(body: dict) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def checksum(body: dict) -> str:
    return "sha256:" + hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()


class ReceiverError(Exception):
    def __init__(self, status: int, detail):
        self.status, self.detail = status, detail


class Receivers:
    def __init__(self):
        self.mode = "normal"
        self.n = 0
        self.delay_ms = 0
        self._lock = threading.Lock()
        self._counter = 0
        self._day = None
        self.rejected: dict[str, int] = {}
        self.accepted_session = 0

    # fault injection ---------------------------------------------------------------------------
    def configure(self, mode: str, n: int | None = None, delay_ms: int | None = None) -> dict:
        if mode not in ("normal", "reject_next_n", "offline", "slow"):
            raise ReceiverError(422, "mode must be normal|reject_next_n|offline|slow")
        with self._lock:
            self.mode = mode
            self.n = int(n or 0) if mode == "reject_next_n" else 0
            self.delay_ms = int(delay_ms or 0) if mode == "slow" else 0
        return self.config()

    def config(self) -> dict:
        return {"mode": self.mode, "n": self.n, "delay_ms": self.delay_ms}

    # core --------------------------------------------------------------------------------------
    def _next_receipt(self, db) -> str:
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        with self._lock:
            if self._day != today:
                self._day = today
                self._counter = db.execute(select(func.count()).select_from(m.ReceivedInsight)
                                           .where(m.ReceivedInsight.receipt_id.like(f"RCP-{today}-%"))).scalar_one()
            self._counter += 1
            return f"RCP-{today}-{self._counter:06d}"

    def process(self, body: dict, channel: str = "rest", sender: str | None = None, target_override: str | None = None) -> dict:
        t0 = time.perf_counter()
        with self._lock:
            mode, reject = self.mode, (self.mode == "reject_next_n" and self.n > 0)
            if reject:
                self.n -= 1
                if self.n == 0:
                    self.mode = "normal"
        if mode == "offline":
            self._count_reject(target_override or (body or {}).get("target_system") or "?")
            raise ReceiverError(503, "receiver offline (fault injection)")
        if reject:
            self._count_reject(target_override or (body or {}).get("target_system") or "?")
            raise ReceiverError(500, "receiver rejected message (fault injection reject_next_n)")
        if mode == "slow" and self.delay_ms:
            time.sleep(self.delay_ms / 1000.0)
        if not isinstance(body, dict):
            raise ReceiverError(422, [{"loc": ["body"], "msg": "JSON object required"}])
        candidate = dict(body)
        if target_override and "target_system" not in candidate:
            candidate["target_system"] = target_override
        try:
            msg = InsightIn.model_validate(candidate)
        except ValidationError as e:
            self._count_reject(candidate.get("target_system") or "?")
            raise ReceiverError(422, json.loads(e.json()))
        if target_override and msg.target_system != target_override:
            self._count_reject(msg.target_system)
            raise ReceiverError(422, [{"loc": ["target_system"], "msg": f"this inbox only accepts {target_override}"}])
        csum = checksum(body)
        with session_scope() as db:
            existing = db.execute(select(m.ReceivedInsight).where(m.ReceivedInsight.message_id == msg.message_id)).scalar_one_or_none()
            if existing:
                return self._ack(existing, duplicate=True, latency=(time.perf_counter() - t0) * 1000)
            rid = self._next_receipt(db)
            row = m.ReceivedInsight(
                receipt_id=rid, message_id=msg.message_id, received_at=datetime.now(timezone.utc), target_system=msg.target_system, kind=msg.kind,
                severity=msg.severity, asset_id=msg.asset_id, title=msg.title, summary=msg.summary, correlation_id=msg.correlation_id,
                channel=channel, checksum=csum, latency_ms=None, sender=sender, body=body)
            row.latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            db.add(row)
            db.flush()
            self.accepted_session += 1
            return self._ack(row, duplicate=False, latency=row.latency_ms)

    @staticmethod
    def _ack(row: m.ReceivedInsight, duplicate: bool, latency: float) -> dict:
        return {"ack": True, "receipt_id": row.receipt_id, "message_id": row.message_id, "target_system": row.target_system, "stored": True,
                "duplicate": duplicate, "received_at": row.received_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "checksum": row.checksum,
                "latency_ms": round(latency, 3)}

    def _count_reject(self, system: str) -> None:
        self.rejected[system] = self.rejected.get(system, 0) + 1

    # queries -----------------------------------------------------------------------------------
    @staticmethod
    def row_public(r: m.ReceivedInsight, full: bool = False) -> dict:
        d = {"receipt_id": r.receipt_id, "message_id": r.message_id, "received_at": r.received_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "target_system": r.target_system, "kind": r.kind, "severity": r.severity, "asset_id": r.asset_id, "title": r.title,
             "summary": r.summary, "correlation_id": r.correlation_id, "channel": r.channel, "checksum": r.checksum, "latency_ms": r.latency_ms,
             "sender": r.sender}
        if full:
            d["body"] = r.body
        return d

    def stats(self, db) -> dict:
        rows = db.execute(select(m.ReceivedInsight.target_system, func.count(), func.max(m.ReceivedInsight.received_at),
                                 func.avg(m.ReceivedInsight.latency_ms)).group_by(m.ReceivedInsight.target_system)).all()
        per = {t: {"received": 0, "rejected": self.rejected.get(t, 0), "last_received_at": None, "avg_latency_ms": None} for t in TARGETS}
        for t, c, last, avg in rows:
            per[t].update(received=c, last_received_at=last.strftime("%Y-%m-%dT%H:%M:%SZ") if last else None,
                          avg_latency_ms=round(float(avg), 3) if avg is not None else None)
        total = sum(v["received"] for v in per.values())
        return {"total_received": total, "total_rejected": sum(self.rejected.values()), "per_system": per, "receiver_config": self.config()}
