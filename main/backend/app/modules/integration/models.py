"""Integration Hub tables (INTEG). Documented in docs/03 §4."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import BigInteger, Boolean, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow

SYSTEMS = ("gis", "scada", "ami", "oms", "billing", "erp", "assetmgmt")
PROTOCOLS = ("rest", "mqtt", "ws", "csv")


class IntegrationConnector(Base):
    __tablename__ = "integration_connectors"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    system: Mapped[str] = mapped_column(String(16), index=True)  # gis|scada|ami|oms|billing|erp|assetmgmt
    protocol: Mapped[str] = mapped_column(String(8))  # rest|mqtt|ws|csv
    direction: Mapped[str] = mapped_column(String(16), default="inbound")  # inbound|outbound|bidirectional
    description: Mapped[Optional[str]] = mapped_column(Text)
    config: Mapped[Optional[Any]] = mapped_column(JSONType)  # base_url/endpoints/topics/poll_interval_s/inbox_path…
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(12), default="never")  # connected|degraded|error|disabled|never
    status_detail: Mapped[Optional[str]] = mapped_column(Text)
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    last_error_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    records_in: Mapped[int] = mapped_column(BigInteger, default=0)
    records_failed: Mapped[int] = mapped_column(BigInteger, default=0)
    records_out: Mapped[int] = mapped_column(BigInteger, default=0)
    avg_latency_ms: Mapped[Optional[float]] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class IntegrationMapping(Base):
    """Field mapping rule. entity ∈ telemetry|asset|consumer|event|alarm|csv:<entity>|custom."""

    __tablename__ = "integration_mappings"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    connector_key: Mapped[Optional[str]] = mapped_column(String(48), index=True)  # null = applies to all connectors
    entity: Mapped[str] = mapped_column(String(32), index=True)
    source_field: Mapped[str] = mapped_column(String(128))  # dotted path allowed
    target_field: Mapped[str] = mapped_column(String(128))
    transform: Mapped[str] = mapped_column(String(16), default="none")
    params: Mapped[Optional[Any]] = mapped_column(JSONType)
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class IntegrationRun(Base):
    __tablename__ = "integration_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    connector_key: Mapped[Optional[str]] = mapped_column(String(48), index=True)
    kind: Mapped[str] = mapped_column(String(24), index=True)  # sync_master|poll|backfill|csv_import|test_connection|ingest
    started_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    status: Mapped[str] = mapped_column(String(12), default="running")  # running|ok|partial|failed
    records_read: Mapped[int] = mapped_column(Integer, default=0)
    records_ok: Mapped[int] = mapped_column(Integer, default=0)
    records_failed: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[Optional[float]] = mapped_column(Float)
    triggered_by: Mapped[Optional[str]] = mapped_column(String(64))
    detail: Mapped[Optional[Any]] = mapped_column(JSONType)
    error: Mapped[Optional[str]] = mapped_column(Text)


class IntegrationMessage(Base):
    """Request/response log. Outbound = AI insights etc. pushed to external systems (with ack verification);
    inbound = discrete pushes received through the generic ingest API / CSV imports (telemetry streams are counted in
    `ingestion_samples`, not logged one by one)."""

    __tablename__ = "integration_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(8), index=True)  # inbound|outbound
    system: Mapped[str] = mapped_column(String(16), index=True)  # SCADA|OMS|GIS|MDMS|ERP|ASSET|BILLING (target) or inbound system
    connector_key: Mapped[Optional[str]] = mapped_column(String(48))
    protocol: Mapped[str] = mapped_column(String(8), default="rest")
    endpoint: Mapped[Optional[str]] = mapped_column(String(300))  # URL or MQTT topic
    message_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    kind: Mapped[Optional[str]] = mapped_column(String(32), index=True)
    severity: Mapped[Optional[str]] = mapped_column(String(12))
    asset_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    title: Mapped[Optional[str]] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)  # queued|sending|retrying|acked|failed|received|rejected
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[Optional[float]] = mapped_column(Float)
    http_status: Mapped[Optional[int]] = mapped_column(Integer)
    request_body: Mapped[Optional[Any]] = mapped_column(JSONType)
    response_body: Mapped[Optional[Any]] = mapped_column(JSONType)
    request_checksum: Mapped[Optional[str]] = mapped_column(String(80))
    ack_checksum: Mapped[Optional[str]] = mapped_column(String(80))
    verified: Mapped[Optional[bool]] = mapped_column(Boolean)  # ack present AND stored AND checksum matches
    receipt_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    error: Mapped[Optional[str]] = mapped_column(Text)
    attempt_log: Mapped[Optional[Any]] = mapped_column(JSONType)  # [{n, at, status, http, latency_ms, error}]
    created_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
    acked_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)

    __table_args__ = (Index("ix_intmsg_dir_status", "direction", "status"),)


class IntegrationDeadLetter(Base):
    __tablename__ = "integration_dead_letters"
    id: Mapped[int] = mapped_column(primary_key=True)
    connector_key: Mapped[Optional[str]] = mapped_column(String(48), index=True)
    system: Mapped[Optional[str]] = mapped_column(String(16))
    entity: Mapped[str] = mapped_column(String(32), index=True)
    reason: Mapped[str] = mapped_column(Text)
    payload: Mapped[Optional[Any]] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)  # open|replayed|discarded
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)


class IntegrationRoute(Base):
    """Which external systems receive which insight kinds (editable)."""

    __tablename__ = "integration_routes"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(32), index=True)  # insight kind or '*'
    min_severity: Mapped[str] = mapped_column(String(12), default="info")
    target_system: Mapped[str] = mapped_column(String(16))  # SCADA|OMS|GIS|MDMS|ERP|ASSET|BILLING
    protocol: Mapped[str] = mapped_column(String(8), default="rest")  # rest|mqtt|both
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------- ingested external records
class ExternalEvent(Base):
    __tablename__ = "external_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(24))
    event_id: Mapped[int] = mapped_column(BigInteger)
    ts: Mapped[datetime] = mapped_column(TZDateTime, index=True)
    type: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[Optional[str]] = mapped_column(String(12))
    asset_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    title: Mapped[Optional[str]] = mapped_column(String(300))
    details: Mapped[Optional[Any]] = mapped_column(JSONType)
    received_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    __table_args__ = (UniqueConstraint("source", "event_id", name="uq_external_events"),)


class ExternalAlarm(Base):
    __tablename__ = "external_alarms"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(24))
    alarm_id: Mapped[int] = mapped_column(BigInteger)
    raised_at: Mapped[datetime] = mapped_column(TZDateTime, index=True)
    cleared_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    state: Mapped[str] = mapped_column(String(10), index=True)
    asset_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    type: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[Optional[str]] = mapped_column(String(12))
    value: Mapped[Optional[float]] = mapped_column(Float)
    threshold: Mapped[Optional[float]] = mapped_column(Float)
    unit: Mapped[Optional[str]] = mapped_column(String(12))
    message: Mapped[Optional[str]] = mapped_column(Text)
    acked: Mapped[bool] = mapped_column(Boolean, default=False)
    received_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
    __table_args__ = (UniqueConstraint("source", "alarm_id", name="uq_external_alarms"),)


class ExternalOutage(Base):
    """Outage records received from the OMS."""

    __tablename__ = "external_outages"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(24), default="OMS")
    outage_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    asset_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    feeder_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    substation_id: Mapped[Optional[str]] = mapped_column(String(64))
    scope_asset_id: Mapped[Optional[str]] = mapped_column(String(64))
    start_ts: Mapped[Optional[datetime]] = mapped_column(TZDateTime, index=True)
    end_ts: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    state: Mapped[Optional[str]] = mapped_column(String(12), index=True)
    cause: Mapped[Optional[str]] = mapped_column(String(200))
    restoration_method: Mapped[Optional[str]] = mapped_column(String(200))
    affected_consumers: Mapped[Optional[int]] = mapped_column(Integer)
    crew_status: Mapped[Optional[str]] = mapped_column(String(24))
    duration_s: Mapped[Optional[float]] = mapped_column(Float)
    synced_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class ExternalWorkOrder(Base):
    """Work orders received from the ERP."""

    __tablename__ = "external_work_orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    wo_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    asset_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    kind: Mapped[Optional[str]] = mapped_column(String(40))
    description: Mapped[Optional[str]] = mapped_column(Text)
    status: Mapped[Optional[str]] = mapped_column(String(16), index=True)
    priority: Mapped[Optional[str]] = mapped_column(String(12))
    created_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    closed_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    est_cost: Mapped[Optional[float]] = mapped_column(Float)
    synced_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class BillingRecord(Base):
    """Monthly billed vs metered energy per consumer (Billing/CIS + AMI) — basis of commercial-loss analytics."""

    __tablename__ = "billing_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    consumer_id: Mapped[str] = mapped_column(String(64), index=True)
    month: Mapped[str] = mapped_column(String(7), index=True)  # YYYY-MM
    meter_id: Mapped[Optional[str]] = mapped_column(String(64))
    category: Mapped[Optional[str]] = mapped_column(String(32))
    tariff: Mapped[Optional[str]] = mapped_column(String(32))
    dt_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    feeder_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    metered_kwh: Mapped[Optional[float]] = mapped_column(Float)
    billed_kwh: Mapped[Optional[float]] = mapped_column(Float)
    amount: Mapped[Optional[float]] = mapped_column(Float)
    currency: Mapped[Optional[str]] = mapped_column(String(40))
    partial: Mapped[bool] = mapped_column(Boolean, default=False)
    synced_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    __table_args__ = (UniqueConstraint("consumer_id", "month", name="uq_billing_consumer_month"),)


class IngestionSample(Base):
    """10-second ingestion statistics (drives the live ingestion-rate chart and 'records processed')."""

    __tablename__ = "ingestion_samples"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    received: Mapped[int] = mapped_column(Integer, default=0)
    stored_rows: Mapped[int] = mapped_column(Integer, default=0)
    latest_upserts: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    invalid: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    gaps: Mapped[int] = mapped_column(Integer, default=0)
    queue_depth: Mapped[int] = mapped_column(Integer, default=0)
    rate_per_s: Mapped[float] = mapped_column(Float, default=0.0)
    api_p50_ms: Mapped[Optional[float]] = mapped_column(Float)
    api_p95_ms: Mapped[Optional[float]] = mapped_column(Float)
