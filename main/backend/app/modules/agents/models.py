"""AI-AGENTS tables (docs/03 §4 "AGENTS tables").

agent_definitions          the 10 built-in specialised agents (kind='builtin') + user-built agents (kind='custom', playbook JSON)
agent_definition_versions  immutable snapshot per edit of a definition (agent builder versioning)
agent_runs                 one execution of a workflow / objective / playbook (status machine incl. awaiting_approval)
agent_steps                every tool call / delegation of a run, in order, with input/output/evidence/confidence/data_class
agent_artifacts            files produced by a run (executive report PDF/markdown, outage report …)
ai_proposals               a recommended ACTION waiting for a human decision (the ONLY way an agent can cause an action)
ai_approvals               the persisted human decision on a proposal (+ APR-… reference, payload hash at decision time)
agent_schedules            recurring runs (interval / daily) with notification of completion
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import BigInteger, Boolean, Float, ForeignKey, Index, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class AgentDefinition(Base):
    __tablename__ = "agent_definitions"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # e.g. "grid_monitoring" | "custom_<slug>"
    kind: Mapped[str] = mapped_column(String(10), default="builtin", index=True)  # builtin | custom
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[Optional[str]] = mapped_column(Text)
    objective: Mapped[Optional[str]] = mapped_column(Text)
    instructions: Mapped[Optional[str]] = mapped_column(Text)
    business_rules: Mapped[Optional[Any]] = mapped_column(JSONType)  # list[str]
    responsibilities: Mapped[Optional[Any]] = mapped_column(JSONType)  # list[str]
    allowed_tools: Mapped[Optional[Any]] = mapped_column(JSONType)  # list[str] (registry names)
    input_schema: Mapped[Optional[Any]] = mapped_column(JSONType)
    output_schema: Mapped[Optional[Any]] = mapped_column(JSONType)
    permission_level: Mapped[str] = mapped_column(String(12), default="analyse")  # read | analyse | propose (never execute)
    playbook: Mapped[Optional[Any]] = mapped_column(JSONType)  # custom agents: declarative tool sequence
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[Optional[str]] = mapped_column(String(64))
    updated_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class AgentDefinitionVersion(Base):
    __tablename__ = "agent_definition_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    agent_key: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[Any] = mapped_column(JSONType)
    changed_by: Mapped[Optional[str]] = mapped_column(String(64))
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # RUN-<yyyymmdd>-<hex>
    workflow: Mapped[str] = mapped_column(String(48), index=True)  # transformer_overload | high_power_loss | voltage_violation | feeder_outage | executive_summary | investigate | playbook:<key>
    agent_key: Mapped[Optional[str]] = mapped_column(String(64), index=True)  # set for single-agent / playbook runs
    objective: Mapped[Optional[str]] = mapped_column(Text)
    params: Mapped[Optional[Any]] = mapped_column(JSONType)
    trigger: Mapped[str] = mapped_column(String(10), default="manual", index=True)  # manual | alert | schedule | chat
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)  # queued|running|awaiting_approval|completed|failed|cancelled
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    plan: Mapped[Optional[Any]] = mapped_column(JSONType)  # orchestrator plan: [{agent, task, tools}]
    summary: Mapped[Optional[str]] = mapped_column(Text)
    result: Mapped[Optional[Any]] = mapped_column(JSONType)  # structured final output
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    confidence_basis: Mapped[Optional[str]] = mapped_column(Text)
    error: Mapped[Optional[str]] = mapped_column(Text)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    parent_run_id: Mapped[Optional[str]] = mapped_column(String(40), index=True)
    asset_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)  # primary subject (denormalised for filtering)
    llm_used: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    finished_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    n_steps: Mapped[int] = mapped_column(Integer, default=0)


class AgentStep(Base):
    __tablename__ = "agent_steps"
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(40), ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    parent_seq: Mapped[Optional[int]] = mapped_column(Integer)  # delegation step that caused this one
    agent: Mapped[str] = mapped_column(String(64), index=True)  # orchestrator | grid_monitoring | …
    tool: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(10))  # read | analyse | propose | execute | plan | delegate
    title: Mapped[Optional[str]] = mapped_column(String(255))
    input: Mapped[Optional[Any]] = mapped_column(JSONType)
    output: Mapped[Optional[Any]] = mapped_column(JSONType)
    summary: Mapped[Optional[str]] = mapped_column(Text)
    evidence: Mapped[Optional[Any]] = mapped_column(JSONType)
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    data_class: Mapped[Optional[str]] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(10), default="ok")  # ok | error | skipped | denied
    error: Mapped[Optional[str]] = mapped_column(Text)
    duration_ms: Mapped[Optional[float]] = mapped_column(Float)
    started_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    __table_args__ = (Index("ix_agent_steps_run_seq", "run_id", "seq", unique=True),)


class AgentArtifact(Base):
    __tablename__ = "agent_artifacts"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    mime: Mapped[str] = mapped_column(String(80))
    size: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class AiProposal(Base):
    __tablename__ = "ai_proposals"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # PRP-<yyyymmdd>-<hex>
    run_id: Mapped[Optional[str]] = mapped_column(String(40), index=True)
    type: Mapped[str] = mapped_column(String(24), index=True)  # switching|publish|tap_change|capacitor|maintenance|restoration_plan|capacity_upgrade
    title: Mapped[str] = mapped_column(String(255))
    summary: Mapped[Optional[str]] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(10), default="medium")
    target_asset_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    target_asset_type: Mapped[Optional[str]] = mapped_column(String(32))
    org_unit_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    payload: Mapped[Any] = mapped_column(JSONType)  # {"actions":[{"type":"switching"|"publish"|"advice", ...}]}
    payload_hash: Mapped[str] = mapped_column(String(80))  # sha256 of canonical (type, target, payload) — tamper detection
    expected_impact: Mapped[Optional[Any]] = mapped_column(JSONType)
    alternatives: Mapped[Optional[Any]] = mapped_column(JSONType)
    evidence: Mapped[Optional[Any]] = mapped_column(JSONType)
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    confidence_basis: Mapped[Optional[str]] = mapped_column(Text)
    data_class: Mapped[str] = mapped_column(String(16), default="ai_inferred")
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending|approved|rejected|executing|executed|failed|expired
    required_permissions: Mapped[Optional[Any]] = mapped_column(JSONType)  # ["ai:approve","ops:switch"]
    created_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    decided_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    decided_by: Mapped[Optional[str]] = mapped_column(String(64))
    decision_comment: Mapped[Optional[str]] = mapped_column(Text)
    approval_ref: Mapped[Optional[str]] = mapped_column(String(40), index=True)
    execution: Mapped[Optional[Any]] = mapped_column(JSONType)  # per-action results incl. simulator response, publisher receipts, verification
    executed_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)


class AiApproval(Base):
    __tablename__ = "ai_approvals"
    id: Mapped[int] = mapped_column(primary_key=True)
    proposal_id: Mapped[str] = mapped_column(String(40), ForeignKey("ai_proposals.id", ondelete="CASCADE"), index=True)
    approver: Mapped[str] = mapped_column(String(64))
    approver_id: Mapped[Optional[int]] = mapped_column(Integer)
    approver_roles: Mapped[Optional[Any]] = mapped_column(JSONType)
    decision: Mapped[str] = mapped_column(String(8))  # approve | reject
    comment: Mapped[Optional[str]] = mapped_column(Text)
    approval_ref: Mapped[Optional[str]] = mapped_column(String(40), index=True)  # APR-yyyymmdd-NNNN (approve only)
    payload_hash: Mapped[str] = mapped_column(String(80))  # hash the approver actually saw
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)  # set when execution started — an approval is single-use


class AgentSchedule(Base):
    __tablename__ = "agent_schedules"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    workflow: Mapped[Optional[str]] = mapped_column(String(48))
    agent_key: Mapped[Optional[str]] = mapped_column(String(64))
    objective: Mapped[Optional[str]] = mapped_column(Text)
    params: Mapped[Optional[Any]] = mapped_column(JSONType)
    interval_min: Mapped[Optional[int]] = mapped_column(Integer)  # every N minutes …
    daily_at: Mapped[Optional[str]] = mapped_column(String(5))  # … or HH:MM (Asia/Kolkata)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_roles: Mapped[Optional[Any]] = mapped_column(JSONType)  # list[str] role names notified on completion
    next_run_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime, index=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    last_run_id: Mapped[Optional[str]] = mapped_column(String(40))
    created_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
