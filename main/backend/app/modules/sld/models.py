"""SLD tables (docs/03 §4 — owner GRID-SLD).

sld_diagrams   one row per diagram (scope, pointers to latest / published version)
sld_versions   IMMUTABLE JSON snapshots (only `status` and review metadata change)
sld_approvals  maker-checker records: requested change set, reviewer decision, applied changes
sld_drafts     per-user working copy of a diagram (autosaved; survives closing the browser)
sld_ops        per-draft operation log (do/undo patches) -> persistent undo/redo
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class SldDiagramRow(Base):
    __tablename__ = "sld_diagrams"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    description: Mapped[Optional[str]] = mapped_column(Text)
    scope: Mapped[Optional[Any]] = mapped_column(JSONType)  # {"type": "substation|feeder|network|custom", "id": "..."}
    scope_type: Mapped[str] = mapped_column(String(16), default="custom", index=True)
    scope_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    org_unit_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)  # data scoping (org-unit of the scope asset)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)  # draft | pending_approval | approved
    current_version: Mapped[int] = mapped_column(Integer, default=0)  # highest version number
    published_version: Mapped[Optional[int]] = mapped_column(Integer)  # latest APPROVED version (the baseline)
    created_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime, index=True)


class SldVersionRow(Base):
    __tablename__ = "sld_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    diagram_id: Mapped[int] = mapped_column(ForeignKey("sld_diagrams.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    doc: Mapped[Any] = mapped_column(JSONType)  # full diagram JSON (engines.sld schema)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)  # draft|pending_approval|approved|rejected|superseded
    source: Mapped[str] = mapped_column(String(16), default="edited")  # generated|regenerated|edited|restored|manual
    comment: Mapped[Optional[str]] = mapped_column(Text)
    author: Mapped[Optional[str]] = mapped_column(String(64))
    author_id: Mapped[Optional[int]] = mapped_column(Integer)
    parent_version: Mapped[Optional[int]] = mapped_column(Integer)
    node_count: Mapped[int] = mapped_column(Integer, default=0)
    edge_count: Mapped[int] = mapped_column(Integer, default=0)
    validation: Mapped[Optional[Any]] = mapped_column(JSONType)  # {valid, errors, warnings, infos}
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    submitted_by: Mapped[Optional[str]] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("diagram_id", "version", name="uq_sld_version"),)


class SldApprovalRow(Base):
    __tablename__ = "sld_approvals"
    id: Mapped[int] = mapped_column(primary_key=True)
    diagram_id: Mapped[int] = mapped_column(ForeignKey("sld_diagrams.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    baseline_version: Mapped[Optional[int]] = mapped_column(Integer)
    requested_by: Mapped[Optional[str]] = mapped_column(String(64))
    requested_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    decision: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending|approved|rejected|auto
    reviewer: Mapped[Optional[str]] = mapped_column(String(64))
    decided_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    comment: Mapped[Optional[str]] = mapped_column(Text)
    changes: Mapped[Optional[Any]] = mapped_column(JSONType)  # topology_changes(...) requested
    applied_changes: Mapped[Optional[Any]] = mapped_column(JSONType)  # what was actually written to the registry
    __table_args__ = (Index("ix_sld_approvals_dv", "diagram_id", "version"),)


class SldDraftRow(Base):
    __tablename__ = "sld_drafts"
    id: Mapped[int] = mapped_column(primary_key=True)
    diagram_id: Mapped[int] = mapped_column(ForeignKey("sld_diagrams.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64))
    base_version: Mapped[Optional[int]] = mapped_column(Integer)
    doc: Mapped[Any] = mapped_column(JSONType)
    cursor: Mapped[int] = mapped_column(Integer, default=0)  # seq of the last APPLIED op (0 = none)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
    __table_args__ = (UniqueConstraint("diagram_id", "user_id", name="uq_sld_draft_user"),)


class SldOpRow(Base):
    __tablename__ = "sld_ops"
    id: Mapped[int] = mapped_column(primary_key=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("sld_drafts.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    label: Mapped[Optional[str]] = mapped_column(String(120))
    do_patch: Mapped[Any] = mapped_column(JSONType)
    undo_patch: Mapped[Any] = mapped_column(JSONType)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    __table_args__ = (UniqueConstraint("draft_id", "seq", name="uq_sld_op_seq"),)
