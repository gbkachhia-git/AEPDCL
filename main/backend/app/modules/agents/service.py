"""Public Python API of the agent framework — the Copilot, the REST router and the scheduler all go through this module.

    start_run(db, user, workflow=None, objective=None, params=None, agent_key=None, trigger="manual", wait=False, sim=None) -> dict
    get_run(db, user, run_id, steps=True)           -> dict   (run + ordered steps + delegation graph + proposals + artefacts)
    list_runs(db, user, ...)                         -> (items, total)
    cancel_run(db, user, run_id)                     -> dict
    list_pending_proposals(db, user)                 -> list[dict]
    get_proposal(db, user, proposal_id)              -> dict
    approve(db, user, proposal_id, comment=None, wait=False, sim=None) -> dict   (persists the approval, then executes)
    reject(db, user, proposal_id, comment=None)      -> dict
    ask_agent(db, user, agent_key, question, wait=True) -> dict   (single-agent question → one skill run)

`user` is a `Principal`. Every function enforces the RBAC/scope rules itself; callers must `db.commit()` is NOT required — these
functions commit what they must so a background worker can see it.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import scope_unit_ids
from app.core.errors import bad_request, forbidden, not_found
from app.core.principal import Principal
from app.modules.agents import proposals as pr
from app.modules.agents import runner
from app.modules.agents.agents import AGENT_SPECS
from app.modules.agents.models import AgentArtifact, AgentRun, AgentStep
from app.modules.agents.workflows import WORKFLOWS, route_objective

__all__ = ["start_run", "get_run", "list_runs", "cancel_run", "list_pending_proposals", "get_proposal", "approve", "reject", "ask_agent", "delegation_graph", "run_out", "step_out"]


def _iso(v) -> Optional[str]:
    return v.isoformat() if v else None


def run_out(r: AgentRun) -> dict[str, Any]:
    return {"id": r.id, "workflow": r.workflow, "agent_key": r.agent_key, "objective": r.objective, "params": r.params, "trigger": r.trigger, "status": r.status, "summary": r.summary,
            "confidence": r.confidence, "confidence_basis": r.confidence_basis, "error": r.error, "user": r.username, "correlation_id": r.correlation_id, "asset_id": r.asset_id,
            "llm_used": r.llm_used, "n_steps": r.n_steps, "plan": r.plan, "created_at": _iso(r.created_at), "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at),
            "duration_s": round((r.finished_at - r.started_at).total_seconds(), 1) if r.finished_at and r.started_at else None}


def step_out(s: AgentStep, full: bool = True) -> dict[str, Any]:
    d = {"seq": s.seq, "parent_seq": s.parent_seq, "agent": s.agent, "tool": s.tool, "kind": s.kind, "title": s.title, "summary": s.summary, "confidence": s.confidence,
         "data_class": s.data_class, "status": s.status, "error": s.error, "duration_ms": s.duration_ms, "started_at": _iso(s.started_at)}
    if full:
        d.update(input=s.input, output=s.output, evidence=s.evidence)
    return d


def delegation_graph(steps: list[AgentStep]) -> dict[str, Any]:
    """Orchestrator → agents → tools, with call counts (what the UI draws)."""
    nodes: dict[str, dict] = {"orchestrator": {"id": "orchestrator", "type": "orchestrator", "label": "Orchestrator", "calls": 0}}
    edges: dict[tuple[str, str], int] = {}
    seq_agent: dict[int, str] = {}
    for s in steps:
        if s.kind == "delegate":
            ag = s.tool.split(":", 1)[1].split(".")[0]
            seq_agent[s.seq] = ag
            nodes.setdefault(ag, {"id": ag, "type": "agent", "label": AGENT_SPECS[ag].name if ag in AGENT_SPECS else ag, "calls": 0})["calls"] += 1
            edges[("orchestrator", ag)] = edges.get(("orchestrator", ag), 0) + 1
    for s in steps:
        if s.kind in ("plan", "delegate"):
            continue
        ag = seq_agent.get(s.parent_seq) if s.parent_seq else s.agent
        if ag is None:
            ag = s.agent
        nodes.setdefault(ag, {"id": ag, "type": "agent" if ag in AGENT_SPECS else ("execution" if ag == "execution" else "agent"), "label": AGENT_SPECS[ag].name if ag in AGENT_SPECS else ag, "calls": 0})
        tid = f"tool:{s.tool}"
        nodes.setdefault(tid, {"id": tid, "type": "tool", "label": s.tool, "kind": s.kind, "calls": 0, "errors": 0})
        nodes[tid]["calls"] += 1
        if s.status != "ok":
            nodes[tid]["errors"] = nodes[tid].get("errors", 0) + 1
        edges[(ag, tid)] = edges.get((ag, tid), 0) + 1
        if ag == "execution":
            edges.setdefault(("orchestrator", "execution"), 1)
    return {"nodes": list(nodes.values()), "edges": [{"from": a, "to": b, "calls": n} for (a, b), n in edges.items()]}


def _visible(db: Session, user: Principal, r: AgentRun) -> bool:
    if user.has("ai:agents:manage") or r.user_id == user.id or user.has("ai:approve"):
        return pr.asset_in_scope(db, user, r.asset_id)
    return False


def _get_run_row(db: Session, user: Principal, run_id: str) -> AgentRun:
    r = db.get(AgentRun, run_id)
    if r is None or not _visible(db, user, r):
        raise not_found("run not found")
    return r


def start_run(db: Session, user: Principal, *, workflow: Optional[str] = None, objective: Optional[str] = None, params: Optional[dict] = None, agent_key: Optional[str] = None,
              trigger: str = "manual", wait: bool = False, sim: Any = None, correlation_id: Optional[str] = None, timeout_s: float = 600.0) -> dict[str, Any]:
    if not user.has("ai:agents:run"):
        raise forbidden("missing permission: ai:agents:run", "forbidden")
    params = dict(params or {})
    wf = workflow
    if agent_key:
        from app.modules.agents.models import AgentDefinition

        d = db.scalar(select(AgentDefinition).where(AgentDefinition.key == agent_key))
        if d is None or not d.enabled:
            raise not_found("agent not found or disabled")
        wf = f"playbook:{agent_key}" if d.kind == "custom" else f"agent:{agent_key}"
    elif not wf:
        if not (objective or "").strip():
            raise bad_request("give a workflow or an objective")
        wf = "auto"
    if wf not in WORKFLOWS and wf != "auto" and not wf.startswith(("playbook:", "agent:")):
        raise bad_request(f"unknown workflow '{wf}'; choose one of {', '.join(WORKFLOWS)}")
    if wf.startswith("agent:") and wf.split(":", 1)[1] not in AGENT_SPECS:
        raise bad_request("unknown agent")
    for k in ("asset_id", "feeder_id", "substation_id"):
        if params.get(k) and not pr.asset_in_scope(db, user, params[k]):
            raise forbidden(f"{params[k]} is outside your data scope", "out_of_scope")
    run = runner.create_run(db, workflow=wf, user=user, params=params, objective=objective, trigger=trigger, agent_key=agent_key, correlation_id=correlation_id)
    db.commit()
    fut = runner.submit(run.id, user, sim)
    if wait:
        try:
            fut.result(timeout=timeout_s)
        except Exception:  # noqa: BLE001 — the run records its own failure
            pass
        db.expire_all()
        return get_run(db, user, run.id)
    return run_out(run)


def get_run(db: Session, user: Principal, run_id: str, steps: bool = True, after_seq: int = 0) -> dict[str, Any]:
    r = _get_run_row(db, user, run_id)
    out = run_out(r)
    rows = db.scalars(select(AgentStep).where(AgentStep.run_id == run_id, AgentStep.seq > after_seq).order_by(AgentStep.seq)).all()
    if steps:
        out["steps"] = [step_out(s) for s in rows]
        allrows = rows if after_seq == 0 else db.scalars(select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.seq)).all()
        out["graph"] = delegation_graph(list(allrows))
    out["result"] = r.result
    props = db.scalars(select(pr.AiProposal).where(pr.AiProposal.run_id == run_id).order_by(pr.AiProposal.created_at)).all()
    out["proposals"] = [pr.proposal_out(p, db, detail=False) for p in props]
    arts = db.execute(select(AgentArtifact.id, AgentArtifact.name, AgentArtifact.mime, AgentArtifact.size).where(AgentArtifact.run_id == run_id)).all()
    out["artifacts"] = [{"id": a, "name": n, "mime": m, "size": s} for a, n, m, s in arts]
    return out


def list_runs(db: Session, user: Principal, *, status: Optional[str] = None, workflow: Optional[str] = None, trigger: Optional[str] = None, asset_id: Optional[str] = None,
              mine: bool = False, offset: int = 0, limit: int = 50) -> tuple[list[dict[str, Any]], int]:
    conds = []
    if status:
        conds.append(AgentRun.status.in_([s for s in status.split(",") if s]))
    if workflow:
        conds.append(AgentRun.workflow == workflow)
    if trigger:
        conds.append(AgentRun.trigger == trigger)
    if asset_id:
        conds.append(AgentRun.asset_id == asset_id)
    if mine or not (user.has("ai:agents:manage") or user.has("ai:approve")):
        conds.append(AgentRun.user_id == user.id)
    total = db.scalar(select(func.count()).select_from(AgentRun).where(*conds)) or 0
    rows = db.scalars(select(AgentRun).where(*conds).order_by(AgentRun.created_at.desc()).offset(offset).limit(limit)).all()
    ids = scope_unit_ids(db, user)
    items = [run_out(r) for r in rows if ids is None or pr.asset_in_scope(db, user, r.asset_id)]
    return items, total


def cancel_run(db: Session, user: Principal, run_id: str) -> dict[str, Any]:
    r = _get_run_row(db, user, run_id)
    if r.user_id != user.id and not user.has("ai:agents:manage"):
        raise forbidden("only the starter or an agent manager can cancel a run", "forbidden")
    runner.cancel_run(db, user, run_id)
    db.commit()
    return run_out(db.get(AgentRun, run_id))


def list_pending_proposals(db: Session, user: Principal) -> list[dict[str, Any]]:
    items, _ = pr.list_proposals(db, user, status="pending", limit=200)
    db.commit()
    return items


def get_proposal(db: Session, user: Principal, proposal_id: str) -> dict[str, Any]:
    p = pr.get_proposal(db, user, proposal_id)
    return pr.proposal_out(p, db)


def approve(db: Session, user: Principal, proposal_id: str, comment: Optional[str] = None, *, wait: bool = False, sim: Any = None, execute: bool = True, timeout_s: float = 600.0) -> dict[str, Any]:
    """Persist the human approval, then execute (on the worker pool; `wait=True` blocks until finished)."""
    p = pr.decide(db, user, proposal_id, "approve", comment)
    db.commit()
    out: dict[str, Any] = {"proposal": pr.proposal_out(p, db)}
    if execute:
        fut = runner.start_execution_async(proposal_id, user, sim)
        if wait:
            try:
                out["execution"] = fut.result(timeout=timeout_s)
            except Exception as e:  # noqa: BLE001
                out["execution"] = {"status": "failed", "error": str(e)}
            db.expire_all()
            out["proposal"] = pr.proposal_out(pr.get_proposal(db, user, proposal_id), db)
    return out


def reject(db: Session, user: Principal, proposal_id: str, comment: Optional[str] = None) -> dict[str, Any]:
    p = pr.decide(db, user, proposal_id, "reject", comment)
    db.commit()
    return pr.proposal_out(p, db)


def ask_agent(db: Session, user: Principal, agent_key: str, question: str, *, wait: bool = True, sim: Any = None) -> dict[str, Any]:
    """Single-agent question: picks the agent's primary skill and the first asset id found in the question."""
    spec = AGENT_SPECS.get(agent_key)
    if spec is None:
        raise not_found("unknown agent")
    _, found, _ = route_objective(question)
    args: dict[str, Any] = {}
    skill = spec.skills[0]
    if found.get("asset_id") and "confirm_overload" in spec.skills:  # a named asset: confirm it instead of scanning the whole grid
        skill = "confirm_overload"
    needs = {"scan_issues": [], "confirm_overload": ["asset_id"], "asset_context": ["asset_id"], "assess_asset": ["asset_id"], "locate_fault": ["feeder_id"], "analyse_losses": [],
             "assess": ["asset_id"], "analyse_violations": [], "analyse_outage": ["feeder_id"], "energy_picture": [], "plan_capacity": ["asset_id"]}.get(skill, [])
    for k in needs:
        v = found.get(k) or (found.get("asset_id") if k == "feeder_id" else None)
        if not v:
            raise bad_request(f"{spec.name} needs a {k.replace('_', ' ')} in the question (e.g. DT-0042 / FDR-SS01-01)")
        args[k] = v
    for k in ("feeder_id", "substation_id"):
        if skill in ("analyse_losses", "analyse_violations") and found.get(k):
            args[k] = found[k]
    return start_run(db, user, workflow=f"agent:{agent_key}", params={"skill": skill, "args": args}, objective=question, trigger="chat", wait=wait, sim=sim)
