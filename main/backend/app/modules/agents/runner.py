"""Run engine: executes workflows/playbooks on a background worker pool and records every step.

* `RunContext.call(agent, tool, **args)`  — the single choke point for tool use: agent whitelist, RBAC, input validation,
  approval gate (execute-class), timeout, error handling, step persistence, audit entry and a WebSocket `step` frame.
* `RunContext.delegate(agent, task, **kw)` — the orchestrator hands a task to a specialised agent; child steps carry
  `parent_seq`, which is how the UI draws the delegation graph.
* Runs execute in the background (the user keeps working); completion creates a notification and a `run_finished` frame.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutTimeout
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from sqlalchemy import func, select

from app.core import audit
from app.core import settings_service as ss
from app.core.audit import jsonable
from app.core.db import session_scope
from app.core.principal import Principal
from app.models.base import utcnow
from app.modules.agents import events, tools
from app.modules.agents.models import AgentDefinition, AgentRun, AgentStep, AiApproval, AiProposal
from app.modules.agents.tools import ApprovalToken, ToolCtx, ToolError

log = logging.getLogger("agents.runner")

STEP_JSON_LIMIT = 60_000  # chars of serialised input/output kept per step


class StepFailed(RuntimeError):
    """A required step failed — the run stops with this message."""


class RunCancelled(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------ helpers
def clip(obj: Any, limit: int = STEP_JSON_LIMIT) -> Any:
    """JSON-safe copy; oversized payloads are replaced by a truncated preview so the DB never bloats."""
    import json

    safe = jsonable(obj)
    try:
        s = json.dumps(safe, default=str)
    except Exception:  # noqa: BLE001
        return {"_unserialisable": str(obj)[:500]}
    if len(s) <= limit:
        return safe
    return {"_truncated": True, "chars": len(s), "preview": s[:limit]}


def new_run_id() -> str:
    return f"RUN-{utcnow():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"


@dataclass
class StepResult:
    ok: bool
    output: Any = None
    summary: str = ""
    evidence: Optional[dict] = None
    confidence: Optional[float] = None
    confidence_basis: Optional[str] = None
    data_class: Optional[str] = None
    error: Optional[str] = None
    seq: Optional[int] = None


# ------------------------------------------------------------------------------------------------ pools
_lock = threading.Lock()
_run_pool: Optional[ThreadPoolExecutor] = None
_tool_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="agent-tool")


def run_pool() -> ThreadPoolExecutor:
    global _run_pool
    with _lock:
        if _run_pool is None:
            try:
                n = int(ss.get_setting("agents.worker_threads", 4))
            except Exception:  # noqa: BLE001
                n = 4
            _run_pool = ThreadPoolExecutor(max_workers=max(1, n), thread_name_prefix="agent-run")
        return _run_pool


def allowed_tools_for(agent_key: str) -> Optional[frozenset[str]]:
    """Whitelist of tools an agent may use. None = unknown agent."""
    from app.modules.agents.agents import AGENT_SPECS, SYSTEM_AGENT_TOOLS

    if agent_key in AGENT_SPECS:
        return frozenset(AGENT_SPECS[agent_key].allowed_tools)
    if agent_key in SYSTEM_AGENT_TOOLS:
        return frozenset(SYSTEM_AGENT_TOOLS[agent_key])
    with session_scope() as db:
        d = db.scalar(select(AgentDefinition).where(AgentDefinition.key == agent_key))
        if d is not None and d.enabled:
            # custom agents can never hold execute-class tools (enforced again at save time)
            return frozenset(t for t in (d.allowed_tools or []) if t in tools.REGISTRY and tools.REGISTRY[t].kind != "execute")
    return None


# ------------------------------------------------------------------------------------------------ run context
class RunContext:
    def __init__(self, run_id: str, user: Principal, params: Optional[dict] = None, *, approval: Optional[ApprovalToken] = None, sim: Any = None):
        tools.load_all()
        self.run_id = run_id
        self.user = user
        self.params = params or {}
        self.approval = approval
        self.sim = sim
        self.results: dict[str, Any] = {}  # tool name -> last output (convenience for workflows)
        self.proposal_ids: list[str] = []
        with session_scope() as db:
            self.seq = db.scalar(select(func.coalesce(func.max(AgentStep.seq), 0)).where(AgentStep.run_id == run_id)) or 0
        self._parents: list[Optional[int]] = [None]
        self._agents: list[str] = ["orchestrator"]
        self._lock = threading.Lock()

    # ---- cancellation
    def check_cancel(self) -> None:
        with session_scope() as db:
            if db.scalar(select(AgentRun.cancel_requested).where(AgentRun.id == self.run_id)):
                raise RunCancelled("run cancelled by user")

    # ---- step persistence
    def _begin(self, agent: str, tool: str, kind: str, title: Optional[str], inp: Any) -> int:
        with self._lock:
            self.seq += 1
            seq = self.seq
        with session_scope() as db:
            db.add(AgentStep(run_id=self.run_id, seq=seq, parent_seq=self._parents[-1], agent=agent, tool=tool, kind=kind, title=title,
                             input=clip(inp), status="running", started_at=utcnow()))
            run = db.get(AgentRun, self.run_id)
            if run is not None:
                run.n_steps = seq
        events.emit("step", run_id=self.run_id, seq=seq, parent_seq=self._parents[-1], agent=agent, tool=tool, kind=kind, title=title, status="running")
        return seq

    def _finish(self, seq: int, agent: str, tool: str, kind: str, *, status: str, duration_ms: float, output: Any = None, summary: str = "",
                evidence: Any = None, confidence: Optional[float] = None, data_class: Optional[str] = None, error: Optional[str] = None,
                audit_action: Optional[str] = None) -> None:
        with session_scope() as db:
            st = db.scalar(select(AgentStep).where(AgentStep.run_id == self.run_id, AgentStep.seq == seq))
            if st is not None:
                st.status, st.duration_ms, st.output, st.summary = status, duration_ms, clip(output), (summary or "")[:4000]
                st.evidence, st.confidence, st.data_class, st.error = clip(evidence), confidence, data_class, (error or None)
            audit.record(db, self.user, audit_action or f"agent.tool.{tool}", "agent_run", self.run_id,
                         outcome="success" if status == "ok" else ("denied" if status == "denied" else "failure"),
                         detail={"seq": seq, "agent": agent, "tool": tool, "kind": kind, "duration_ms": round(duration_ms, 1), "error": error,
                                 "approval_ref": self.approval.approval_ref if self.approval else None})
        events.emit("step", run_id=self.run_id, seq=seq, parent_seq=None, agent=agent, tool=tool, kind=kind, status=status, summary=(summary or "")[:300],
                    duration_ms=round(duration_ms, 1), confidence=confidence, data_class=data_class, error=error)

    # ---- tool call
    def call(self, agent: str, tool: str, *, step_title: Optional[str] = None, required: bool = True, **args: Any) -> StepResult:
        self.check_cancel()
        td = tools.REGISTRY.get(tool)
        kind = td.kind if td else "read"
        seq = self._begin(agent, tool, kind, step_title or (td.description.split(".")[0] if td else tool), args)
        t0 = time.perf_counter()
        wl = allowed_tools_for(agent)
        try:
            if td is None:
                raise ToolError(f"unknown tool '{tool}'")
            if wl is None or tool not in wl:
                raise tools.PermissionDenied(f"agent '{agent}' is not allowed to use tool '{tool}'")
            fut = _tool_pool.submit(self._run_tool, agent, tool, args)
            try:
                out: tools.ToolOut = fut.result(timeout=td.timeout_s)
            except FutTimeout as e:
                raise ToolError(f"tool '{tool}' timed out after {td.timeout_s:.0f}s") from e
        except Exception as e:  # noqa: BLE001
            ms = (time.perf_counter() - t0) * 1000
            denied = isinstance(e, (tools.PermissionDenied, tools.ApprovalRequired))
            msg = f"{type(e).__name__}: {e}" if not isinstance(e, ToolError) else str(e)
            if not isinstance(e, ToolError):
                log.exception("tool %s crashed", tool)
            self._finish(seq, agent, tool, kind, status="denied" if denied else "error", duration_ms=ms, error=msg)
            if required:
                raise StepFailed(f"{tool}: {msg}") from e
            return StepResult(ok=False, error=msg, seq=seq)
        ms = (time.perf_counter() - t0) * 1000
        self._finish(seq, agent, tool, kind, status="ok", duration_ms=ms, output=out.output, summary=out.summary, evidence=out.evidence,
                     confidence=out.confidence, data_class=out.data_class)
        self.results[tool] = out.output
        return StepResult(ok=True, output=out.output, summary=out.summary, evidence=out.evidence, confidence=out.confidence,
                          confidence_basis=out.confidence_basis, data_class=out.data_class, seq=seq)

    def _run_tool(self, agent: str, tool: str, args: dict) -> tools.ToolOut:
        with session_scope() as db:
            ctx = ToolCtx(db=db, user=self.user, run_id=self.run_id, agent=agent, approval=self.approval, sim=self.sim)
            out = tools.invoke(ctx, tool, args)
            out.output = jsonable(out.output)
            if tool == "proposal.create" and isinstance(out.output, dict) and out.output.get("proposal_id"):
                self.proposal_ids.append(out.output["proposal_id"])
            return out

    # ---- delegation
    def delegate(self, agent_key: str, task: str, **kw: Any) -> dict[str, Any]:
        """Orchestrator → specialised agent. Returns the agent's result dict (always has `summary`)."""
        from app.modules.agents.agents import AGENT_SPECS, make_agent

        self.check_cancel()
        spec = AGENT_SPECS.get(agent_key)
        with session_scope() as db:
            enabled = db.scalar(select(AgentDefinition.enabled).where(AgentDefinition.key == agent_key))
        if enabled is False:
            raise StepFailed(f"agent '{agent_key}' is disabled by an administrator")
        title = f"{spec.name if spec else agent_key}: {task.replace('_', ' ')}"
        seq = self._begin("orchestrator", f"delegate:{agent_key}.{task}", "delegate", title, kw)
        t0 = time.perf_counter()
        self._parents.append(seq)
        self._agents.append(agent_key)
        try:
            agent = make_agent(agent_key, self)
            fn = getattr(agent, task, None)
            if fn is None:
                raise StepFailed(f"agent '{agent_key}' has no skill '{task}'")
            res = fn(**kw) or {}
            res.setdefault("summary", "")
        except Exception as e:  # noqa: BLE001
            self._parents.pop()
            self._agents.pop()
            self._finish(seq, "orchestrator", f"delegate:{agent_key}.{task}", "delegate", status="error", duration_ms=(time.perf_counter() - t0) * 1000,
                         error=str(e), audit_action="agent.delegate")
            raise
        self._parents.pop()
        self._agents.pop()
        self._finish(seq, "orchestrator", f"delegate:{agent_key}.{task}", "delegate", status="ok", duration_ms=(time.perf_counter() - t0) * 1000,
                     output=res, summary=str(res.get("summary", "")), evidence=res.get("evidence"), confidence=res.get("confidence"),
                     data_class=res.get("data_class"), audit_action="agent.delegate")
        return res

    def note(self, agent: str, title: str, output: Any = None, summary: str = "", kind: str = "plan") -> int:
        """Record a non-tool step (plan, decision, correlation) for transparency."""
        seq = self._begin(agent, kind, kind, title, None)
        self._finish(seq, agent, kind, kind, status="ok", duration_ms=0.0, output=output, summary=summary or title, audit_action=f"agent.{kind}")
        return seq

    plan_locked: bool = False  # True while an embedded sub-workflow runs inside a parent run (D6): it must not replace the parent's plan

    def set_plan(self, plan: list[dict[str, Any]]) -> None:
        if not self.plan_locked:
            with session_scope() as db:
                r = db.get(AgentRun, self.run_id)
                if r is not None:
                    r.plan = clip(plan)
        self.note("orchestrator", "Sub-plan" if self.plan_locked else "Execution plan", output={"plan": plan},
                  summary=" → ".join(f"{p.get('agent')}:{p.get('task')}" for p in plan), kind="plan")


