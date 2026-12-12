"""SLD business logic. Commit boundaries are explicit: every public mutating function commits exactly once (or raises)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.bus import bus
from app.core.deps import scope_unit_ids
from app.core.errors import ApiError, conflict, not_found, unprocessable
from app.core.principal import Principal
from app.core.ws_hub import hub
from app.engines.sld import LayoutOptions, SldDiagram, autolayout, diff_versions, topology_changes, validate
from app.modules.sld import apply as applier
from app.modules.sld import patch as P
from app.modules.sld import topology as topo
from app.modules.sld.models import SldApprovalRow, SldDiagramRow, SldDraftRow, SldOpRow, SldVersionRow

log = logging.getLogger("app.sld")
MAX_NODES = 6000
MAX_OPS = 500


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------------------------- serialisation
def diagram_out(d: SldDiagramRow) -> dict[str, Any]:
    return {"id": d.id, "name": d.name, "description": d.description, "scope": d.scope, "scope_type": d.scope_type, "scope_id": d.scope_id, "status": d.status,
            "current_version": d.current_version, "published_version": d.published_version, "created_by": d.created_by, "created_at": d.created_at,
            "updated_at": d.updated_at}


def version_out(v: SldVersionRow, with_doc: bool = False) -> dict[str, Any]:
    out = {"version": v.version, "status": v.status, "source": v.source, "comment": v.comment, "author": v.author, "parent_version": v.parent_version,
           "node_count": v.node_count, "edge_count": v.edge_count, "validation": v.validation, "created_at": v.created_at, "submitted_at": v.submitted_at,
           "submitted_by": v.submitted_by}
    if with_doc:
        out["doc"] = v.doc
    return out


def approval_out(a: SldApprovalRow) -> dict[str, Any]:
    return {"id": a.id, "diagram_id": a.diagram_id, "version": a.version, "baseline_version": a.baseline_version, "requested_by": a.requested_by,
            "requested_at": a.requested_at, "decision": a.decision, "reviewer": a.reviewer, "decided_at": a.decided_at, "comment": a.comment,
            "change_count": len(a.changes or []), "applied": a.applied_changes}


# ---------------------------------------------------------------------------------------------- lookups
def get_diagram(db: Session, user: Principal, diagram_id: int, *, lock: bool = False) -> SldDiagramRow:
    q = select(SldDiagramRow).where(SldDiagramRow.id == diagram_id, SldDiagramRow.deleted_at.is_(None))
    if lock:
        q = q.with_for_update()
    d = db.scalar(q)
    if d is None:
        raise not_found(f"SLD {diagram_id} not found", "sld_not_found")
    scope = scope_unit_ids(db, user)
    if scope is not None and d.org_unit_id not in scope:
        raise not_found(f"SLD {diagram_id} not found", "sld_not_found")
    return d


def get_version(db: Session, d: SldDiagramRow, n: int | None) -> SldVersionRow:
    n = n if n is not None else d.current_version
    v = db.scalar(select(SldVersionRow).where(SldVersionRow.diagram_id == d.id, SldVersionRow.version == n))
    if v is None:
        raise not_found(f"SLD {d.id} has no version {n}", "version_not_found")
    return v


def list_diagrams(db: Session, user: Principal, offset: int, limit: int, q: str | None, scope_type: str | None, status: str | None) -> tuple[list[dict], int]:
    stmt = select(SldDiagramRow).where(SldDiagramRow.deleted_at.is_(None))
    scope = scope_unit_ids(db, user)
    if scope is not None:
        stmt = stmt.where(SldDiagramRow.org_unit_id.in_(scope))
    if q:
        stmt = stmt.where(SldDiagramRow.name.ilike(f"%{q}%") | SldDiagramRow.scope_id.ilike(f"%{q}%"))
    if scope_type:
        stmt = stmt.where(SldDiagramRow.scope_type == scope_type)
    if status:
        stmt = stmt.where(SldDiagramRow.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(SldDiagramRow.updated_at.desc()).offset(offset).limit(limit)).all()
    return [diagram_out(r) for r in rows], total


# ---------------------------------------------------------------------------------------------- validation helpers
def parse_doc(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate the document SHAPE (not the grid rules) and return the normalised JSON."""
    try:
        d = SldDiagram.model_validate(doc)
    except ValidationError as ex:
        raise unprocessable("Invalid diagram document", "invalid_diagram", {"errors": [{"loc": list(e["loc"]), "message": e["msg"]} for e in ex.errors()[:30]]})
    if len(d.nodes) > MAX_NODES:
        raise unprocessable(f"Diagram too large ({len(d.nodes)} nodes, max {MAX_NODES})", "diagram_too_large")
    return d.to_json()


