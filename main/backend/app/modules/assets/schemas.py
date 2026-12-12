from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.modules.assets.constants import ASSET_TYPES, CONNECTION_TYPES, ORG_LEVELS, STATUSES

ASSET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{1,63}$"  # no '/', so ids are safe as URL path segments


class AssetFields(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)
    org_unit: str | None = None  # org_units.unit_id
    substation_id: str | None = None
    feeder_id: str | None = None
    parent_asset_id: str | None = None
    voltage_kv: float | None = Field(None, ge=0)
    rated_kva: float | None = Field(None, ge=0)
    rated_a: float | None = Field(None, ge=0)
    rated_kw: float | None = Field(None, ge=0)
    phases: int | None = Field(None, ge=1, le=3)
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    geojson: dict[str, Any] | None = None
    status: str | None = None
    health_score: float | None = Field(None, ge=0, le=100)
    source_system: str | None = Field(None, max_length=32)
    external_id: str | None = Field(None, max_length=128)
    attrs: dict[str, Any] | None = None
    commissioned_on: date | None = None

    @field_validator("status")
    @classmethod
    def _status(cls, v):
        if v is not None and v not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        return v


class AssetCreate(AssetFields):
    asset_id: str = Field(pattern=ASSET_ID_PATTERN)
    asset_type: str
    name: str = Field(min_length=1, max_length=255)
    switch_state: Literal["open", "closed"] | None = None

    @field_validator("asset_type")
    @classmethod
    def _type(cls, v):
        if v not in ASSET_TYPES:
            raise ValueError(f"asset_type must be one of {ASSET_TYPES}")
        return v


class AssetUpdate(AssetFields):
    asset_type: str | None = None  # accepted only if unchanged


class ConnectionIn(BaseModel):
    from_asset_id: str
    to_asset_id: str
    connection_type: str = "feeds"
    normally_open: bool = False
    state: Literal["open", "closed"] | None = None
    conductor_type: str | None = None
    length_km: float | None = Field(None, ge=0)
    r_ohm_per_km: float | None = Field(None, ge=0)
    x_ohm_per_km: float | None = Field(None, ge=0)
    c_nf_per_km: float | None = Field(None, ge=0)
    rated_a: float | None = Field(None, ge=0)
    attrs: dict[str, Any] | None = None

    @field_validator("connection_type")
    @classmethod
    def _ct(cls, v):
        if v not in CONNECTION_TYPES:
            raise ValueError(f"connection_type must be one of {CONNECTION_TYPES}")
        return v


class StateIn(BaseModel):
    state: Literal["open", "closed"]
    allow_parallel: bool = False
    reason: str | None = None


class SwitchIn(BaseModel):
    action: Literal["open", "close"]
    allow_parallel: bool = False
    reason: str | None = None


class MaintenanceIn(BaseModel):
    kind: str = "inspection"
    description: str | None = None
    status: Literal["planned", "in_progress", "completed", "cancelled"] = "planned"
    cost: float | None = Field(None, ge=0)
    performed_by: str | None = None
    due_date: date | None = None
    ts: Any = None


class MaintenanceUpdate(BaseModel):
    kind: str | None = None
    description: str | None = None
    status: Literal["planned", "in_progress", "completed", "cancelled"] | None = None
    cost: float | None = Field(None, ge=0)
    performed_by: str | None = None
    due_date: date | None = None


class OrgUnitIn(BaseModel):
    unit_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}$")
    name: str = Field(min_length=1, max_length=255)
    level: str
    parent_unit_id: str | None = None
    attrs: dict[str, Any] | None = None

    @field_validator("level")
    @classmethod
    def _lvl(cls, v):
        if v not in ORG_LEVELS:
            raise ValueError(f"level must be one of {ORG_LEVELS}")
        return v


class OrgUnitUpdate(BaseModel):
    name: str | None = None
    parent_unit_id: str | None = None
    attrs: dict[str, Any] | None = None


class ConsumerIn(BaseModel):
    consumer_id: str
    name: str | None = None
    category: str | None = None
    tariff: str | None = None
    connected_load_kw: float | None = Field(None, ge=0)
    dt_id: str | None = None
    feeder_id: str | None = None
    substation_id: str | None = None
    meter_id: str | None = None
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    status: str = "active"
    attrs: dict[str, Any] | None = None


class BulkUpsertIn(BaseModel):
    source_system: str | None = None
    org_units: list[OrgUnitIn] = []
    assets: list[dict[str, Any]] = []
    connections: list[dict[str, Any]] = []
    consumers: list[dict[str, Any]] = []
    dry_run: bool = False
