"""Org hierarchy, assets, connectivity, history, maintenance, consumers (core tables — docs/03)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import Boolean, Date, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class OrgUnit(Base):
    __tablename__ = "org_units"
    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    level: Mapped[str] = mapped_column(String(16), index=True)  # discom|region|zone|circle|division|subdivision
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("org_units.id", ondelete="SET NULL"), index=True)
    attrs: Mapped[Optional[Any]] = mapped_column(JSONType)


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    asset_type: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    org_unit_id: Mapped[Optional[int]] = mapped_column(ForeignKey("org_units.id", ondelete="SET NULL"), index=True)
    substation_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)  # soft refs (string asset ids)
    feeder_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    parent_asset_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)  # immediate upstream
    container_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)  # containment parent (hierarchy tree)
    voltage_kv: Mapped[Optional[float]] = mapped_column(Float)
    rated_kva: Mapped[Optional[float]] = mapped_column(Float)
    rated_a: Mapped[Optional[float]] = mapped_column(Float)
    rated_kw: Mapped[Optional[float]] = mapped_column(Float)
    phases: Mapped[Optional[int]] = mapped_column(Integer)
    lat: Mapped[Optional[float]] = mapped_column(Float)
    lon: Mapped[Optional[float]] = mapped_column(Float)
    geojson: Mapped[Optional[Any]] = mapped_column(JSONType)  # Point/LineString geometry
    min_lon: Mapped[Optional[float]] = mapped_column(Float)  # bbox (portable spatial filter; PostGIS optional)
    min_lat: Mapped[Optional[float]] = mapped_column(Float)
    max_lon: Mapped[Optional[float]] = mapped_column(Float)
    max_lat: Mapped[Optional[float]] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="in_service", index=True)
    switch_state: Mapped[Optional[str]] = mapped_column(String(8))  # open|closed for switch-type assets
    health_score: Mapped[Optional[float]] = mapped_column(Float)
    source_system: Mapped[Optional[str]] = mapped_column(String(32), index=True)
    external_id: Mapped[Optional[str]] = mapped_column(String(128), index=True)
    attrs: Mapped[Optional[Any]] = mapped_column(JSONType)
    commissioned_on: Mapped[Optional[date]] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime, index=True)

    __table_args__ = (
        Index("ix_assets_type_sub", "asset_type", "substation_id"),
        Index("ix_assets_bbox", "min_lon", "max_lon", "min_lat", "max_lat"),
    )


class AssetConnection(Base):
    """All electrical connectivity (directed: from = upstream/supplying side → to)."""

    __tablename__ = "asset_connections"
    id: Mapped[int] = mapped_column(primary_key=True)
    from_asset_id: Mapped[str] = mapped_column(String(64), ForeignKey("assets.asset_id", ondelete="CASCADE"), index=True)
    to_asset_id: Mapped[str] = mapped_column(String(64), ForeignKey("assets.asset_id", ondelete="CASCADE"), index=True)
    connection_type: Mapped[str] = mapped_column(String(16), index=True)  # feeds|switch|tie|busbar|lt|der
    normally_open: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[str] = mapped_column(String(8), default="closed")  # closed|open
    conductor_type: Mapped[Optional[str]] = mapped_column(String(64))
    length_km: Mapped[Optional[float]] = mapped_column(Float)
    r_ohm_per_km: Mapped[Optional[float]] = mapped_column(Float)
    x_ohm_per_km: Mapped[Optional[float]] = mapped_column(Float)
    c_nf_per_km: Mapped[Optional[float]] = mapped_column(Float)
    rated_a: Mapped[Optional[float]] = mapped_column(Float)
    attrs: Mapped[Optional[Any]] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("uq_conn_edge", "from_asset_id", "to_asset_id", "connection_type", unique=True),)


class AssetHistory(Base):
    __tablename__ = "asset_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(64), index=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    actor_id: Mapped[Optional[int]] = mapped_column(Integer)
    actor_name: Mapped[Optional[str]] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(48))
    before: Mapped[Optional[Any]] = mapped_column(JSONType)
    after: Mapped[Optional[Any]] = mapped_column(JSONType)
    note: Mapped[Optional[str]] = mapped_column(Text)


class MaintenanceRecord(Base):
    __tablename__ = "maintenance_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(64), ForeignKey("assets.asset_id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(32), default="inspection")  # preventive|corrective|inspection|replacement|testing
    description: Mapped[Optional[str]] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="planned", index=True)  # planned|in_progress|completed|cancelled
    cost: Mapped[Optional[float]] = mapped_column(Float)
    performed_by: Mapped[Optional[str]] = mapped_column(String(128))
    due_date: Mapped[Optional[date]] = mapped_column(Date)
    completed_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    created_by: Mapped[Optional[str]] = mapped_column(String(64))


class Consumer(Base):
    __tablename__ = "consumers"
    id: Mapped[int] = mapped_column(primary_key=True)
    consumer_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[Optional[str]] = mapped_column(String(255))
    category: Mapped[Optional[str]] = mapped_column(String(32), index=True)
    tariff: Mapped[Optional[str]] = mapped_column(String(32))
    connected_load_kw: Mapped[Optional[float]] = mapped_column(Float)
    dt_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    feeder_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    substation_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    meter_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    lat: Mapped[Optional[float]] = mapped_column(Float)
    lon: Mapped[Optional[float]] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="active")
    attrs: Mapped[Optional[Any]] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