def validation_summary(doc: dict[str, Any]) -> dict[str, Any]:
    rep = validate(doc).to_dict()
    s = rep["stats"]
    return {"valid": rep["valid"], "errors": s.get("errors", 0), "warnings": s.get("warnings", 0), "infos": s.get("infos", 0)}


def _node_data(doc: dict[str, Any]) -> dict[str, dict]:
    return {n["id"]: n.get("data") or {} for n in doc.get("nodes", [])}


def _helpers(*docs: dict[str, Any]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for doc in docs:
        for n in doc.get("nodes", []):
            d = n.get("data") or {}
            if d.get("junction") or d.get("virtual"):
                out[d.get("asset_id") or n["id"]] = {"junction": bool(d.get("junction")), "virtual": bool(d.get("virtual"))}
    return out


# ---------------------------------------------------------------------------------------------- generation / creation
def _new_version(db: Session, d: SldDiagramRow, user: Principal, doc: dict[str, Any], *, source: str, comment: str | None, status: str, parent: int | None) -> SldVersionRow:
    d.current_version = (d.current_version or 0) + 1
    doc = {**doc, "id": f"sld-{d.id}", "name": d.name}
    v = SldVersionRow(diagram_id=d.id, version=d.current_version, doc=doc, status=status, source=source, comment=comment, author=user.username, author_id=user.id,
                      parent_version=parent, node_count=len(doc.get("nodes", [])), edge_count=len(doc.get("edges", [])), validation=validation_summary(doc))
    db.add(v)
    db.flush()
    return v


def _publish(db: Session, d: SldDiagramRow, v: SldVersionRow) -> None:
    for old in db.scalars(select(SldVersionRow).where(SldVersionRow.diagram_id == d.id, SldVersionRow.status == "approved", SldVersionRow.version != v.version)):
        old.status = "superseded"
    v.status = "approved"
    d.published_version = v.version
    d.status = "approved"


def _finalise_taps(doc: dict[str, Any]) -> dict[str, Any]:
    """Tap buses `TAP:<dt>` are diagram helpers (the trunk position of a DT), not assets: flag them like junction busbars."""
    for n in doc.get("nodes", []):
        if n["id"].startswith("TAP:"):
            n["data"].update(junction=True, asset_id=None, label=f"Tap {n['id'][4:]}")
    rep = validate(doc).to_dict()
    doc.setdefault("meta", {})["validation"] = {"valid": rep["valid"], **rep["stats"]}
    return doc


def generate(db: Session, user: Principal, body: dict[str, Any]) -> dict[str, Any]:
    """Auto-generate an SLD from the registry topology (ENGINES-B autolayout). `save=False` returns a preview only."""
    scope = topo.resolve_scope(db, user, body["scope"])
    nodes, edges, notes = topo.load_topology(db, user, scope, include_meters=body.get("include_meters", False), include_loads=body.get("include_loads", True))
    if not [n for n in nodes if n["asset_type"] not in ("consumer",)]:
        raise unprocessable("No assets found for that scope - has the network been synchronised?", "empty_topology")
    name = body.get("name") or {"network": "Network SLD", "substation": f"SLD {scope['name']}", "feeder": f"SLD {scope['name']}"}[scope["type"]]
    opts = LayoutOptions(include_dts=body.get("include_dts", True), include_loads=body.get("include_loads", True), include_meters=body.get("include_meters", False),
                         include_der=body.get("include_der", True), max_dts_per_feeder=body.get("max_dts_per_feeder"), name=name)
    t0 = _now()
    diag = autolayout(nodes, edges, {"type": scope["type"], **({"id": scope["id"]} if scope.get("id") else {})}, opts)
    doc = _finalise_taps(diag.to_json())
    doc.setdefault("meta", {})["generated"] = {"scope": scope["type"], "scope_id": scope.get("id"), "at": t0.isoformat(), "assets": len(nodes), "connections": len(edges),
                                                "generated_by": user.username, "data_class": "calculated", "notes": notes}
    if not body.get("save", True):
        return {"preview": True, "doc": doc, "validation": validate(doc).to_dict(), "scope": scope}
    d = SldDiagramRow(name=name, description=body.get("description"), scope={"type": scope["type"], "id": scope.get("id")}, scope_type=scope["type"],
                      scope_id=scope.get("id"), org_unit_id=scope.get("org_unit_id"), status="approved", created_by=user.username)
    db.add(d)
    db.flush()
    v = _new_version(db, d, user, doc, source="generated", comment="Generated from network topology", status="approved", parent=None)
    d.published_version = v.version
    audit.record(db, user, "sld.generate", "sld", d.id, after={"name": name, "scope": d.scope, "nodes": v.node_count, "edges": v.edge_count, "valid": v.validation["valid"]})
    db.commit()
    return {"diagram": diagram_out(d), "version": version_out(v), "validation": v.validation}


def regenerate(db: Session, user: Principal, diagram_id: int) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id, lock=True)
    if d.scope_type == "custom":
        raise conflict("A custom (hand-drawn) diagram has no topology scope to regenerate from", "not_regenerable")
    if db.scalar(select(SldVersionRow.id).where(SldVersionRow.diagram_id == d.id, SldVersionRow.status == "pending_approval")):
        raise conflict("A version is waiting for approval - decide on it before regenerating", "approval_pending")
    scope = topo.resolve_scope(db, user, {"type": d.scope_type, "id": d.scope_id})
    nodes, edges, notes = topo.load_topology(db, user, scope)
    doc = _finalise_taps(autolayout(nodes, edges, {"type": scope["type"], **({"id": scope["id"]} if scope.get("id") else {})}, LayoutOptions(name=d.name)).to_json())
    doc.setdefault("meta", {})["generated"] = {"scope": scope["type"], "scope_id": scope.get("id"), "at": _now().isoformat(), "assets": len(nodes), "connections": len(edges),
                                                "generated_by": user.username, "data_class": "calculated", "notes": notes}
    v = _new_version(db, d, user, doc, source="regenerated", comment="Regenerated from current network topology", status="approved", parent=d.published_version)
    _publish(db, d, v)
    audit.record(db, user, "sld.regenerate", "sld", d.id, after={"version": v.version})
    db.commit()
    return {"diagram": diagram_out(d), "version": version_out(v), "validation": v.validation}


