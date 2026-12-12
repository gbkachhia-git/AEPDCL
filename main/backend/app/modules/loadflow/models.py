"""Load-flow study persistence (GRID-LF). Documented in docs/03 §4.

``lf_studies``  — one row per saved/ad-hoc run (snapshot, time-series or what-if scenario): scope, options, key metrics.
``lf_results``  — the full engine result + the exact ``NetworkModel`` that was solved (so a study can be re-opened, compared,
                  exported or re-run without depending on the *current* state of the registry/telemetry).
Everything stored here is ``data_class = "calculated"`` and never mixed into telemetry tables.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class LfStudy(Base):
    __tablename__ = "lf_studies"
    id: Mapped[int] = mapped_column(primary_key=True)
    study_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[Optional[str]] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16), default="snapshot", index=True)  # snapshot | timeseries | whatif | whatif_base
    scope: Mapped[str] = mapped_column(String(16), default="network")  # network | substation | feeder
    scope_id: Mapped[Optional[str]] = mapped_column(String(64))
    snapshot_ts: Mapped[Optional[datetime]] = mapped_column(TZDateTime)  # None = "latest telemetry" at run time
    status: Mapped[str] = mapped_column(String(12), default="ok")  # ok | failed
    converged: Mapped[bool] = mapped_column(Boolean, default=True)
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    saved: Mapped[bool] = mapped_column(Boolean, default=True, index=True)  # False = transient run kept for overlays
    parent_study_id: Mapped[Optional[str]] = mapped_column(String(32), index=True)  # what-if scenario -> its baseline
    options: Mapped[Optional[Any]] = mapped_column(JSONType)
    limits: Mapped[Optional[Any]] = mapped_column(JSONType)
    summary: Mapped[Optional[Any]] = mapped_column(JSONType)
    mods: Mapped[Optional[Any]] = mapped_column(JSONType)
    runtime_ms: Mapped[Optional[float]] = mapped_column(Float)
    created_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)

    __table_args__ = (Index("ix_lf_studies_scope", "scope", "scope_id"),)


class LfResult(Base):
    __tablename__ = "lf_results"
    id: Mapped[int] = mapped_column(primary_key=True)
    study_pk: Mapped[int] = mapped_column(ForeignKey("lf_studies.id", ondelete="CASCADE"), unique=True, index=True)
    result: Mapped[Any] = mapped_column(JSONType)       # engine result (or time-series result)
    model: Mapped[Optional[Any]] = mapped_column(JSONType)  # NetworkModel.to_dict() actually solved
    elements: Mapped[Optional[Any]] = mapped_column(JSONType)  # "bus:<id>" -> asset reference
    focus: Mapped[Optional[Any]] = mapped_column(JSONType)
    build_info: Mapped[Optional[Any]] = mapped_column(JSONType)  # snapshot, fallbacks, assumptions, warnings
    n_bytes: Mapped[Optional[int]] = mapped_column(Integer)
