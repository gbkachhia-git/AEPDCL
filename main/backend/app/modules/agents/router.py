"""AI-AGENTS HTTP API (all under /api/v1). See docs/05 §7 "AGENTS" for the table.

RBAC: ai:agents:read (view) · ai:agents:run (start runs) · ai:agents:manage (builder, schedules, enable/disable, see all runs)
      ai:approve (+ ops:switch for switching proposals) (decide proposals)
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import require
from app.core.errors import bad_request, conflict, forbidden, not_found
from app.core.principal import Principal
from app.models.base import utcnow
from app.modules.agents import playbooks, scheduler, service, tools
from app.modules.agents import proposals as pr
from app.modules.agents.agents import AGENT_SPECS
from app.modules.agents.models import AgentArtifact, AgentDefinition, AgentDefinitionVersion, AgentRun, AgentSchedule, AiProposal
from app.modules.agents.workflows import WORKFLOW_CATALOG, WORKFLOWS

router = APIRouter(tags=["agents"])
tools.load_all()

READ = require("ai:agents:read")
RUN = require("ai:agents:run")
MANAGE = require("ai:agents:manage")


# ------------------------------------------------------------------------------------------------ catalogue
@router.get("/agents/catalog")
def catalog(user: Principal = Depends(READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    defs = {d.key: d for d in db.scalars(select(AgentDefinition))}
    last = dict(db.execute(select(AgentRun.agent_key, func.max(AgentRun.created_at)).where(AgentRun.agent_key.is_not(None)).group_by(AgentRun.agent_key)).all())
    agents = []
    for k, s in AGENT_SPECS.items():
        d = defs.get(k)
        agents.append({"key": k, "kind": "builtin", "name": s.name, "description": s.description, "responsibilities": s.responsibilities, "allowed_tools": s.allowed_tools,
                       "permission_level": s.permission_level, "input_schema": s.input_schema, "output_schema": s.output_schema, "skills": s.skills, "enabled": d.enabled if d else True,
                       "last_run_at": last.get(k).isoformat() if last.get(k) else None})
    custom = [{"key": d.key, "kind": "custom", "name": d.name, "description": d.description, "objective": d.objective, "allowed_tools": d.allowed_tools, "permission_level": d.permission_level,
               "enabled": d.enabled, "version": d.version, "created_by": d.created_by, "playbook": d.playbook, "business_rules": d.business_rules, "instructions": d.instructions,
               "last_run_at": last.get(d.key).isoformat() if last.get(d.key) else None} for d in defs.values() if d.kind == "custom"]
    from app.modules.ai.llm import get_provider

    try:
        p = get_provider()
        mode = {"mode": "llm" if p.available else "deterministic", "provider": p.name, "model": p.model}
    except Exception:  # noqa: BLE001
        mode = {"mode": "deterministic", "provider": "none", "model": ""}
    return {"agents": agents, "custom_agents": custom, "workflows": WORKFLOW_CATALOG, "ai": mode, "governance": {"auto_investigate": bool(pr.ss.get_setting("agents.auto_investigate", False)),
            "proposal_ttl_min": pr.ss.get_setting("agents.proposal_ttl_min", 60), "autonomous_execution": False}}


@router.get("/agents/tools")
def list_tools(user: Principal = Depends(READ)) -> dict[str, Any]:
    return {"tools": [t.spec() for t in sorted(tools.REGISTRY.values(), key=lambda t: (t.kind, t.name)) if t.kind != "execute" or user.has("ai:approve")]}


@router.get("/agents/status")
def status(user: Principal = Depends(READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    pr.expire_stale(db)
    db.commit()
    counts = dict(db.execute(select(AgentRun.status, func.count()).group_by(AgentRun.status)).all())
    pend = db.scalar(select(func.count()).select_from(AiProposal).where(AiProposal.status == "pending")) or 0
    return {"runs": counts, "pending_proposals": pend, "scheduler": scheduler.scheduler._thread is not None and scheduler.scheduler._thread.is_alive()}


# ------------------------------------------------------------------------------------------------ runs
class RunBody(BaseModel):
    workflow: Optional[str] = None
    objective: Optional[str] = Field(default=None, max_length=2000)
    params: dict[str, Any] = {}
    agent_key: Optional[str] = None


@router.post("/agents/runs", status_code=202)
def start(body: RunBody, user: Principal = Depends(RUN), db: Session = Depends(get_db)) -> dict[str, Any]:
    return service.start_run(db, user, workflow=body.workflow, objective=body.objective, params=body.params, agent_key=body.agent_key)


@router.get("/agents/runs")
def runs(status: Optional[str] = None, workflow: Optional[str] = None, trigger: Optional[str] = None, asset_id: Optional[str] = None, mine: bool = False,
         page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=200), user: Principal = Depends(READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    items, total = service.list_runs(db, user, status=status, workflow=workflow, trigger=trigger, asset_id=asset_id, mine=mine, offset=(page - 1) * page_size, limit=page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/agents/runs/{run_id}")
def run_detail(run_id: str, after_seq: int = 0, steps: bool = True, user: Principal = Depends(READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    return service.get_run(db, user, run_id, steps=steps, after_seq=after_seq)


@router.post("/agents/runs/{run_id}/cancel")
def run_cancel(run_id: str, user: Principal = Depends(RUN), db: Session = Depends(get_db)) -> dict[str, Any]:
    return service.cancel_run(db, user, run_id)


@router.get("/agents/runs/{run_id}/artifacts/{artifact_id}")
def artifact(run_id: str, artifact_id: int, user: Principal = Depends(READ), db: Session = Depends(get_db)) -> Response:
    service._get_run_row(db, user, run_id)
    a = db.scalar(select(AgentArtifact).where(AgentArtifact.id == artifact_id, AgentArtifact.run_id == run_id))
    if a is None:
        raise not_found("artifact not found")
    return Response(content=a.content or b"", media_type=a.mime, headers={"Content-Disposition": f'attachment; filename="{a.name}"'})


# ------------------------------------------------------------------------------------------------ proposals / approvals
@router.get("/agents/proposals")
def proposals(status: Optional[str] = None, run_id: Optional[str] = None, asset_id: Optional[str] = None, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=200),
              user: Principal = Depends(READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    items, total = pr.list_proposals(db, user, status=status, run_id=run_id, asset_id=asset_id, offset=(page - 1) * page_size, limit=page_size)
    db.commit()
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/agents/proposals/{proposal_id}")
def proposal_detail(proposal_id: str, user: Principal = Depends(READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    return service.get_proposal(db, user, proposal_id)


class DecisionBody(BaseModel):
    comment: Optional[str] = Field(default=None, max_length=1000)


@router.post("/agents/proposals/{proposal_id}/approve")
def approve(proposal_id: str, body: DecisionBody, user: Principal = Depends(require("ai:approve")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Persists the approval, then executes on the worker pool (poll the proposal / listen on the `agents` WS channel)."""
    return service.approve(db, user, proposal_id, body.comment)


