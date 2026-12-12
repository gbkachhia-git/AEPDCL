from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

from app.modules.alerts import catalog as cat


class NoteBody(BaseModel):
    note: Optional[str] = Field(None, max_length=2000)


class AssignBody(BaseModel):
    assignee: str = Field(min_length=1, max_length=64)
    note: Optional[str] = Field(None, max_length=2000)


class ResolveBody(BaseModel):
    note: str = Field(min_length=3, max_length=4000)


class CommentBody(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class BulkAckBody(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)


class Level(BaseModel):
    severity: str
    op: str
    value: Optional[float] = None
    setting: Optional[str] = None

    @field_validator("severity")
    @classmethod
    def _sev(cls, v: str) -> str:
        if v not in cat.SEV_RANK:
            raise ValueError("severity must be one of low, medium, high, critical")
        return v

    @field_validator("op")
    @classmethod
    def _op(cls, v: str) -> str:
        if v not in ("gt", "ge", "lt", "le", "abs_lt"):
            raise ValueError("op must be one of gt, ge, lt, le, abs_lt")
        return v


class RuleUpdate(BaseModel):
    name: Optional[str] = Field(None, max_length=128)
    description: Optional[str] = None
    enabled: Optional[bool] = None
    applies_to: Optional[list[str]] = None
    levels: Optional[list[Level]] = None
    guards: Optional[dict[str, float]] = None
    for_samples: Optional[int] = Field(None, ge=1, le=1000)
    for_seconds: Optional[int] = Field(None, ge=0, le=86400)
    clear_samples: Optional[int] = Field(None, ge=1, le=1000)
    clear_margin: Optional[float] = Field(None, ge=0)
    params: Optional[dict[str, Any]] = None


class RuleCreate(BaseModel):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{2,39}$")
    name: str = Field(min_length=3, max_length=128)
    category: str
    metric: str
    unit: Optional[str] = None
    applies_to: list[str] = Field(min_length=1)
    levels: list[Level] = Field(min_length=1)
    guards: Optional[dict[str, float]] = None
    for_samples: int = Field(1, ge=1, le=1000)
    for_seconds: int = Field(0, ge=0, le=86400)
    clear_samples: int = Field(2, ge=1, le=1000)
    clear_margin: float = Field(0.0, ge=0)
    description: Optional[str] = None
    enabled: bool = True


class PrefBody(BaseModel):
    inapp: Optional[bool] = None
    email: Optional[bool] = None
    sms: Optional[bool] = None
    min_severity: Optional[str] = None


class MarkReadBody(BaseModel):
    ids: Optional[list[int]] = None