def create_blank(db: Session, user: Principal, name: str, description: str | None, doc: dict[str, Any] | None) -> dict[str, Any]:
    d = SldDiagramRow(name=name, description=description, scope={"type": "custom"}, scope_type="custom", status="draft", created_by=user.username)
    db.add(d)
    db.flush()
    body = parse_doc(doc) if doc else P.blank_doc(name)
    v = _new_version(db, d, user, body, source="manual", comment="Created", status="draft", parent=None)
    audit.record(db, user, "sld.create", "sld", d.id, after={"name": name})
    db.commit()
    return {"diagram": diagram_out(d), "version": version_out(v)}


def update_meta(db: Session, user: Principal, diagram_id: int, name: str | None, description: str | None) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id, lock=True)
    before = {"name": d.name, "description": d.description}
    if name:
        d.name = name
    if description is not None:
        d.description = description
    audit.record(db, user, "sld.update", "sld", d.id, before=before, after={"name": d.name, "description": d.description})
    db.commit()
    return diagram_out(d)


def delete_diagram(db: Session, user: Principal, diagram_id: int) -> None:
    d = get_diagram(db, user, diagram_id, lock=True)
    if d.status == "pending_approval":
        raise conflict("Cannot delete a diagram with a version waiting for approval", "approval_pending")
    d.deleted_at = _now()
    audit.record(db, user, "sld.delete", "sld", d.id, before=diagram_out(d))
    db.commit()


