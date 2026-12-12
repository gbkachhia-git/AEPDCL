"""What-if / Analysis-mode studies (GRID-LF). Documented in docs/03 §4.

A ``whatif_studies`` row holds the *modification list* (the sandbox edits) and links to two ``lf_studies``: the baseline run and the
scenario run. The edits are applied to an in-memory COPY of the network model — the real asset registry is never written
("Analysis mode" of the RFP; ``Actual mode`` data cannot be changed from here). Elements created by a scenario carry ``proposed=True``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class WhatIfStudy(Base):
    __tablename__ = "whatif_studies"
    id: Mapped[int] = mapped_column(primary_key=True)
    study_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[Optional[str]] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(String(16), default="network")
    scope_id: Mapped[Optional[str]] = mapped_column(String(64))
    snapshot_ts: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    mods: Mapped[Any] = mapped_column(JSONType)  # list of modification dicts (engines.whatif.modifications ops)
    base_study_id: Mapped[Optional[str]] = mapped_column(String(32), index=True)
    scenario_study_id: Mapped[Optional[str]] = mapped_column(String(32), index=True)
    impact: Mapped[Optional[Any]] = mapped_column(JSONType)  # compare_results(...) impact + cost (calculated)
    summary: Mapped[Optional[Any]] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(12), default="ok")
    created_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_whatif_scope", "scope", "scope_id"),)
