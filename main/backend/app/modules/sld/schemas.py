"""Request bodies for the SLD API."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class ScopeIn(BaseModel):
    type: Literal["substation", "feeder", "network"]
    id: Optional[str] = None


class GenerateIn(BaseModel):
    scope: ScopeIn
    name: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    save: bool = True
    include_dts: bool = True
    include_loads: bool = True
    include_meters: bool = False
    include_der: bool = True
    max_dts_per_feeder: Optional[int] = Field(None, ge=1, le=500)


class DiagramCreateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    doc: Optional[dict[str, Any]] = None  # omitted -> blank diagram


class DiagramUpdateIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None


class VersionSaveIn(BaseModel):
    comment: Optional[str] = Field(None, max_length=2000)
    doc: Optional[dict[str, Any]] = None  # omitted -> snapshot of the caller's draft


class ReviewIn(BaseModel):
    comment: Optional[str] = Field(None, max_length=2000)


class ValidateIn(BaseModel):
    doc: dict[str, Any]


class CheckConnectionIn(BaseModel):
    doc: Optional[dict[str, Any]] = None
    from_node: dict[str, Any]
    to_node: dict[str, Any]
    from_handle: Optional[str] = None
    to_handle: Optional[str] = None
    normally_open: bool = False


class CheckOperationIn(BaseModel):
    doc: dict[str, Any]
    node_id: str
    action: Literal["open", "close"]


class DraftPutIn(BaseModel):
    doc: dict[str, Any]
    base_version: Optional[int] = None
    reset_history: bool = False


class DraftOpIn(BaseModel):
    label: Optional[str] = Field(None, max_length=120)
    do: dict[str, Any]
    undo: dict[str, Any]


class LiveIn(BaseModel):
    doc: dict[str, Any]


class InsertNodeIn(BaseModel):
    doc: dict[str, Any]
    edge_id: str
    node: dict[str, Any]  # full SldNode (id, type, position, data...)


class MoveCircuitIn(BaseModel):
    doc: dict[str, Any]
    node_id: str
    dx: float = 0.0
    dy: float = 0.0


class RotateCircuitIn(BaseModel):
    doc: dict[str, Any]
    node_id: str
    degrees: float
    rotate_nodes: bool = False  # also turn each downstream element by the same angle


class RotateNodeIn(BaseModel):
    doc: dict[str, Any]
    node_id: str
    degrees: float = 90.0