# ------------------------------------------------------------------------------------------------ run lifecycle
def create_run(db, *, workflow: str, user: Principal, params: Optional[dict] = None, objective: Optional[str] = None, trigger: str = "manual",
               agent_key: Optional[str] = None, parent_run_id: Optional[str] = None, correlation_id: Optional[str] = None,
               asset_id: Optional[str] = None) -> AgentRun:
    run = AgentRun(id=new_run_id(), workflow=workflow, agent_key=agent_key, objective=objective, params=jsonable(params or {}), trigger=trigger, status="queued",
                   user_id=user.id, username=user.username, correlation_id=correlation_id or uuid.uuid4().hex[:12], parent_run_id=parent_run_id,
                   asset_id=asset_id or (params or {}).get("asset_id") or (params or {}).get("feeder_id"))
    db.add(run)
    audit.record(db, user, "agent.run.create", "agent_run", run.id, after={"workflow": workflow, "trigger": trigger}, detail={"params": params, "objective": objective})
    db.flush()
    return run


def submit(run_id: str, user: Principal, sim: Any = None) -> Future:
    return run_pool().submit(execute_run, run_id, user, sim)


def _pending_proposals(db, run_id: str) -> int:
    return db.scalar(select(func.count()).select_from(AiProposal).where(AiProposal.run_id == run_id, AiProposal.status.in_(("pending", "approved", "executing")))) or 0