# ---------------------------------------------------------------------------------------------- versions
def save_version(db: Session, user: Principal, diagram_id: int, comment: str | None, doc: dict[str, Any] | None) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id, lock=True)
    draft = _get_draft(db, d.id, user.id)
    if doc is None:
        if draft is None:
            raise unprocessable("No draft to save: edit the diagram first or send the document", "nothing_to_save")
        doc = draft.doc
    doc = parse_doc(doc)
    parent = draft.base_version if draft else d.current_version
    v = _new_version(db, d, user, doc, source="edited", comment=comment, status="draft", parent=parent)
    if draft is not None:
        draft.base_version = v.version
        draft.doc = v.doc
    if d.status == "approved" and d.published_version is None:
        d.status = "draft"
    audit.record(db, user, "sld.version.save", "sld", d.id, after={"version": v.version, "comment": comment, "nodes": v.node_count, "valid": v.validation["valid"]})
    db.commit()
    return {"diagram": diagram_out(d), "version": version_out(v), "validation": v.validation}


def restore_version(db: Session, user: Principal, diagram_id: int, n: int) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id, lock=True)
    src = get_version(db, d, n)
    v = _new_version(db, d, user, src.doc, source="restored", comment=f"Restored from v{n}", status="draft", parent=n)
    draft = _get_draft(db, d.id, user.id)
    if draft is not None:  # the working copy follows the restore (history kept: it's an undoable action)
        before = draft.doc
        draft.doc, draft.base_version = v.doc, v.version
        _append_op(db, draft, f"Restore v{n}", P.make_patch(before, v.doc), P.make_patch(v.doc, before), apply=False)
    audit.record(db, user, "sld.version.restore", "sld", d.id, after={"from": n, "version": v.version})
    db.commit()
    return {"diagram": diagram_out(d), "version": version_out(v), "validation": v.validation}


def compare(db: Session, user: Principal, diagram_id: int, a: int, b: int) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id)
    va, vb = get_version(db, d, a), get_version(db, d, b)
    changes = topology_changes(vb.doc, va.doc)
    return {"from": version_out(va), "to": version_out(vb), "diff": diff_versions(va.doc, vb.doc), "topology_changes": changes,
            "summary": {**diff_versions(va.doc, vb.doc)["summary"], "topology_changes": len(changes)}}


# ---------------------------------------------------------------------------------------------- approval workflow
def _baseline(db: Session, d: SldDiagramRow) -> tuple[dict[str, Any], int | None]:
    if d.published_version is None:
        return P.blank_doc(d.name), None
    return get_version(db, d, d.published_version).doc, d.published_version


def _dry_run(db: Session, user: Principal, d: SldDiagramRow, v: SldVersionRow, changes: list[dict], baseline: dict[str, Any]) -> dict[str, Any]:
    sp = db.begin_nested()
    try:
        res = applier.apply_changes(db, user, changes, diagram_id=d.id, version=v.version, scope_substation=d.scope_id if d.scope_type == "substation" else None,
                                    helpers=_helpers(v.doc, baseline), node_data=_node_data(v.doc))
        return {"ok": True, "conflicts": [], "applied": res["applied"], "deferred": res["deferred"], "skipped": res["skipped"]}
    except ApiError as e:
        if e.code != "topology_conflict":
            raise
        return {"ok": False, "conflicts": (e.details or {}).get("conflicts", []), "applied": [], "deferred": [], "skipped": []}
    finally:
        sp.rollback()


