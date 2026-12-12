"""Scheduled and alert-triggered agent runs, built-in agent seeding and restart recovery. All time-dependent logic takes an
injectable clock (`tick(now=…)`) so it is testable without sleeping."""
from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select, update

from app.core import audit
from app.core import settings_service as ss
from app.core.bus import bus
from app.core.db import session_scope
from app.core.deps import load_principal
from app.core.principal import Principal
from app.models.base import utcnow
from app.models.security import User
from app.modules.agents import events, runner
from app.modules.agents.agents import AGENT_SPECS, _issue_type
from app.modules.agents.models import AgentDefinition, AgentRun, AgentSchedule, AiProposal

log = logging.getLogger("agents.scheduler")
IST = ZoneInfo("Asia/Kolkata")

SYSTEM_PRINCIPAL = Principal(id=0, username="system:agents", full_name="Agent scheduler", email=None, roles=("system_agent",), is_active=True,
                             permissions=frozenset({"ai:agents:run", "ai:agents:read", "assets:read", "telemetry:read", "alerts:read", "outages:read", "loadflow:read", "reports:generate", "knowledge:read",
                                                    "dashboard:read"}))  # no ai:approve, no ops:switch, no integration:publish — investigation only


# ------------------------------------------------------------------------------------------------ seeding / recovery
def seed_builtin_agents() -> int:
    n = 0
    with session_scope() as db:
        have = set(db.scalars(select(AgentDefinition.key)))
        for k, s in AGENT_SPECS.items():
            if k in have:
                continue
            db.add(AgentDefinition(key=k, kind="builtin", name=s.name, description=s.description, responsibilities=s.responsibilities, allowed_tools=s.allowed_tools,
                                   input_schema=s.input_schema, output_schema=s.output_schema, permission_level=s.permission_level, enabled=True, version=1, created_by="system"))
            n += 1
    return n


def recover_after_restart() -> dict[str, int]:
    """Runs/executions interrupted by a process restart must not stay 'running' forever."""
    with session_scope() as db:
        r = db.execute(update(AgentRun).where(AgentRun.status.in_(("queued", "running"))).values(status="failed", error="interrupted by a server restart", finished_at=utcnow())).rowcount
        p = db.execute(update(AiProposal).where(AiProposal.status == "executing").values(status="failed", execution={"status": "interrupted", "reason": "server restarted during execution — verify the field state before re-proposing"})).rowcount
    return {"runs": r or 0, "proposals": p or 0}


# ------------------------------------------------------------------------------------------------ schedules
def next_run_after(sch: AgentSchedule, after: datetime) -> Optional[datetime]:
    if sch.interval_min:
        return after + timedelta(minutes=int(sch.interval_min))
    if sch.daily_at:
        hh, mm = (int(x) for x in sch.daily_at.split(":"))
        local = after.astimezone(IST)
        cand = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= local:
            cand += timedelta(days=1)
        return cand.astimezone(timezone.utc)
    return None


def _principal_for(db, username: Optional[str]) -> Optional[Principal]:
    if not username:
        return None
    u = db.scalar(select(User).where(User.username == username))
    if u is None or not u.is_active:
        return None
    return load_principal(db, u.id)


def tick(now: Optional[datetime] = None) -> dict[str, Any]:
    """One scheduler pass: expire stale proposals, start due schedules. Returns what it did."""
    from app.modules.agents import proposals as pr
    from app.modules.agents.workflows import WORKFLOWS

    now = now or utcnow()
    started: list[str] = []
    with session_scope() as db:
        expired = pr.expire_stale(db)
        due = db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True), AgentSchedule.next_run_at.is_not(None), AgentSchedule.next_run_at <= now)).all()
        for sch in due:
            user = _principal_for(db, sch.created_by)
            sch.last_run_at = now
            sch.next_run_at = next_run_after(sch, now)
            if user is None or not user.has("ai:agents:run"):
                audit.record(db, "system:agents", "agent.schedule.skip", "agent_schedule", sch.id, outcome="denied", detail={"reason": "creator missing/inactive/not permitted"})
                continue
            wf = sch.workflow or ("auto" if sch.objective else None)
            if sch.agent_key:
                d = db.scalar(select(AgentDefinition).where(AgentDefinition.key == sch.agent_key))
                wf = f"playbook:{sch.agent_key}" if d is not None and d.kind == "custom" else f"agent:{sch.agent_key}"
            if not wf or (wf not in WORKFLOWS and wf != "auto" and not wf.startswith(("playbook:", "agent:"))):
                continue
            run = runner.create_run(db, workflow=wf, user=user, params=dict(sch.params or {}), objective=sch.objective or f"Scheduled: {sch.name}", trigger="schedule", agent_key=sch.agent_key)
            sch.last_run_id = run.id
            started.append(run.id)
            db.flush()
            run_user, run_id = user, run.id
            db.commit()
            runner.submit(run_id, run_user)
    return {"expired": expired, "started": started}


# ------------------------------------------------------------------------------------------------ alert-triggered investigation
_WF_FOR = {"overload": "transformer_overload", "outage": "feeder_outage", "voltage": "voltage_violation", "loss": "high_power_loss"}


def on_alert_raised(topic: str, alert: Any) -> None:
    """Investigation-only: starts a run as the restricted system principal (cannot approve or execute). Setting-controlled."""
    try:
        if not ss.get_setting("agents.auto_investigate", False):
            return
        sev = (alert or {}).get("severity")
        if sev not in ("critical", "high"):
            return
        typ = _issue_type((alert or {}).get("category") or "")
        wf = _WF_FOR.get(typ)
        if not wf:
            return
        asset_id, atype = alert.get("asset_id"), alert.get("asset_type")
        if typ == "overload" and atype not in ("distribution_transformer", "power_transformer"):
            return
        params: dict[str, Any] = {"asset_id": asset_id} if typ == "overload" else {"feeder_id": alert.get("feeder_id") or asset_id}
        dedupe = timedelta(minutes=float(ss.get_setting("agents.auto_investigate_dedupe_min", 15)))
        with session_scope() as db:
            recent = db.scalar(select(AgentRun.id).where(AgentRun.trigger == "alert", AgentRun.asset_id == (params.get("asset_id") or params.get("feeder_id")), AgentRun.workflow == wf,
                                                         AgentRun.created_at >= utcnow() - dedupe).limit(1))
            if recent:
                return
            run = runner.create_run(db, workflow=wf, user=SYSTEM_PRINCIPAL, params=params, objective=f"Auto-investigation of alert {alert.get('id')}: {alert.get('title')}", trigger="alert",
                                    correlation_id=f"alert-{alert.get('id')}")
            run_id = run.id
        runner.submit(run_id, SYSTEM_PRINCIPAL)
    except Exception:  # noqa: BLE001
        log.exception("auto-investigation failed to start")


# ------------------------------------------------------------------------------------------------ thread
class Scheduler:
    def __init__(self, interval_s: float = 30.0):
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._unsub = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._unsub = bus.subscribe("alert.raised", on_alert_raised)
        self._thread = threading.Thread(target=self._loop, name="agent-scheduler", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                tick()
            except Exception:  # noqa: BLE001
                log.exception("scheduler tick failed")

    def stop(self) -> None:
        self._stop.set()
        if self._unsub:
            self._unsub()


scheduler = Scheduler()


def workers_enabled() -> bool:
    return os.environ.get("AGENTS_WORKERS", "true").lower() not in ("0", "false", "no")