def execute_run(run_id: str, user: Principal, sim: Any = None) -> None:
    from app.modules.agents import workflows

    with session_scope() as db:
        run = db.get(AgentRun, run_id)
        if run is None:
            return
        if run.status == "cancelled" or run.cancel_requested:
            run.status, run.finished_at = "cancelled", utcnow()
            return
        run.status, run.started_at = "running", utcnow()
        wf, params, objective, agent_key = run.workflow, dict(run.params or {}), run.objective, run.agent_key
    events.emit("run_started", run_id=run_id, workflow=wf, objective=objective, user=user.username)
    ctx = RunContext(run_id, user, params, sim=sim)
    status, error, result = "completed", None, {}
    try:
        result = workflows.run_workflow(ctx, wf, params, objective, agent_key=agent_key) or {}
    except RunCancelled:
        status, error = "cancelled", "cancelled by user"
    except StepFailed as e:
        status, error = "failed", str(e)
        log.warning("run %s failed: %s", run_id, e)
    except Exception as e:  # noqa: BLE001
        status, error = "failed", f"{type(e).__name__}: {e}"
        log.exception("run %s crashed", run_id)
    with session_scope() as db:
        run = db.get(AgentRun, run_id)
        if status == "completed" and _pending_proposals(db, run_id):
            status = "awaiting_approval"
        run.status, run.finished_at, run.error = status, utcnow(), error
        run.summary = (result or {}).get("summary") if status != "failed" else (result or {}).get("summary") or f"Run failed: {error}"
        run.result = clip(result.get("result") if isinstance(result, dict) and "result" in result else result)
        run.confidence, run.confidence_basis = (result or {}).get("confidence"), (result or {}).get("confidence_basis")
        run.llm_used = bool((result or {}).get("llm_used"))
        audit.record(db, user, "agent.run.finish", "agent_run", run_id, outcome="success" if status != "failed" else "failure",
                     after={"status": status}, detail={"error": error, "proposals": ctx.proposal_ids})
        events.notify_user(db, user_id=run.user_id, username=run.username, subject=f"Agent run {run_id} {status.replace('_', ' ')}",
                           body=(run.summary or error or "")[:800], kind="agent_run", meta={"run_id": run_id, "status": status, "proposals": ctx.proposal_ids})
    events.emit("run_finished", run_id=run_id, status=status, summary=(result or {}).get("summary"), error=error, proposals=ctx.proposal_ids, workflow=wf)