def review(db: Session, user: Principal, diagram_id: int, n: int) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id)
    v = get_version(db, d, n)
    base, base_v = _baseline(db, d)
    changes = topology_changes(v.doc, base)
    out = {"diagram": diagram_out(d), "version": version_out(v), "baseline_version": base_v, "diff": diff_versions(base, v.doc), "topology_changes": changes,
           "validation": validate(v.doc).to_dict(), "applicability": _dry_run(db, user, d, v, changes, base) if changes else {"ok": True, "conflicts": [], "applied": [], "deferred": [], "skipped": []}}
    pend = db.scalar(select(SldApprovalRow).where(SldApprovalRow.diagram_id == d.id, SldApprovalRow.version == n).order_by(SldApprovalRow.id.desc()))
    out["approval"] = approval_out(pend) if pend else None
    return out


def submit(db: Session, user: Principal, diagram_id: int, n: int) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id, lock=True)
    v = get_version(db, d, n)
    if v.status not in ("draft", "rejected"):
        raise conflict(f"Version {n} is '{v.status}' and cannot be submitted", "invalid_state")
    if db.scalar(select(SldVersionRow.id).where(SldVersionRow.diagram_id == d.id, SldVersionRow.status == "pending_approval")):
        raise conflict("Another version of this diagram is already waiting for approval", "approval_pending")
    rep = validate(v.doc).to_dict()
    if not rep["valid"]:
        raise unprocessable(f"Version {n} has {rep['stats'].get('errors', 0)} validation error(s) - fix them before submitting", "validation_failed", {"validation": rep})
    base, base_v = _baseline(db, d)
    changes = topology_changes(v.doc, base)
    now = _now()
    v.submitted_at, v.submitted_by = now, user.username
    if not changes:  # layout-only: nothing electrical to approve -> publish directly
        db.add(SldApprovalRow(diagram_id=d.id, version=n, baseline_version=base_v, requested_by=user.username, decision="auto", reviewer=user.username, decided_at=now,
                              comment="No topology change (layout/labels only) - published without approval", changes=[], applied_changes={}))
        _publish(db, d, v)
        audit.record(db, user, "sld.publish", "sld", d.id, after={"version": n, "auto": True})
        db.commit()
        return {"diagram": diagram_out(d), "version": version_out(v), "decision": "auto", "changes": 0}
    v.status, d.status = "pending_approval", "pending_approval"
    ap = SldApprovalRow(diagram_id=d.id, version=n, baseline_version=base_v, requested_by=user.username, decision="pending", changes=changes)
    db.add(ap)
    audit.record(db, user, "sld.submit", "sld", d.id, after={"version": n, "changes": len(changes), "ops": sorted({c["op"] for c in changes})})
    db.commit()
    hub.publish("alerts", {"type": "sld_approval_requested", "diagram_id": d.id, "version": n, "by": user.username, "changes": len(changes)})
    return {"diagram": diagram_out(d), "version": version_out(v), "decision": "pending", "changes": len(changes), "approval": approval_out(ap)}


def _pending(db: Session, d: SldDiagramRow, n: int) -> tuple[SldVersionRow, SldApprovalRow]:
    v = get_version(db, d, n)
    ap = db.scalar(select(SldApprovalRow).where(SldApprovalRow.diagram_id == d.id, SldApprovalRow.version == n, SldApprovalRow.decision == "pending"))
    if v.status != "pending_approval" or ap is None:
        raise conflict(f"Version {n} is not waiting for approval", "not_pending")
    return v, ap