@router.post("/agents/proposals/{proposal_id}/reject")
def reject(proposal_id: str, body: DecisionBody, user: Principal = Depends(require("ai:approve")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return service.reject(db, user, proposal_id, body.comment)


@router.post("/agents/proposals/{proposal_id}/reopen")
def reopen(proposal_id: str, body: DecisionBody, user: Principal = Depends(RUN), db: Session = Depends(get_db)) -> dict[str, Any]:
    n = pr.reopen(db, user, proposal_id, body.comment)
    db.commit()
    return pr.proposal_out(n, db)


# ------------------------------------------------------------------------------------------------ agent builder
class DefBody(BaseModel):
    key: Optional[str] = None
    name: str
    description: Optional[str] = None
    objective: Optional[str] = None
    instructions: Optional[str] = None
    business_rules: Optional[list[str]] = None
    allowed_tools: list[str] = []
    permission_level: str = "analyse"
    playbook: list[dict[str, Any]] = []
    enabled: bool = True
    note: Optional[str] = None


@router.post("/agents/definitions/validate")
def validate_def(body: DefBody, user: Principal = Depends(MANAGE)) -> dict[str, Any]:
    errs = playbooks.validate_definition(body.model_dump())
    return {"valid": not errs, "errors": errs}


@router.post("/agents/definitions", status_code=201)
def create_def(body: DefBody, user: Principal = Depends(MANAGE), db: Session = Depends(get_db)) -> dict[str, Any]:
    d = playbooks.save_definition(db, user, body.model_dump(), None, body.note)
    db.commit()
    return playbooks.snapshot(d)


@router.put("/agents/definitions/{key}")
def update_def(key: str, body: DefBody, user: Principal = Depends(MANAGE), db: Session = Depends(get_db)) -> dict[str, Any]:
    d = playbooks.save_definition(db, user, body.model_dump(), key, body.note)
    db.commit()
    return playbooks.snapshot(d)


class EnableBody(BaseModel):
    enabled: bool


@router.patch("/agents/definitions/{key}/enabled")
def set_enabled(key: str, body: EnableBody, user: Principal = Depends(MANAGE), db: Session = Depends(get_db)) -> dict[str, Any]:
    d = db.scalar(select(AgentDefinition).where(AgentDefinition.key == key))
    if d is None:
        raise not_found("agent not found")
    before = d.enabled
    d.enabled = body.enabled
    audit.record(db, user, "agent.definition.enable" if body.enabled else "agent.definition.disable", "agent_definition", key, before={"enabled": before}, after={"enabled": body.enabled})
    db.commit()
    return {"key": key, "enabled": d.enabled}


@router.delete("/agents/definitions/{key}", status_code=204)
def delete_def(key: str, user: Principal = Depends(MANAGE), db: Session = Depends(get_db)) -> Response:
    d = db.scalar(select(AgentDefinition).where(AgentDefinition.key == key))
    if d is None:
        raise not_found("agent not found")
    if d.kind != "custom":
        raise conflict("built-in agents cannot be deleted (disable them instead)")
    audit.record(db, user, "agent.definition.delete", "agent_definition", key, before=playbooks.snapshot(d))
    db.delete(d)
    db.commit()
    return Response(status_code=204)


@router.get("/agents/definitions/{key}/versions")
def def_versions(key: str, user: Principal = Depends(READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.scalars(select(AgentDefinitionVersion).where(AgentDefinitionVersion.agent_key == key).order_by(AgentDefinitionVersion.version.desc())).all()
    return {"items": [{"version": r.version, "changed_by": r.changed_by, "note": r.note, "created_at": r.created_at.isoformat(), "snapshot": r.snapshot} for r in rows]}


# ------------------------------------------------------------------------------------------------ schedules
class ScheduleBody(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    workflow: Optional[str] = None
    agent_key: Optional[str] = None
    objective: Optional[str] = None
    params: dict[str, Any] = {}
    interval_min: Optional[int] = Field(default=None, ge=1, le=60 * 24 * 31)
    daily_at: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    enabled: bool = True
    notify_roles: Optional[list[str]] = None


def _sch_out(s: AgentSchedule) -> dict[str, Any]:
    return {"id": s.id, "name": s.name, "workflow": s.workflow, "agent_key": s.agent_key, "objective": s.objective, "params": s.params, "interval_min": s.interval_min, "daily_at": s.daily_at,
            "enabled": s.enabled, "notify_roles": s.notify_roles, "next_run_at": s.next_run_at.isoformat() if s.next_run_at else None, "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None,
            "last_run_id": s.last_run_id, "created_by": s.created_by}


def _check_sched(b: ScheduleBody) -> None:
    if bool(b.interval_min) == bool(b.daily_at):
        raise bad_request("give exactly one of interval_min or daily_at")
    if not (b.workflow or b.agent_key or b.objective):
        raise bad_request("give a workflow, an agent or an objective to run")
    if b.workflow and b.workflow not in WORKFLOWS and not b.workflow.startswith(("playbook:", "agent:")):
        raise bad_request(f"unknown workflow '{b.workflow}'")


@router.get("/agents/schedules")
def schedules(user: Principal = Depends(READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": [_sch_out(s) for s in db.scalars(select(AgentSchedule).order_by(AgentSchedule.id))]}


@router.post("/agents/schedules", status_code=201)
def create_schedule(body: ScheduleBody, user: Principal = Depends(MANAGE), db: Session = Depends(get_db)) -> dict[str, Any]:
    _check_sched(body)
    s = AgentSchedule(name=body.name, workflow=body.workflow, agent_key=body.agent_key, objective=body.objective, params=body.params, interval_min=body.interval_min, daily_at=body.daily_at,
                      enabled=body.enabled, notify_roles=body.notify_roles, created_by=user.username)
    s.next_run_at = scheduler.next_run_after(s, utcnow())
    db.add(s)
    db.flush()
    audit.record(db, user, "agent.schedule.create", "agent_schedule", s.id, after=_sch_out(s))
    db.commit()
    return _sch_out(s)


@router.put("/agents/schedules/{sid}")
def update_schedule(sid: int, body: ScheduleBody, user: Principal = Depends(MANAGE), db: Session = Depends(get_db)) -> dict[str, Any]:
    _check_sched(body)
    s = db.get(AgentSchedule, sid)
    if s is None:
        raise not_found("schedule not found")
    before = _sch_out(s)
    for f in ("name", "workflow", "agent_key", "objective", "params", "interval_min", "daily_at", "enabled", "notify_roles"):
        setattr(s, f, getattr(body, f))
    s.next_run_at = scheduler.next_run_after(s, utcnow()) if s.enabled else None
    audit.record(db, user, "agent.schedule.update", "agent_schedule", sid, before=before, after=_sch_out(s))
    db.commit()
    return _sch_out(s)


@router.delete("/agents/schedules/{sid}", status_code=204)
def delete_schedule(sid: int, user: Principal = Depends(MANAGE), db: Session = Depends(get_db)) -> Response:
    s = db.get(AgentSchedule, sid)
    if s is None:
        raise not_found("schedule not found")
    audit.record(db, user, "agent.schedule.delete", "agent_schedule", sid, before=_sch_out(s))
    db.delete(s)
    db.commit()
    return Response(status_code=204)


@router.post("/agents/schedules/{sid}/run-now", status_code=202)
def run_now(sid: int, user: Principal = Depends(RUN), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = db.get(AgentSchedule, sid)
    if s is None:
        raise not_found("schedule not found")
    out = service.start_run(db, user, workflow=s.workflow, objective=s.objective, params=dict(s.params or {}), agent_key=s.agent_key, trigger="schedule")
    s.last_run_at, s.last_run_id = utcnow(), out["id"]
    db.commit()
    return out