def cancel_run(db, user: Principal, run_id: str) -> AgentRun:
    run = db.get(AgentRun, run_id)
    if run is None:
        from app.core.errors import not_found

        raise not_found("run not found")
    if run.status in ("completed", "failed", "cancelled"):
        from app.core.errors import conflict

        raise conflict(f"run is already {run.status}")
    run.cancel_requested = True
    if run.status == "queued":
        run.status, run.finished_at = "cancelled", utcnow()
    audit.record(db, user, "agent.run.cancel", "agent_run", run_id)
    db.flush()
    return run


def refresh_run_after_decision(db, run_id: Optional[str]) -> None:
    """When the last proposal of an `awaiting_approval` run is decided/executed, the run completes."""
    if not run_id:
        return
    db.flush()  # sessions here do not autoflush: make this transaction's proposal status visible to the query below
    run = db.get(AgentRun, run_id)
    if run is None or run.status != "awaiting_approval":
        return
    if _pending_proposals(db, run_id):
        return
    props = db.scalars(select(AiProposal).where(AiProposal.run_id == run_id)).all()
    line = "; ".join(f"{p.id}: {p.status}" for p in props)
    run.status, run.finished_at = "completed", utcnow()
    run.summary = (run.summary or "") + f"\n\nDecisions: {line}."
    db.flush()
    events.emit("run_finished", run_id=run_id, status="completed", summary=run.summary, workflow=run.workflow, proposals=[p.id for p in props])


