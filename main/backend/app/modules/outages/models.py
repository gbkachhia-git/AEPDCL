"""Outage & fault records (docs/03 §4 — ALERTS stream).

outages           one row per interruption event, rooted at the asset that lost supply (feeder / transformer / …)
outage_affected   downstream assets of the outage with the consumers behind each (restoration is tracked per row, so a partial
                  restoration through a tie switch is represented exactly and SAIDI is computed from per-transformer durations)
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class Outage(Base):
    __tablename__ = "outages"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), default="fault", index=True)  # fault|planned|interruption
    root_asset_id: Mapped[str] = mapped_column(String(64), index=True)
    root_asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    root_asset_name: Mapped[Optional[str]] = mapped_column(String(255))
    feeder_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    substation_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    org_unit_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    state: Mapped[str] = mapped_column(String(20), default="active", index=True)  # active|partially_restored|restored
    source: Mapped[str] = mapped_column(String(16), default="telemetry")  # telemetry|SCADA|OMS|manual
    cause: Mapped[Optional[str]] = mapped_column(Text)
    fault_type: Mapped[Optional[str]] = mapped_column(String(48), index=True)  # feeder_interruption|transformer_failure|supply_loss|planned|...
    severity: Mapped[str] = mapped_column(String(10), default="high")
    started_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)  # telemetry/event time of the first dead sample
    detected_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)  # platform wall-clock detection time
    restored_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    duration_min: Mapped[Optional[float]] = mapped_column(Float)
    customers_affected: Mapped[int] = mapped_column(Integer, default=0)
    dt_count: Mapped[int] = mapped_column(Integer, default=0)
    meter_count: Mapped[int] = mapped_column(Integer, default=0)
    lost_load_kw: Mapped[Optional[float]] = mapped_column(Float)  # last measured load before the outage (best effort)
    crew_status: Mapped[str] = mapped_column(String(16), default="unassigned")  # unassigned|dispatched|on_site|completed
    crew_note: Mapped[Optional[str]] = mapped_column(Text)
    restoration_method: Mapped[Optional[str]] = mapped_column(String(32))  # source_restored|alternate_supply|manual
    restoration_note: Mapped[Optional[str]] = mapped_column(Text)
    alert_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    external_ref: Mapped[Optional[str]] = mapped_column(String(96), index=True)
    extra: Mapped[Optional[Any]] = mapped_column(JSONType)
    created_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_outages_state_started", "state", "started_at"),)


class OutageAffected(Base):
    __tablename__ = "outage_affected"
    id: Mapped[int] = mapped_column(primary_key=True)
    outage_id: Mapped[int] = mapped_column(ForeignKey("outages.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[str] = mapped_column(String(64), index=True)
    asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    name: Mapped[Optional[str]] = mapped_column(String(255))
    consumers: Mapped[int] = mapped_column(Integer, default=0)
    restored_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    restored_by: Mapped[Optional[str]] = mapped_column(String(24))  # telemetry|source|manual