def approve(db: Session, user: Principal, diagram_id: int, n: int, comment: str | None) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id, lock=True)
    v, ap = _pending(db, d, n)
    if ap.requested_by == user.username and "system_admin" not in user.roles:
        raise ApiError(403, "self_approval", "Maker-checker: the person who submitted a change cannot approve it", {"submitted_by": ap.requested_by})
    if ap.baseline_version != d.published_version:
        raise conflict("The published baseline changed since this version was submitted - withdraw and re-submit it", "stale_baseline",
                       {"submitted_against": ap.baseline_version, "published": d.published_version})
    base, _ = _baseline(db, d)
    changes = topology_changes(v.doc, base)  # recomputed: the stored list is what the requester saw, this is what is applied
    try:
        res = applier.apply_changes(db, user, changes, diagram_id=d.id, version=n, scope_substation=d.scope_id if d.scope_type == "substation" else None,
                                    helpers=_helpers(v.doc, base), node_data=_node_data(v.doc))
    except ApiError as e:
        db.rollback()
        audit.record_standalone(user, "sld.approve", "sld", diagram_id, outcome="failure", detail={"version": n, "code": e.code, "details": e.details})
        raise
    now = _now()
    ap.decision, ap.reviewer, ap.decided_at, ap.comment, ap.applied_changes = "approved", user.username, now, comment, res
    _publish(db, d, v)
    audit.record(db, user, "sld.approve", "sld", d.id, after={"version": n, "applied": len(res["applied"]), "deferred": len(res["deferred"]), "assets": res["touched_assets"]},
                 detail={"comment": comment})
    db.commit()
    payload = {"reason": "sld_approval", "diagram_id": d.id, "version": n, "asset_ids": res["touched_assets"], "approved_by": user.username}
    bus.publish("topology.changed", payload)
    hub.publish("topology", {"type": "asset_changed", "asset_ids": res["touched_assets"], "change": "sld_approved", "diagram_id": d.id, "version": n})
    return {"diagram": diagram_out(d), "version": version_out(v), "applied": res}


def reject(db: Session, user: Principal, diagram_id: int, n: int, comment: str | None) -> dict[str, Any]:
    if not comment or len(comment.strip()) < 3:
        raise unprocessable("A reason is required when rejecting a change", "comment_required")
    d = get_diagram(db, user, diagram_id, lock=True)
    v, ap = _pending(db, d, n)
    v.status = "rejected"
    ap.decision, ap.reviewer, ap.decided_at, ap.comment = "rejected", user.username, _now(), comment
    d.status = "approved" if d.published_version is not None else "draft"
    audit.record(db, user, "sld.reject", "sld", d.id, after={"version": n}, detail={"comment": comment})
    db.commit()
    return {"diagram": diagram_out(d), "version": version_out(v)}


def withdraw(db: Session, user: Principal, diagram_id: int, n: int) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id, lock=True)
    v, ap = _pending(db, d, n)
    if ap.requested_by != user.username and "system_admin" not in user.roles and not user.has("sld:approve"):
        raise ApiError(403, "forbidden", "Only the requester or an approver may withdraw a submission")
    v.status = "draft"
    ap.decision, ap.reviewer, ap.decided_at, ap.comment = "rejected", user.username, _now(), "Withdrawn by requester"
    d.status = "approved" if d.published_version is not None else "draft"
    audit.record(db, user, "sld.withdraw", "sld", d.id, after={"version": n})
    db.commit()
    return {"diagram": diagram_out(d), "version": version_out(v)}


def approvals_queue(db: Session, user: Principal, decision: str | None, offset: int, limit: int) -> tuple[list[dict], int]:
    stmt = select(SldApprovalRow, SldDiagramRow).join(SldDiagramRow, SldDiagramRow.id == SldApprovalRow.diagram_id).where(SldDiagramRow.deleted_at.is_(None))
    scope = scope_unit_ids(db, user)
    if scope is not None:
        stmt = stmt.where(SldDiagramRow.org_unit_id.in_(scope))
    if decision:
        stmt = stmt.where(SldApprovalRow.decision == decision)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(SldApprovalRow.requested_at.desc()).offset(offset).limit(limit)).all()
    return [{**approval_out(a), "diagram_name": d.name, "scope_type": d.scope_type, "scope_id": d.scope_id} for a, d in rows], total


# ---------------------------------------------------------------------------------------------- drafts (persistent undo/redo)
def _get_draft(db: Session, diagram_id: int, user_id: int, *, lock: bool = False) -> SldDraftRow | None:
    q = select(SldDraftRow).where(SldDraftRow.diagram_id == diagram_id, SldDraftRow.user_id == user_id)
    return db.scalar(q.with_for_update() if lock else q)


