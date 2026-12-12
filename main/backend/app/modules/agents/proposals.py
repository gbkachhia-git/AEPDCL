"""Human-in-the-loop governance: proposals, decisions, approval tokens and the single execution path.

Invariants (each one has an automated test in tests/agents/test_hitl_gate.py):

1. Agents and the orchestrator can only CREATE `ai_proposals` (status `pending`). They hold no approval token.
2. A proposal becomes approvable-for-execution only through `decide(..., "approve")` by a user who holds `ai:approve`
   (+ `ops:switch` when any action is a switching action) — recorded in `ai_approvals` with an `APR-…` reference and the
   payload hash the approver saw.
3. `execute_proposal` is the ONLY code that mints an `ApprovalToken`. It first performs a compare-and-set
   `approved → executing` (so an approval is single-use; replays after executed / rejected / expired / failed conflict),
   re-checks the stored payload hash (tamper detection) and the approval window.
4. Execute-class tools call `verify_token` (database round trip) on EVERY invocation, so even code that fabricates a token
   object is refused unless a persisted approval for exactly that payload exists and the proposal is `executing`.
5. Switching executes against the simulator only (the platform has no other control path); it is dry-run first and the
   simulator re-validates all safety rules.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from typing import Any, Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.db import session_scope
from app.core.deps import scope_unit_ids
from app.core.errors import conflict, forbidden, not_found
from app.core.principal import Principal
from app.models.assets import Asset
from app.models.base import utcnow
from app.modules.agents import events
from app.modules.agents.models import AiApproval, AiProposal
from app.modules.agents.tools import ApprovalRequired, ApprovalToken

log = logging.getLogger("agents.proposals")

PROPOSAL_TYPES = ("switching", "publish", "tap_change", "capacitor", "maintenance", "restoration_plan", "capacity_upgrade")
ACTION_TYPES = ("switching", "publish", "advice")


# ------------------------------------------------------------------------------------------------ hashing
def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def hash_payload(ptype: str, target: Optional[str], payload: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical({"type": ptype, "target": target, "payload": payload}).encode("utf-8")).hexdigest()


def new_id(prefix: str) -> str:
    return f"{prefix}-{utcnow():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"


def required_permissions_for(actions: list[dict[str, Any]]) -> list[str]:
    perms = ["ai:approve"]
    if any(a.get("type") == "switching" for a in actions):
        perms.append("ops:switch")
    return perms


# ------------------------------------------------------------------------------------------------ scope
def asset_in_scope(db: Session, user: Principal, asset_id: Optional[str]) -> bool:
    ids = scope_unit_ids(db, user)
    if ids is None or not asset_id:
        return True
    ou = db.scalar(select(Asset.org_unit_id).where(Asset.asset_id == asset_id))
    return ou is None or ou in ids


# ------------------------------------------------------------------------------------------------ creation
def create_proposal(db: Session, *, run_id: Optional[str], ptype: str, title: str, summary: str, severity: str,
                    target_asset_id: Optional[str], actions: list[dict[str, Any]], verify: Optional[dict[str, Any]] = None,
                    expected_impact: Optional[dict] = None, alternatives: Optional[list] = None, evidence: Optional[dict] = None,
                    confidence: Optional[float] = None, confidence_basis: Optional[str] = None, data_class: str = "ai_inferred",
                    created_by: str = "agent", ttl_min: Optional[float] = None) -> AiProposal:
    """Record a recommendation. Nothing is executed — the row waits for a human decision."""
    if ptype not in PROPOSAL_TYPES:
        raise ValueError(f"unknown proposal type {ptype}")
    for a in actions:
        if a.get("type") not in ACTION_TYPES:
            raise ValueError(f"unknown action type {a.get('type')}")
    payload: dict[str, Any] = {"actions": actions}
    if verify:
        payload["verify"] = verify
    ttl = float(ttl_min if ttl_min is not None else ss.get_setting("agents.proposal_ttl_min", 60))
    asset = db.scalar(select(Asset).where(Asset.asset_id == target_asset_id)) if target_asset_id else None
    p = AiProposal(
        id=new_id("PRP"), run_id=run_id, type=ptype, title=title[:255], summary=summary, severity=severity, target_asset_id=target_asset_id,
        target_asset_type=asset.asset_type if asset else None, org_unit_id=asset.org_unit_id if asset else None, payload=payload,
        payload_hash=hash_payload(ptype, target_asset_id, payload), expected_impact=expected_impact, alternatives=alternatives, evidence=evidence,
        confidence=confidence, confidence_basis=confidence_basis, data_class=data_class, status="pending",
        required_permissions=required_permissions_for(actions), created_by=created_by, expires_at=utcnow() + timedelta(minutes=ttl))
    db.add(p)
    audit.record(db, created_by, "agent.proposal.create", "ai_proposal", p.id, after={"type": ptype, "target": target_asset_id, "hash": p.payload_hash, "status": "pending"},
                 detail={"run_id": run_id})
    db.flush()
    events.emit("approval_required", proposal_id=p.id, run_id=run_id, title=p.title, severity=severity, target_asset_id=target_asset_id, proposal_type=ptype,
                required_permissions=p.required_permissions)
    return p


# ------------------------------------------------------------------------------------------------ views
def approvals_of(db: Session, proposal_id: str) -> list[dict[str, Any]]:
    rows = db.scalars(select(AiApproval).where(AiApproval.proposal_id == proposal_id).order_by(AiApproval.id)).all()
    return [{"id": a.id, "approver": a.approver, "roles": a.approver_roles, "decision": a.decision, "comment": a.comment, "approval_ref": a.approval_ref,
             "payload_hash": a.payload_hash, "ts": a.ts.isoformat() if a.ts else None, "consumed_at": a.consumed_at.isoformat() if a.consumed_at else None}
            for a in rows]


def proposal_out(p: AiProposal, db: Optional[Session] = None, detail: bool = True) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": p.id, "run_id": p.run_id, "type": p.type, "title": p.title, "summary": p.summary, "severity": p.severity,
        "target_asset_id": p.target_asset_id, "target_asset_type": p.target_asset_type, "status": p.status, "data_class": p.data_class,
        "confidence": p.confidence, "confidence_basis": p.confidence_basis, "required_permissions": p.required_permissions,
        "created_by": p.created_by, "created_at": p.created_at.isoformat() if p.created_at else None,
        "expires_at": p.expires_at.isoformat() if p.expires_at else None, "decided_at": p.decided_at.isoformat() if p.decided_at else None,
        "decided_by": p.decided_by, "decision_comment": p.decision_comment, "approval_ref": p.approval_ref,
        "executed_at": p.executed_at.isoformat() if p.executed_at else None,
        "has_switching": any(a.get("type") == "switching" for a in (p.payload or {}).get("actions", [])),
        "action_count": len((p.payload or {}).get("actions", [])),
    }
    if detail:
        d.update(payload=p.payload, payload_hash=p.payload_hash, expected_impact=p.expected_impact, alternatives=p.alternatives,
                 evidence=p.evidence, execution=p.execution)
        if db is not None:
            d["approvals"] = approvals_of(db, p.id)
    return d


def get_proposal(db: Session, user: Optional[Principal], proposal_id: str, lock: bool = False) -> AiProposal:
    q = select(AiProposal).where(AiProposal.id == proposal_id)
    if lock:
        q = q.with_for_update()
    p = db.scalar(q)
    if p is None or (user is not None and not asset_in_scope(db, user, p.target_asset_id)):
        raise not_found("proposal not found")
    return p


def list_proposals(db: Session, user: Principal, *, status: Optional[str] = None, run_id: Optional[str] = None, asset_id: Optional[str] = None,
                   offset: int = 0, limit: int = 50) -> tuple[list[dict[str, Any]], int]:
    expire_stale(db)
    conds = []
    if status:
        conds.append(AiProposal.status.in_([s for s in status.split(",") if s]))
    if run_id:
        conds.append(AiProposal.run_id == run_id)
    if asset_id:
        conds.append(AiProposal.target_asset_id == asset_id)
    ids = scope_unit_ids(db, user)
    if ids is not None:
        conds.append((AiProposal.org_unit_id.is_(None)) | (AiProposal.org_unit_id.in_(ids)))
    total = db.scalar(select(func.count()).select_from(AiProposal).where(*conds)) or 0
    rows = db.scalars(select(AiProposal).where(*conds).order_by(AiProposal.created_at.desc()).offset(offset).limit(limit)).all()
    return [proposal_out(p, db, detail=False) for p in rows], total


def expire_stale(db: Session) -> int:
    """pending proposals past their deadline become `expired` (and can never be approved/executed)."""
    now = utcnow()
    rows = db.scalars(select(AiProposal).where(AiProposal.status == "pending", AiProposal.expires_at.is_not(None), AiProposal.expires_at < now)).all()
    for p in rows:
        p.status = "expired"
        audit.record(db, "system:agents", "agent.proposal.expire", "ai_proposal", p.id, before={"status": "pending"}, after={"status": "expired"})
    if rows:
        db.flush()
        for p in rows:
            events.emit("proposal_updated", proposal_id=p.id, run_id=p.run_id, status="expired")
    return len(rows)


# ------------------------------------------------------------------------------------------------ decision
def decide(db: Session, user: Principal, proposal_id: str, decision: str, comment: Optional[str] = None) -> AiProposal:
    """Persist a human decision. Approving does NOT execute by itself — call :func:`execute_proposal` (the API does so)."""
    if decision not in ("approve", "reject"):
        raise ValueError("decision must be approve or reject")
    p = get_proposal(db, user, proposal_id, lock=True)
    need = list(p.required_permissions or ["ai:approve"])
    if decision == "reject":
        need = ["ai:approve"]
    missing = [x for x in need if not user.has(x)]
    if missing:
        audit.record(db, user, f"agent.proposal.{decision}", "ai_proposal", p.id, outcome="denied", detail={"missing_permissions": missing})
        db.commit()
        raise forbidden(f"missing permission(s): {', '.join(missing)}", code="approval_forbidden")
    if p.status == "pending" and p.expires_at and p.expires_at < utcnow():
        p.status = "expired"
        db.commit()
    if p.status != "pending":
        raise conflict(f"proposal is {p.status}; only pending proposals can be {decision}d", code=f"proposal_{p.status}")
    if hash_payload(p.type, p.target_asset_id, p.payload) != p.payload_hash:
        p.status = "failed"
        audit.record(db, user, f"agent.proposal.{decision}", "ai_proposal", p.id, outcome="failure", detail={"reason": "payload modified after creation"})
        db.commit()
        raise conflict("proposal payload no longer matches its recorded hash (modified) — refusing", code="payload_modified")
    now = utcnow()
    ref = new_id("APR") if decision == "approve" else None
    db.add(AiApproval(proposal_id=p.id, approver=user.username, approver_id=user.id, approver_roles=list(user.roles), decision=decision,
                      comment=comment, approval_ref=ref, payload_hash=p.payload_hash, ts=now))
    before = {"status": p.status}
    p.status = "approved" if decision == "approve" else "rejected"
    p.decided_at, p.decided_by, p.decision_comment, p.approval_ref = now, user.username, comment, ref
    audit.record(db, user, f"agent.proposal.{decision}", "ai_proposal", p.id, before=before, after={"status": p.status, "approval_ref": ref},
                 detail={"comment": comment, "hash": p.payload_hash, "run_id": p.run_id})
    db.flush()
    events.emit("proposal_updated", proposal_id=p.id, run_id=p.run_id, status=p.status, decided_by=user.username, approval_ref=ref)
    if decision == "approve":
        events.bus_publish("ai.approved", {"proposal_id": p.id, "approval_ref": ref, "approver": user.username, "type": p.type, "target_asset_id": p.target_asset_id})
    else:
        from app.modules.agents import runner

        runner.refresh_run_after_decision(db, p.run_id)
    return p


# ------------------------------------------------------------------------------------------------ token verification
def verify_token(db: Session, token: ApprovalToken) -> None:
    """Raise unless a persisted approval for exactly this payload exists and the proposal is currently executing."""
    p = db.scalar(select(AiProposal).where(AiProposal.id == token.proposal_id))
    if p is None:
        raise ApprovalRequired("approval token refers to an unknown proposal")
    if p.status != "executing":
        raise ApprovalRequired(f"proposal {p.id} is '{p.status}', not executing — approval cannot be used")
    ap = db.scalar(select(AiApproval).where(AiApproval.proposal_id == p.id, AiApproval.approval_ref == token.approval_ref, AiApproval.decision == "approve"))
    if ap is None:
        raise ApprovalRequired("no persisted approval matches the token")
    if not (ap.payload_hash == token.payload_hash == p.payload_hash == hash_payload(p.type, p.target_asset_id, p.payload)):
        raise ApprovalRequired("approved payload differs from the payload being executed")
    if p.approval_ref != token.approval_ref or ap.consumed_at is None:
        raise ApprovalRequired("approval was not consumed by an execution start")


# ------------------------------------------------------------------------------------------------ execution
def _approver_principal(db: Session, approver_id: Optional[int], fallback: Principal) -> Principal:
    """Execution runs with the permissions of the human who APPROVED (re-loaded, so a revoked role takes effect)."""
    if approver_id is None:
        return fallback
    try:
        from app.core.deps import load_principal

        pr = load_principal(db, approver_id)
        return pr or fallback
    except Exception:  # noqa: BLE001
        return fallback


def begin_execution(db: Session, proposal_id: str) -> ApprovalToken:
    """Compare-and-set approved → executing and consume the approval. Raises `conflict` on replay."""
    got = db.execute(update(AiProposal).where(AiProposal.id == proposal_id, AiProposal.status == "approved").values(status="executing")
                     .returning(AiProposal.id)).first()
    if got is None:
        cur = db.scalar(select(AiProposal.status).where(AiProposal.id == proposal_id))
        if cur is None:
            raise not_found("proposal not found")
        audit.record(db, "system:agents", "agent.proposal.execute", "ai_proposal", proposal_id, outcome="denied", detail={"reason": f"status is {cur}"})
        db.commit()
        raise conflict(f"proposal is {cur}; only an approved, not-yet-executed proposal can be executed", code=f"proposal_{cur}")
    p = db.scalar(select(AiProposal).where(AiProposal.id == proposal_id))
    ap = db.scalar(select(AiApproval).where(AiApproval.proposal_id == proposal_id, AiApproval.decision == "approve", AiApproval.consumed_at.is_(None))
                   .order_by(AiApproval.id.desc()).with_for_update())
    reason = None
    if ap is None:
        reason = "no unconsumed approval on record"
    elif not (ap.payload_hash == p.payload_hash == hash_payload(p.type, p.target_asset_id, p.payload)):
        reason = "payload modified after approval"
    elif ap.ts + timedelta(minutes=float(ss.get_setting("agents.proposal_ttl_min", 60))) < utcnow():
        reason = "approval expired before execution started"
    if reason:
        p.status = "expired" if "expired" in reason else "failed"
        p.execution = {"status": "refused", "reason": reason}
        audit.record(db, "system:agents", "agent.proposal.execute", "ai_proposal", proposal_id, outcome="denied", detail={"reason": reason})
        db.commit()
        raise conflict(f"execution refused: {reason}", code="execution_refused")
    ap.consumed_at = utcnow()
    p.approval_ref = ap.approval_ref
    audit.record(db, ap.approver, "agent.proposal.execute_start", "ai_proposal", proposal_id, after={"status": "executing", "approval_ref": ap.approval_ref},
                 detail={"hash": p.payload_hash})
    db.commit()
    return ApprovalToken(proposal_id=p.id, approval_ref=ap.approval_ref, payload_hash=ap.payload_hash, approver=ap.approver)


def execute_proposal(proposal_id: str, executor: Principal, *, sim: Any = None) -> dict[str, Any]:
    """Execute an APPROVED proposal (blocking). Use `start_execution_async` from request handlers."""
    from app.modules.agents import runner

    with session_scope() as db:
        token = begin_execution(db, proposal_id)
    return runner.run_execution(proposal_id, token, executor, sim=sim)


def reopen(db: Session, user: Principal, proposal_id: str, note: Optional[str] = None) -> AiProposal:
    """A failed/expired/rejected proposal can be re-proposed as a NEW pending proposal (a new human decision is required)."""
    p = get_proposal(db, user, proposal_id)
    if p.status not in ("failed", "expired", "rejected"):
        raise conflict(f"proposal is {p.status}; only failed, expired or rejected proposals can be re-opened")
    payload = dict(p.payload or {})
    actions = list(payload.get("actions", []))
    verify = payload.get("verify")
    n = create_proposal(db, run_id=p.run_id, ptype=p.type, title=p.title, summary=(p.summary or "") + (f"\n\nRe-opened by {user.username}: {note}" if note else ""),
                        severity=p.severity, target_asset_id=p.target_asset_id, actions=actions, verify=verify, expected_impact=p.expected_impact,
                        alternatives=p.alternatives, evidence=p.evidence, confidence=p.confidence, confidence_basis=p.confidence_basis,
                        data_class=p.data_class, created_by=user.username)
    audit.record(db, user, "agent.proposal.reopen", "ai_proposal", n.id, after={"from": p.id})
    return n
