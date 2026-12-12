"""Telemetry storage (wide, nullable columns — keeps Text-to-SQL and analytics simple). docs/03."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import BigInteger, Boolean, Float, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow

# Ordered list of measurement columns (single source of truth for repository + APIs + NLQ schema docs)
FLOAT_VALUE_COLUMNS: tuple[str, ...] = (
    "v_r", "v_y", "v_b", "v_ll_kv", "v_pu", "v_hv_kv",
    "i_r", "i_y", "i_b", "i_avg_a", "i_unbalance_pct",
    "freq_hz", "p_kw", "q_kvar", "s_kva", "pf",
    "energy_kwh", "energy_kvarh", "energy_charged_kwh", "demand_kw",
    "thd_v_pct", "thd_i_pct", "loading_pct",
    "temp_c", "winding_temp_c",
    "soc_pct", "irradiance_wm2", "module_temp_c", "ambient_temp_c", "availability_pct",
)
INT_VALUE_COLUMNS: tuple[str, ...] = ("tap_pos",)
BOOL_VALUE_COLUMNS: tuple[str, ...] = ("supply_ok", "comm_ok")
VALUE_COLUMNS: tuple[str, ...] = FLOAT_VALUE_COLUMNS + INT_VALUE_COLUMNS + BOOL_VALUE_COLUMNS
# measurement fields that are cumulative registers (aggregate with MAX, not AVG, when bucketing)
CUMULATIVE_COLUMNS = frozenset({"energy_kwh", "energy_kvarh", "energy_charged_kwh"})


class _Values:
    v_r: Mapped[Optional[float]] = mapped_column(Float)
    v_y: Mapped[Optional[float]] = mapped_column(Float)
    v_b: Mapped[Optional[float]] = mapped_column(Float)
    v_ll_kv: Mapped[Optional[float]] = mapped_column(Float)
    v_pu: Mapped[Optional[float]] = mapped_column(Float)
    v_hv_kv: Mapped[Optional[float]] = mapped_column(Float)
    i_r: Mapped[Optional[float]] = mapped_column(Float)
    i_y: Mapped[Optional[float]] = mapped_column(Float)
    i_b: Mapped[Optional[float]] = mapped_column(Float)
    i_avg_a: Mapped[Optional[float]] = mapped_column(Float)
    i_unbalance_pct: Mapped[Optional[float]] = mapped_column(Float)
    freq_hz: Mapped[Optional[float]] = mapped_column(Float)
    p_kw: Mapped[Optional[float]] = mapped_column(Float)
    q_kvar: Mapped[Optional[float]] = mapped_column(Float)
    s_kva: Mapped[Optional[float]] = mapped_column(Float)
    pf: Mapped[Optional[float]] = mapped_column(Float)
    energy_kwh: Mapped[Optional[float]] = mapped_column(Float)
    energy_kvarh: Mapped[Optional[float]] = mapped_column(Float)
    energy_charged_kwh: Mapped[Optional[float]] = mapped_column(Float)
    demand_kw: Mapped[Optional[float]] = mapped_column(Float)
    thd_v_pct: Mapped[Optional[float]] = mapped_column(Float)
    thd_i_pct: Mapped[Optional[float]] = mapped_column(Float)
    loading_pct: Mapped[Optional[float]] = mapped_column(Float)
    temp_c: Mapped[Optional[float]] = mapped_column(Float)
    winding_temp_c: Mapped[Optional[float]] = mapped_column(Float)
    soc_pct: Mapped[Optional[float]] = mapped_column(Float)
    irradiance_wm2: Mapped[Optional[float]] = mapped_column(Float)
    module_temp_c: Mapped[Optional[float]] = mapped_column(Float)
    ambient_temp_c: Mapped[Optional[float]] = mapped_column(Float)
    availability_pct: Mapped[Optional[float]] = mapped_column(Float)
    tap_pos: Mapped[Optional[int]] = mapped_column(Integer)
    supply_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    comm_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    extra: Mapped[Optional[Any]] = mapped_column(JSONType)  # non-column values (mode, state, bus_voltages_kv…)


class Telemetry(_Values, Base):
    """Raw time series. PK (asset_id, ts) — hypertable on ts when TimescaleDB exists."""

    __tablename__ = "telemetry"
    asset_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime, primary_key=True)
    asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    quality: Mapped[Optional[str]] = mapped_column(String(12))
    origin: Mapped[Optional[str]] = mapped_column(String(24))
    seq: Mapped[Optional[int]] = mapped_column(BigInteger)
    received_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)

    __table_args__ = (Index("ix_telemetry_type_ts", "asset_type", "ts"), Index("ix_telemetry_ts", "ts"))


class TelemetryLatest(_Values, Base):
    __tablename__ = "telemetry_latest"
    asset_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime)
    asset_type: Mapped[Optional[str]] = mapped_column(String(32), index=True)
    quality: Mapped[Optional[str]] = mapped_column(String(12))
    origin: Mapped[Optional[str]] = mapped_column(String(24))
    seq: Mapped[Optional[int]] = mapped_column(BigInteger)
    received_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    stale: Mapped[bool] = mapped_column(Boolean, default=False)


class _Rollup:
    asset_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    bucket: Mapped[datetime] = mapped_column(TZDateTime, primary_key=True)
    asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    n_samples: Mapped[int] = mapped_column(Integer, default=0)
    avg_p_kw: Mapped[Optional[float]] = mapped_column(Float)
    max_p_kw: Mapped[Optional[float]] = mapped_column(Float)
    min_p_kw: Mapped[Optional[float]] = mapped_column(Float)
    avg_q_kvar: Mapped[Optional[float]] = mapped_column(Float)
    avg_s_kva: Mapped[Optional[float]] = mapped_column(Float)
    max_s_kva: Mapped[Optional[float]] = mapped_column(Float)
    avg_v_pu: Mapped[Optional[float]] = mapped_column(Float)
    min_v_pu: Mapped[Optional[float]] = mapped_column(Float)
    max_v_pu: Mapped[Optional[float]] = mapped_column(Float)
    avg_pf: Mapped[Optional[float]] = mapped_column(Float)
    avg_i_avg_a: Mapped[Optional[float]] = mapped_column(Float)
    max_i_avg_a: Mapped[Optional[float]] = mapped_column(Float)
    avg_loading_pct: Mapped[Optional[float]] = mapped_column(Float)
    max_loading_pct: Mapped[Optional[float]] = mapped_column(Float)
    avg_temp_c: Mapped[Optional[float]] = mapped_column(Float)
    max_temp_c: Mapped[Optional[float]] = mapped_column(Float)
    avg_freq_hz: Mapped[Optional[float]] = mapped_column(Float)
    energy_kwh_delta: Mapped[Optional[float]] = mapped_column(Float)


class TelemetryHourly(_Rollup, Base):
    __tablename__ = "telemetry_hourly"
    __table_args__ = (Index("ix_tel_hourly_bucket", "bucket"), Index("ix_tel_hourly_type", "asset_type", "bucket"))


class TelemetryDaily(_Rollup, Base):
    __tablename__ = "telemetry_daily"
    __table_args__ = (Index("ix_tel_daily_bucket", "bucket"), Index("ix_tel_daily_type", "asset_type", "bucket"))