def _ensure_draft(db: Session, user: Principal, d: SldDiagramRow) -> SldDraftRow:
    dr = _get_draft(db, d.id, user.id, lock=True)
    if dr is None:
        v = get_version(db, d, d.current_version)
        dr = SldDraftRow(diagram_id=d.id, user_id=user.id, username=user.username, base_version=v.version, doc=v.doc, cursor=0)
        db.add(dr)
        db.flush()
    return dr


def draft_out(db: Session, dr: SldDraftRow | None, *, with_doc: bool = True, history: int = 100) -> dict[str, Any]:
    if dr is None:
        return {"exists": False}
    ops = db.scalars(select(SldOpRow).where(SldOpRow.draft_id == dr.id).order_by(SldOpRow.seq.desc()).limit(history)).all()
    cur = db.scalar(select(SldOpRow.id).where(SldOpRow.draft_id == dr.id, SldOpRow.seq == dr.cursor)) if dr.cursor > 0 else None
    nxt = db.scalar(select(SldOpRow.id).where(SldOpRow.draft_id == dr.id, SldOpRow.seq == dr.cursor + 1))
    out = {"exists": True, "base_version": dr.base_version, "cursor": dr.cursor, "can_undo": cur is not None,
           "can_redo": nxt is not None, "updated_at": dr.updated_at,
           "history": [{"seq": o.seq, "label": o.label, "ts": o.ts, "applied": o.seq <= dr.cursor} for o in reversed(ops)]}
    if with_doc:
        out["doc"] = dr.doc
    return out


def get_draft(db: Session, user: Principal, diagram_id: int) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id)
    return draft_out(db, _get_draft(db, d.id, user.id))


def put_draft(db: Session, user: Principal, diagram_id: int, doc: dict[str, Any], base_version: int | None, reset_history: bool) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id)
    doc = parse_doc(doc)
    dr = _ensure_draft(db, user, d)
    before = dr.doc
    dr.doc = doc
    if base_version is not None:
        dr.base_version = base_version
    if reset_history:
        db.execute(delete(SldOpRow).where(SldOpRow.draft_id == dr.id))
        dr.cursor = 0
    else:  # whole-document replace is itself an undoable step
        _append_op(db, dr, "Replace document", P.make_patch(before, doc), P.make_patch(doc, before), apply=False)
    db.commit()
    return draft_out(db, dr, with_doc=False)


def _append_op(db: Session, dr: SldDraftRow, label: str | None, do: dict, undo: dict, *, apply: bool) -> None:
    db.execute(delete(SldOpRow).where(SldOpRow.draft_id == dr.id, SldOpRow.seq > dr.cursor))  # new action drops the redo tail
    seq = dr.cursor + 1
    db.add(SldOpRow(draft_id=dr.id, seq=seq, label=(label or "Edit")[:120], do_patch=P.normalise_patch(do), undo_patch=P.normalise_patch(undo)))
    dr.cursor = seq
    if apply:
        dr.doc = P.apply_patch(dr.doc, do)
    db.execute(delete(SldOpRow).where(SldOpRow.draft_id == dr.id, SldOpRow.seq <= seq - MAX_OPS))
    dr.updated_at = _now()


def push_op(db: Session, user: Principal, diagram_id: int, label: str | None, do: dict, undo: dict) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id)
    if P.is_empty(do):
        raise unprocessable("Empty operation", "empty_op")
    dr = _ensure_draft(db, user, d)
    _append_op(db, dr, label, do, undo, apply=True)
    if len(dr.doc.get("nodes", [])) > MAX_NODES:
        db.rollback()
        raise unprocessable("Diagram too large", "diagram_too_large")
    db.commit()
    return draft_out(db, dr, with_doc=False, history=1)


