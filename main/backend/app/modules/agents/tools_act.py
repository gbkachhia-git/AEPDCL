"""Propose / execute / verify tools.

* `proposal.create`  (propose) — the only way agents/orchestrator influence the grid: records a pending proposal.
* `execute.switching`, `execute.publish_insight` (execute) — only reachable through `proposals.execute_proposal`; each call is
  refused by `tools.invoke` unless a persisted human approval for exactly that payload is verified in the database.
* `verify.effect` (read) — confirms in live telemetry that an executed action had the intended effect.
* `outages.fault_indication` (read) — the SCADA fault indication (faulted section switch / tripped breaker) from ingested events.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.core import settings_service as ss
from app.core.db import session_scope
from app.models.base import utcnow
from app.models.telemetry import TelemetryLatest
from app.modules.agents import proposals as pr
from app.modules.agents import simclient
from app.modules.agents.common import anchor, num, utc_iso
from app.modules.agents.tools import ToolCtx, ToolError, ToolOut, tool
from app.modules.agents.tools_read import FeederIn, _scoped

log = logging.getLogger("agents.act")


# ============================================================================================ propose
class ProposalIn(BaseModel):
    type: str
    title: str = Field(min_length=3, max_length=255)
    summary: str = ""
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    target_asset_id: Optional[str] = None
    actions: list[dict[str, Any]] = Field(min_length=1)
    verify: Optional[dict[str, Any]] = None
    expected_impact: Optional[dict[str, Any]] = None
    alternatives: Optional[list[Any]] = None
    evidence: Optional[dict[str, Any]] = None
    confidence: Optional[float] = None
    confidence_basis: Optional[str] = None
    data_class: str = "ai_inferred"

    @field_validator("type")
    @classmethod
    def _t(cls, v: str) -> str:
        if v not in pr.PROPOSAL_TYPES:
            raise ValueError(f"type must be one of {pr.PROPOSAL_TYPES}")
        return v

    @field_validator("actions")
    @classmethod
    def _a(cls, acts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for a in acts:
            t = a.get("type")
            if t not in pr.ACTION_TYPES:
                raise ValueError(f"action type must be one of {pr.ACTION_TYPES}")
            args = a.get("args") or {}
            if t == "switching" and (not args.get("asset_id") or args.get("action") not in ("open", "close")):
                raise ValueError("a switching action needs args.asset_id and args.action (open|close)")
            if t == "publish" and not (args.get("kind") and args.get("title") and args.get("summary")):
                raise ValueError("a publish action needs args.kind, args.title and args.summary")
        return acts


@tool("proposal.create", kind="propose", permission="ai:agents:run", input_model=ProposalIn, timeout_s=30,
      description="Record a recommended action as a PENDING proposal that needs a human decision. Nothing is executed.")
def proposal_create(ctx: ToolCtx, a: ProposalIn) -> ToolOut:
    p = pr.create_proposal(ctx.db, run_id=ctx.run_id, ptype=a.type, title=a.title, summary=a.summary, severity=a.severity, target_asset_id=a.target_asset_id, actions=a.actions,
                           verify=a.verify, expected_impact=a.expected_impact, alternatives=a.alternatives, evidence=a.evidence, confidence=a.confidence,
                           confidence_basis=a.confidence_basis, data_class=a.data_class, created_by=f"agent:{ctx.agent}")
    ctx.db.flush()
    sw = sum(1 for x in a.actions if x.get("type") == "switching")
    return ToolOut({"proposal_id": p.id, "status": p.status, "payload_hash": p.payload_hash, "required_permissions": p.required_permissions, "expires_at": utc_iso(p.expires_at),
                    "actions": len(a.actions), "switching_actions": sw}, f"proposal {p.id} created — awaiting approval by a user with {', '.join(p.required_permissions or [])}",
                   data_class=a.data_class, confidence=a.confidence, confidence_basis=a.confidence_basis, evidence={"proposal_id": p.id})


# ============================================================================================ execute (approval-gated)
class ExecSwitchIn(BaseModel):
    asset_id: str
    action: Literal["open", "close"]
    reason: str = "AI-recommended, human-approved operation"
    requested_by: str
    approval_ref: str


@tool("execute.switching", kind="execute", permission="ops:switch", input_model=ExecSwitchIn, timeout_s=60, agents=["execution"],
      description="Operate one switch/breaker/isolator on the SIMULATOR (dry-run first; the simulator re-validates every safety rule). Requires an approved proposal.")
def execute_switching(ctx: ToolCtx, a: ExecSwitchIn) -> ToolOut:
    sim = ctx.sim or simclient.get_client()
    reason = f"{a.reason} [approval {a.approval_ref}]"
    dry = sim.switching_command(asset_id=a.asset_id, action=a.action, requested_by=a.requested_by, reason=reason, approval_ref=a.approval_ref, dry_run=True)
    if dry.get("status") == "rejected":
        reasons = dry.get("reasons") or [v.get("message") for v in dry.get("validation", []) if not v.get("passed")]
        if any("already" in str(r).lower() for r in reasons):
            return ToolOut({"dry_run": dry, "result": None, "noop": True}, f"{a.asset_id} already {'open' if a.action == 'open' else 'closed'} — no operation needed", data_class="simulator")
        raise ToolError(f"simulator rejected {a.action} {a.asset_id} in dry-run: {'; '.join(map(str, reasons))}")
    res = sim.switching_command(asset_id=a.asset_id, action=a.action, requested_by=a.requested_by, reason=reason, approval_ref=a.approval_ref, dry_run=False)
    if res.get("status") != "executed":
        reasons = res.get("reasons") or [v.get("message") for v in res.get("validation", []) if not v.get("passed")]
        raise ToolError(f"simulator did not execute {a.action} {a.asset_id}: {res.get('status')} — {'; '.join(map(str, reasons))}")
    return ToolOut({"dry_run": dry, "result": res, "new_state": res.get("new_state"), "restored_assets": res.get("restored_assets"),
                    "de_energized_assets": res.get("de_energized_assets"), "command_id": res.get("command_id")},
                   f"simulator executed {a.action} {a.asset_id} → {res.get('new_state')} (command {res.get('command_id')}, approval {a.approval_ref})", data_class="simulator",
                   evidence={"approval_ref": a.approval_ref, "validation": res.get("validation"), "executed_at": res.get("executed_at")})


class ExecPublishIn(BaseModel):
    kind: str
    severity: str = "medium"
    asset_id: Optional[str] = None
    asset_type: Optional[str] = None
    title: str
    summary: str
    recommendation: Optional[dict[str, Any]] = None
    evidence: Optional[dict[str, Any]] = None
    data_class: str = "ai_inferred"
    generated_by: str = "agents"
    approved_by: Optional[str] = None
    approval_ref: str
    correlation_id: Optional[str] = None
    targets: Optional[list[str]] = None


@tool("execute.publish_insight", kind="execute", permission="ai:approve", input_model=ExecPublishIn, timeout_s=120, agents=["execution"],
      description="Publish an approved insight/recommendation to the external IT/OT systems through the Integration Hub (verified acknowledgement + checksum). Requires an approved proposal.")
def execute_publish(ctx: ToolCtx, a: ExecPublishIn) -> ToolOut:
    try:
        from app.modules.integration.publisher import publish_insight
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"integration publisher unavailable: {e}") from e
    res = publish_insight(kind=a.kind, severity=a.severity, asset_id=a.asset_id, asset_type=a.asset_type, title=a.title, summary=a.summary, recommendation=a.recommendation,
                          evidence=a.evidence, data_class=a.data_class, generated_by=a.generated_by, approved_by=a.approved_by, approval_ref=a.approval_ref,
                          correlation_id=a.correlation_id, targets=a.targets, created_by=a.approved_by)
    rows = [r.as_dict() for r in res]
    ok = [r for r in rows if r["status"] == "acked" and r.get("verified")]
    all_ok = bool(rows) and len(ok) == len(rows)
    return ToolOut({"results": rows, "all_acked": all_ok, "receipts": [r.get("receipt_id") for r in ok], "targets": [r["target_system"] for r in rows]},
                   f"published to {', '.join(r['target_system'] for r in rows) or 'no target'}: {len(ok)}/{len(rows)} acknowledged with verified checksum"
                   + (f" (receipts {', '.join(str(r.get('receipt_id')) for r in ok)})" if ok else ""),
                   data_class="simulator", evidence={"approval_ref": a.approval_ref, "message_ids": [r.get("message_id") for r in rows]})


# ============================================================================================ verify
class VerifyIn(BaseModel):
    type: Literal["energised", "loading_below"]
    asset_ids: list[str] = []
    asset_id: Optional[str] = None
    min_v_pu: float = 0.5
    pct: float = 100.0
    timeout_s: Optional[float] = None


@tool("verify.effect", kind="read", permission="telemetry:read", input_model=VerifyIn, timeout_s=700, agents=["execution"],
      description="Poll live telemetry until the intended effect of an executed action is visible (assets energised again / loading below a limit) or the timeout expires.")
def verify_effect(ctx: ToolCtx, a: VerifyIn) -> ToolOut:
    timeout = float(a.timeout_s if a.timeout_s is not None else ss.get_setting("agents.verify_timeout_s", 45))
    t0 = time.monotonic()
    t_start = utcnow()
    checks: list[dict[str, Any]] = []
    ok = False
    while True:
        with session_scope() as db:
            ids = a.asset_ids or ([a.asset_id] if a.asset_id else [])
            rows = {r.asset_id: r for r in db.scalars(select(TelemetryLatest).where(TelemetryLatest.asset_id.in_(ids)))}
            checks = []
            for i in ids:
                r = rows.get(i)
                fresh = bool(r and r.last_seen_at and r.last_seen_at >= t_start)
                if a.type == "energised":
                    good = bool(r and fresh and (r.supply_ok is not False) and (r.v_pu or 0) >= a.min_v_pu)
                    checks.append({"asset_id": i, "v_pu": num(r.v_pu, 4) if r else None, "supply_ok": r.supply_ok if r else None, "fresh": fresh, "ok": good})
                else:
                    good = bool(r and fresh and r.loading_pct is not None and r.loading_pct < a.pct)
                    checks.append({"asset_id": i, "loading_pct": num(r.loading_pct, 1) if r else None, "fresh": fresh, "limit_pct": a.pct, "ok": good})
        ok = bool(checks) and all(c["ok"] for c in checks)
        if ok or time.monotonic() - t0 >= timeout:
            break
        time.sleep(2.0)
    waited = round(time.monotonic() - t0, 1)
    good_n = sum(1 for c in checks if c["ok"])
    return ToolOut({"ok": ok, "waited_s": waited, "checks": checks}, f"{good_n}/{len(checks)} asset(s) confirmed in live telemetry after {waited}s" + ("" if ok else " — NOT fully confirmed"),
                   data_class="measured", confidence=1.0 if ok else 0.3, confidence_basis="fresh telemetry received after the operation", evidence={"source": "telemetry_latest (post-operation samples)"})


# ============================================================================================ fault indication
@tool("outages.fault_indication", kind="read", permission="outages:read", input_model=FeederIn, timeout_s=30,
      description="SCADA fault indication for a feeder from ingested events (faulted-section switch, tripped breaker) and the active feeder_outage alarm.")
def outages_fault_indication(ctx: ToolCtx, a: FeederIn) -> ToolOut:
    from datetime import timedelta

    from app.modules.integration.models import ExternalAlarm, ExternalEvent

    _scoped(ctx, a.feeder_id)
    since = anchor(ctx.db) - timedelta(hours=24)
    ev = ctx.db.scalars(select(ExternalEvent).where(ExternalEvent.asset_id == a.feeder_id, ExternalEvent.type == "equipment_fault", ExternalEvent.ts >= since)
                        .order_by(ExternalEvent.ts.desc()).limit(1)).first()
    alarm = ctx.db.scalars(select(ExternalAlarm).where(ExternalAlarm.asset_id == a.feeder_id, ExternalAlarm.type == "feeder_outage", ExternalAlarm.state == "active")
                           .order_by(ExternalAlarm.raised_at.desc()).limit(1)).first()
    d = (ev.details or {}) if ev else {}
    out = {"feeder_id": a.feeder_id, "fault_switch": d.get("fault_switch"), "breaker": d.get("breaker"), "event_ts": utc_iso(ev.ts) if ev else None,
           "active_alarm": ({"message": alarm.message, "severity": alarm.severity, "raised_at": utc_iso(alarm.raised_at)} if alarm else None)}
    msg = (f"SCADA fault indication on {a.feeder_id}: faulted section behind {d.get('fault_switch')}, breaker {d.get('breaker')} tripped" if ev
           else f"no SCADA fault indication received for {a.feeder_id} in the last 24 h")
    return ToolOut(out, msg, data_class="measured", confidence=0.9 if d.get("fault_switch") else 0.3,
                   confidence_basis="fault indication reported by the SCADA event stream" if d.get("fault_switch") else "no indication: fault location must be assumed",
                   evidence={"source": "external_events (SCADA)"})
