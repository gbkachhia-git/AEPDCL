"""SQLAlchemy models for the simulator's OWN database (discom_sim)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON, BigInteger, Boolean, Column, DateTime, Float, ForeignKey, Identity, Index, Integer, String, Table, Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# Names/units are fixed by docs/04 §3. Wide table keeps SQL simple.
VALUE_COLS: list[str] = [
    "v_r", "v_y", "v_b", "v_ll_kv", "v_pu", "v_hv_kv", "i_r", "i_y", "i_b", "i_avg_a", "freq_hz",
    "p_kw", "q_kvar", "s_kva", "pf", "energy_kwh", "energy_kvarh", "demand_kw", "thd_v_pct", "thd_i_pct",
    "loading_pct", "temp_c", "winding_temp_c", "tap_pos", "soc_pct", "irradiance_wm2", "module_temp_c",
    "ambient_temp_c", "availability_pct", "energy_export_kwh", "energy_charged_kwh", "i_unbalance_pct",
    "v_min_pu", "v_end_kv", "p_input_kw", "energy_input_kwh", "loss_kw",
]
BOOL_COLS: list[str] = ["supply_ok", "comm_ok"]

telemetry_history = Table(
    "telemetry_history", Base.metadata,
    Column("asset_id", String(48), primary_key=True),
    Column("ts", DateTime(timezone=True), primary_key=True),
    Column("asset_type", String(32), nullable=False),
    Column("quality", String(12), nullable=False, default="good"),
    *[Column(c, Float, nullable=True) for c in VALUE_COLS],
    *[Column(c, Boolean, nullable=True) for c in BOOL_COLS],
    Column("extra", JSONType, nullable=True),
    Index("ix_telemetry_history_type_ts", "asset_type", "ts"),
)


class SimConfig(Base):
    __tablename__ = "sim_config"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONType)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RuntimeState(Base):
    """Persisted runtime registers (energy counters, temps, SoC, taps, clock)."""
    __tablename__ = "runtime_state"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONType)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class OrgUnit(Base):
    __tablename__ = "org_units"
    unit_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    level: Mapped[str] = mapped_column(String(20))  # discom|region|zone|circle|division|subdivision
    parent_id: Mapped[str | None] = mapped_column(String(40), nullable=True)


class Asset(Base):
    __tablename__ = "assets"
    asset_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    asset_type: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(160))
    org_unit_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    substation_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)
    feeder_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)
    parent_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)
    voltage_kv: Mapped[float | None] = mapped_column(Float, nullable=True)
    rated_kva: Mapped[float | None] = mapped_column(Float, nullable=True)
    rated_a: Mapped[float | None] = mapped_column(Float, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    geojson: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="in_service")
    attrs: Mapped[dict] = mapped_column(JSONType, default=dict)


class Connection(Base):
    __tablename__ = "connections"
    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    from_id: Mapped[str] = mapped_column(String(48), index=True)
    to_id: Mapped[str] = mapped_column(String(48), index=True)
    conn_type: Mapped[str] = mapped_column(String(20))  # feeds|switch|tie|busbar|lt|der
    via_switch_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    normally_open: Mapped[bool] = mapped_column(Boolean, default=False)
    length_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    conductor: Mapped[str | None] = mapped_column(String(60), nullable=True)
    r_ohm_per_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    x_ohm_per_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    rated_a: Mapped[float | None] = mapped_column(Float, nullable=True)
    attrs: Mapped[dict] = mapped_column(JSONType, default=dict)


class SwitchState(Base):
    __tablename__ = "switch_state"
    asset_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    state: Mapped[str] = mapped_column(String(10), default="closed")  # open|closed
    normally_open: Mapped[bool] = mapped_column(Boolean, default=False)
    no_load_only: Mapped[bool] = mapped_column(Boolean, default=False)
    trip: Mapped[bool] = mapped_column(Boolean, default=False)
    operated_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    operated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class Consumer(Base):
    __tablename__ = "consumers"
    consumer_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    category: Mapped[str] = mapped_column(String(20))
    tariff: Mapped[str] = mapped_column(String(40))
    connected_load_kw: Mapped[float] = mapped_column(Float)
    dt_id: Mapped[str] = mapped_column(String(48), index=True)
    feeder_id: Mapped[str] = mapped_column(String(48), index=True)
    substation_id: Mapped[str] = mapped_column(String(48), index=True)
    meter_id: Mapped[str | None] = mapped_column(String(24), nullable=True, index=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active")
    billing_eff: Mapped[float] = mapped_column(Float, default=0.98)
    attrs: Mapped[dict] = mapped_column(JSONType, default=dict)


class SimEvent(Base):
    __tablename__ = "events"
    event_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    type: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str] = mapped_column(String(12))
    asset_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)
    asset_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    title: Mapped[str] = mapped_column(String(240))
    details: Mapped[dict] = mapped_column(JSONType, default=dict)


class Alarm(Base):
    __tablename__ = "alarms"
    alarm_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    raised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    state: Mapped[str] = mapped_column(String(10), index=True)  # active|cleared
    asset_id: Mapped[str] = mapped_column(String(48), index=True)
    asset_type: Mapped[str] = mapped_column(String(32))
    type: Mapped[str] = mapped_column(String(32), index=True)
    severity: Mapped[str] = mapped_column(String(12))
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(12), nullable=True)
    message: Mapped[str] = mapped_column(String(300))
    acked: Mapped[bool] = mapped_column(Boolean, default=False)
    acked_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ScenarioRun(Base):
    __tablename__ = "scenarios"
    scenario_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    code: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(120))
    target_asset_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    severity: Mapped[str] = mapped_column(String(12))
    params: Mapped[dict] = mapped_column(JSONType, default=dict)
    state: Mapped[str] = mapped_column(String(12), index=True)  # running|paused|stopped|expired
    parent_id: Mapped[str | None] = mapped_column(String(24), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_sim_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effect: Mapped[dict] = mapped_column(JSONType, default=dict)
    requested_by: Mapped[str | None] = mapped_column(String(80), nullable=True)


class SwitchingLog(Base):
    __tablename__ = "switching_log"
    command_id: Mapped[str] = mapped_column(String(48), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    asset_id: Mapped[str] = mapped_column(String(48), index=True)
    action: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(12))
    requested_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    approval_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    new_state: Mapped[str | None] = mapped_column(String(10), nullable=True)
    result: Mapped[dict] = mapped_column(JSONType, default=dict)


class Outage(Base):
    __tablename__ = "outages"
    outage_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(48), index=True)  # affected DT (or feeder for feeder-level)
    asset_type: Mapped[str] = mapped_column(String(32))
    feeder_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)
    substation_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    scope_asset_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)  # root-cause asset
    start_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    end_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    state: Mapped[str] = mapped_column(String(10), index=True)  # open|restored
    cause: Mapped[str] = mapped_column(String(80))
    restoration_method: Mapped[str | None] = mapped_column(String(120), nullable=True)
    affected_consumers: Mapped[int] = mapped_column(Integer, default=0)
    consumer_ids: Mapped[list] = mapped_column(JSONType, default=list)
    crew_status: Mapped[str] = mapped_column(String(24), default="unassigned")
    details: Mapped[dict] = mapped_column(JSONType, default=dict)


class AmiEvent(Base):
    __tablename__ = "ami_events"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    meter_id: Mapped[str] = mapped_column(String(24), index=True)
    dt_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    type: Mapped[str] = mapped_column(String(24))  # last_gasp|power_restored|comm_loss|comm_restored|tamper
    details: Mapped[dict] = mapped_column(JSONType, default=dict)


class ReceivedInsight(Base):
    __tablename__ = "received_insights"
    receipt_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    message_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    target_system: Mapped[str] = mapped_column(String(12), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str | None] = mapped_column(String(12), nullable=True)
    asset_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    channel: Mapped[str] = mapped_column(String(8), default="rest")
    checksum: Mapped[str] = mapped_column(String(80))
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    sender: Mapped[str | None] = mapped_column(String(80), nullable=True)
    body: Mapped[dict] = mapped_column(JSONType)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    key_hash: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(12))
    scopes: Mapped[list] = mapped_column(JSONType, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))  # sim_admin|sim_operator|sim_viewer
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class HistoryJob(Base):
    __tablename__ = "history_jobs"
    job_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    state: Mapped[str] = mapped_column(String(12))  # queued|running|done|failed
    params: Mapped[dict] = mapped_column(JSONType, default=dict)
    progress_pct: Mapped[float] = mapped_column(Float, default=0.0)
    rows_written: Mapped[int] = mapped_column(BigInteger, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class WorkOrder(Base):
    __tablename__ = "erp_work_orders"
    wo_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    asset_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16), index=True)  # open|in_progress|closed
    priority: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    est_cost: Mapped[float | None] = mapped_column(Float, nullable=True)


class MaintenanceRecord(Base):
    __tablename__ = "assetmgmt_maintenance"
    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(48), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16), default="done")
    performed_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