def _step(db: Session, user: Principal, diagram_id: int, direction: str) -> dict[str, Any]:
    d = get_diagram(db, user, diagram_id)
    dr = _get_draft(db, d.id, user.id, lock=True)
    if dr is None:
        raise conflict("Nothing to " + direction, "nothing_to_" + direction)
    if direction == "undo":
        op = db.scalar(select(SldOpRow).where(SldOpRow.draft_id == dr.id, SldOpRow.seq == dr.cursor))
        if op is None:
            raise conflict("Nothing to undo", "nothing_to_undo")
        patch, dr.cursor = op.undo_patch, dr.cursor - 1
    else:
        op = db.scalar(select(SldOpRow).where(SldOpRow.draft_id == dr.id, SldOpRow.seq == dr.cursor + 1))
        if op is None:
            raise conflict("Nothing to redo", "nothing_to_redo")
        patch, dr.cursor = op.do_patch, dr.cursor + 1
    dr.doc = P.apply_patch(dr.doc, patch)
    dr.updated_at = _now()
    db.commit()
    return {**draft_out(db, dr, with_doc=False, history=1), "patch": patch, "label": op.label}


def undo(db: Session, user: Principal, diagram_id: int) -> dict[str, Any]:
    return _step(db, user, diagram_id, "undo")


def redo(db: Session, user: Principal, diagram_id: int) -> dict[str, Any]:
    return _step(db, user, diagram_id, "redo")


def discard_draft(db: Session, user: Principal, diagram_id: int) -> None:
    d = get_diagram(db, user, diagram_id)
    dr = _get_draft(db, d.id, user.id, lock=True)
    if dr is not None:
        db.delete(dr)
        audit.record(db, user, "sld.draft.discard", "sld", d.id)
        db.commit()


# ---------------------------------------------------------------------------------------------- server-side PDF
def report_pdf(db: Session, user: Principal, diagram_id: int, n: int | None) -> tuple[str, bytes]:
    from app.engines.reports import KVSection, Provenance, ReportSpec, TableSection, render  # local import: heavy deps

    d = get_diagram(db, user, diagram_id)
    v = get_version(db, d, n if n is not None else (d.published_version or d.current_version))
    rep = validate(v.doc).to_dict()
    types: dict[str, int] = {}
    for nd in v.doc.get("nodes", []):
        types[nd["type"]] = types.get(nd["type"], 0) + 1
    prov = Provenance("calculated", "SLD document + grid-rule validation engine", _now().strftime("%Y-%m-%d %H:%M UTC"))
    versions = db.scalars(select(SldVersionRow).where(SldVersionRow.diagram_id == d.id).order_by(SldVersionRow.version.desc()).limit(30)).all()
    spec = ReportSpec(
        title=f"Single-line diagram - {d.name}", subtitle=f"Version {v.version} ({v.status})", generated_by=user.username, provenance=prov, orientation="portrait",
        filters={"scope": f"{d.scope_type} {d.scope_id or ''}".strip()},
        sections=[
            KVSection("Title block", {"Diagram": d.name, "Scope": f"{d.scope_type} {d.scope_id or ''}".strip(), "Version": v.version, "Status": v.status,
                                      "Author": v.author, "Saved": v.created_at.strftime("%Y-%m-%d %H:%M UTC"), "Nodes": v.node_count, "Connections": v.edge_count,
                                      "Grid-rule validation": "PASS" if rep["valid"] else f"FAIL ({rep['stats'].get('errors', 0)} errors)"}),
            TableSection("Component inventory", ["Type", "Count"], [[k, n_] for k, n_ in sorted(types.items())], totals={"Count": "sum", "Type": "Total"}),
            TableSection("Validation findings", ["Severity", "Rule", "Message"], [[i["severity"], i["rule"], i["message"]] for i in rep["issues"][:200]] or [["-", "-", "no findings"]]),
            TableSection("Version history", ["Version", "Status", "Author", "Saved", "Comment"],
                         [[x.version, x.status, x.author, x.created_at.strftime("%Y-%m-%d %H:%M"), x.comment or ""] for x in versions]),
        ],
        disclaimer="Generated from the registered network topology; open the live diagram in the platform for the graphical view and operational overlay.")
    out = render(spec, "pdf")
    return out.filename, out.content