# ------------------------------------------------------------------------------------------------ approved execution
def run_execution(proposal_id: str, token: ApprovalToken, executor: Principal, *, sim: Any = None) -> dict[str, Any]:
    """Carry out an APPROVED, already-consumed proposal. Runs as the approving human (re-loaded permissions)."""
    from app.modules.agents import proposals as pr

    with session_scope() as db:
        p = db.get(AiProposal, proposal_id)
        ap = db.scalar(select(AiApproval).where(AiApproval.proposal_id == proposal_id, AiApproval.approval_ref == token.approval_ref))
        user = pr._approver_principal(db, ap.approver_id if ap else None, executor)
        run_id = p.run_id
        payload = dict(p.payload or {})
        title, severity, asset_id, ptype, ref_asset_type = p.title, p.severity, p.target_asset_id, p.type, p.target_asset_type
        if not run_id:  # proposals created outside a run still get a visible, auditable timeline
            r = create_run(db, workflow="execution", user=user, params={"proposal_id": proposal_id}, objective=f"Execute {proposal_id}", trigger="manual", asset_id=asset_id)
            r.status, r.started_at = "running", utcnow()
            run_id = r.id
            p.run_id = run_id
    ctx = RunContext(run_id, user, {"proposal_id": proposal_id}, approval=token, sim=sim)
    ctx.note("execution", f"Executing approved proposal {proposal_id} ({token.approval_ref})", output={"approved_by": token.approver, "hash": token.payload_hash},
             summary=f"Approved by {token.approver}; payload hash verified against the database", kind="plan")
    results: list[dict[str, Any]] = []
    failed = False
    for i, act in enumerate(payload.get("actions", [])):
        typ = act.get("type")
        if failed:
            results.append({"index": i, "type": typ, "status": "skipped", "reason": "an earlier action failed"})
            continue
        if typ == "advice":
            results.append({"index": i, "type": typ, "status": "noted", "detail": act.get("detail")})
            continue
        tool_name = {"switching": "execute.switching", "publish": "execute.publish_insight"}.get(typ or "")
        if tool_name is None:
            results.append({"index": i, "type": typ, "status": "failed", "error": "unsupported action type"})
            failed = True
            continue
        args = dict(act.get("args") or {})
        if typ == "publish":
            args.setdefault("approved_by", token.approver)
            args["approval_ref"] = token.approval_ref
            args.setdefault("correlation_id", run_id)
        else:
            args["approval_ref"] = token.approval_ref
            args.setdefault("requested_by", token.approver)
        res = ctx.call("execution", tool_name, step_title=act.get("title") or f"{typ} {args.get('asset_id', '')}".strip(), required=False, **args)
        if res.ok:
            r_ok = True
            if typ == "publish":
                r_ok = bool((res.output or {}).get("all_acked"))
            results.append({"index": i, "type": typ, "status": "ok" if r_ok else "failed", "result": res.output,
                            **({} if r_ok else {"error": "not every target system acknowledged the message with a verified checksum"})})
            failed = failed or not r_ok
        else:
            results.append({"index": i, "type": typ, "status": "failed", "error": res.error})
            failed = True
    verification = None
    if payload.get("verify") and not failed:
        v = ctx.call("execution", "verify.effect", step_title="Verify the effect in live telemetry", required=False, **payload["verify"])
        verification = v.output if v.ok else {"ok": False, "error": v.error}
    ok_all = not failed
    execution = {"status": "executed" if ok_all else "failed", "approval_ref": token.approval_ref, "approved_by": token.approver, "actions": results,
                 "verification": verification, "finished_at": utcnow().isoformat()}
    with session_scope() as db:
        p = db.get(AiProposal, proposal_id)
        p.status, p.execution, p.executed_at = ("executed" if ok_all else "failed"), clip(execution), utcnow()
        audit.record(db, user, "agent.proposal.executed" if ok_all else "agent.proposal.execution_failed", "ai_proposal", proposal_id,
                     outcome="success" if ok_all else "failure", after={"status": p.status}, detail={"approval_ref": token.approval_ref, "actions": [(r["type"], r["status"]) for r in results]})
        refresh_run_after_decision(db, p.run_id)
        events.notify_user(db, user_id=user.id, username=user.username, subject=f"Proposal {proposal_id} {p.status}", body=p.title, kind="approval",
                           meta={"proposal_id": proposal_id})
    events.emit("proposal_updated", proposal_id=proposal_id, run_id=run_id, status="executed" if ok_all else "failed", approval_ref=token.approval_ref)
    return execution


def start_execution_async(proposal_id: str, executor: Principal, sim: Any = None) -> Future:
    """Request-handler friendly: performs the compare-and-set synchronously (so replays fail fast with 409) and runs the
    actions on the worker pool."""
    from app.modules.agents import proposals as pr

    with session_scope() as db:
        token = pr.begin_execution(db, proposal_id)
    return run_pool().submit(run_execution, proposal_id, token, executor, sim=sim)
