"""SLD API (all under /api/v1). Static routes are declared BEFORE `/sld/{diagram_id}`."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import PageParams, page_response, require, require_any
from app.core.errors import unprocessable
from app.core.principal import Principal
from app.engines.sld import (
    ALLOWED_CONNECTIONS, NODE_TYPES, PORTS, SCHEMA_VERSION, SldDiagram, SldNode, check_connection, check_operation, diagram_json_schema, validate,
)
from app.engines.sld.rules import DEFAULT_VOLTAGE_TOLERANCE
from app.engines.sld.schema import DEFAULT_SIZE
from app.modules.sld import live as livemod
from app.modules.sld import patch as P
from app.modules.sld import service as svc
from app.modules.sld.schemas import (
    CheckConnectionIn, CheckOperationIn, DiagramCreateIn, DiagramUpdateIn, DraftOpIn, DraftPutIn, GenerateIn, InsertNodeIn, LiveIn, MoveCircuitIn, ReviewIn,
    RotateCircuitIn, RotateNodeIn, ValidateIn, VersionSaveIn,
)

router = APIRouter(prefix="/sld", tags=["sld"])
_read = require("sld:read")
_edit = require("sld:edit")
_approve = require("sld:approve")


def _node(n: dict) -> SldNode:
    try:
        return SldNode.model_validate(n)
    except ValidationError as ex:
        raise unprocessable("Invalid node", "invalid_node", {"errors": [{"loc": list(e["loc"]), "message": e["msg"]} for e in ex.errors()[:10]]})


# ================================================================== static routes
@router.get("/rules")
def rules(user: Principal = Depends(_read)):
    """Grid rules for instant client-side validation while dragging (the server remains authoritative)."""
    return {"schema_version": SCHEMA_VERSION, "matrix": ALLOWED_CONNECTIONS, "ports": PORTS, "node_types": NODE_TYPES, "default_size": {k: list(v) for k, v in DEFAULT_SIZE.items()},
            "voltage_tolerance": DEFAULT_VOLTAGE_TOLERANCE, "json_schema_url": "/api/v1/sld/schema"}


@router.get("/schema")
def json_schema(user: Principal = Depends(_read)):
    return diagram_json_schema()


@router.get("")
def list_diagrams(q: str | None = None, scope_type: str | None = None, status: str | None = None, p: PageParams = Depends(),
                  user: Principal = Depends(_read), db: Session = Depends(get_db)):
    items, total = svc.list_diagrams(db, user, p.offset, p.page_size, q, scope_type, status)
    return page_response(items, total, p)


@router.post("", status_code=201)
def create_diagram(body: DiagramCreateIn, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.create_blank(db, user, body.name, body.description, body.doc)


@router.post("/generate", status_code=201)
def generate(body: GenerateIn, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.generate(db, user, body.model_dump())


@router.get("/approvals")
def approvals(decision: str | None = Query("pending", description="pending|approved|rejected|auto|all"), p: PageParams = Depends(),
              user: Principal = Depends(require_any("sld:approve", "sld:edit")), db: Session = Depends(get_db)):
    items, total = svc.approvals_queue(db, user, None if decision == "all" else decision, p.offset, p.page_size)
    return page_response(items, total, p)


@router.post("/validate")
def validate_doc(body: ValidateIn, user: Principal = Depends(_read)):
    return {**validate(body.doc).to_dict(), "data_class": "calculated", "source": "grid-rule validation engine"}


@router.post("/check-connection")
def check_conn(body: CheckConnectionIn, user: Principal = Depends(_read)):
    doc = SldDiagram.model_validate(body.doc) if body.doc else None
    chk = check_connection(_node(body.from_node), _node(body.to_node), body.from_handle, body.to_handle, doc, normally_open=body.normally_open)
    return chk.to_dict()


@router.post("/check-operation")
def check_op(body: CheckOperationIn, user: Principal = Depends(_read)):
    return check_operation(body.doc, body.node_id, body.action).to_dict()


@router.post("/live")
def live_for_doc(body: LiveIn, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Operational overlay for the document the editor is showing (works for unsaved edits)."""
    return livemod.compute_overlay(db, body.doc)


# ---- circuit operations (return do/undo patches the editor pushes as one undoable step)
def _op_result(doc: dict, do: dict) -> dict:
    after = P.apply_patch(doc, do)
    return {"patch": do, "undo_patch": P.make_patch(after, doc), "stats": P.patch_stats(do), "validation": validate(after).to_dict()}


@router.post("/ops/insert-node")
def op_insert(body: InsertNodeIn, user: Principal = Depends(_edit)):
    node = _node(body.node).model_dump(mode="json", by_alias=True)
    do, reasons = P.insert_node(body.doc, body.edge_id, node)
    if do is None:
        raise unprocessable("This device cannot be inserted here: " + "; ".join(r["message"] for r in reasons), "insert_refused", {"reasons": reasons})
    return _op_result(body.doc, do)


@router.post("/ops/move-circuit")
def op_move(body: MoveCircuitIn, user: Principal = Depends(_edit)):
    if body.node_id not in {n["id"] for n in body.doc.get("nodes", [])}:
        raise unprocessable(f"node '{body.node_id}' not found", "node_not_found")
    return _op_result(body.doc, P.move_circuit(body.doc, body.node_id, body.dx, body.dy))


@router.post("/ops/rotate-circuit")
def op_rotate_circuit(body: RotateCircuitIn, user: Principal = Depends(_edit)):
    if body.node_id not in {n["id"] for n in body.doc.get("nodes", [])}:
        raise unprocessable(f"node '{body.node_id}' not found", "node_not_found")
    return _op_result(body.doc, P.rotate_circuit(body.doc, body.node_id, body.degrees, body.rotate_nodes))


@router.post("/ops/rotate-node")
def op_rotate_node(body: RotateNodeIn, user: Principal = Depends(_edit)):
    n = next((x for x in body.doc.get("nodes", []) if x["id"] == body.node_id), None)
    if n is None:
        raise unprocessable(f"node '{body.node_id}' not found", "node_not_found")
    if n.get("type") not in ("power_transformer", "distribution_transformer", "generator", "solar_pv", "battery", "capacitor_bank", "load", "feeder", "grid_source", "meter",
                             "circuit_breaker", "isolator", "switch", "busbar"):
        raise unprocessable("This element cannot be rotated", "not_rotatable")
    return _op_result(body.doc, P.rotate_node(body.doc, body.node_id, body.degrees))


# ================================================================== a single diagram
@router.get("/{diagram_id}")
def get_diagram(diagram_id: int, version: int | None = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    d = svc.get_diagram(db, user, diagram_id)
    v = svc.get_version(db, d, version)
    out = {"diagram": svc.diagram_out(d), "version": svc.version_out(v, with_doc=True)}
    if user.has("sld:edit"):
        out["draft"] = svc.draft_out(db, svc._get_draft(db, d.id, user.id), with_doc=False)
    return out


@router.put("/{diagram_id}")
def update_diagram(diagram_id: int, body: DiagramUpdateIn, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.update_meta(db, user, diagram_id, body.name, body.description)


@router.delete("/{diagram_id}", status_code=204)
def delete_diagram(diagram_id: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    svc.delete_diagram(db, user, diagram_id)
    return Response(status_code=204)


@router.post("/{diagram_id}/regenerate")
def regenerate(diagram_id: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.regenerate(db, user, diagram_id)


@router.get("/{diagram_id}/live")
def live(diagram_id: int, version: int | None = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    d = svc.get_diagram(db, user, diagram_id)
    return livemod.compute_overlay(db, svc.get_version(db, d, version if version is not None else d.published_version or d.current_version).doc)


@router.get("/{diagram_id}/report.pdf")
def report(diagram_id: int, version: int | None = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    name, content = svc.report_pdf(db, user, diagram_id, version)
    return Response(content, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- versions
@router.get("/{diagram_id}/versions")
def versions(diagram_id: int, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    from sqlalchemy import select

    from app.modules.sld.models import SldVersionRow

    d = svc.get_diagram(db, user, diagram_id)
    rows = db.scalars(select(SldVersionRow).where(SldVersionRow.diagram_id == d.id).order_by(SldVersionRow.version.desc())).all()
    return {"diagram": svc.diagram_out(d), "items": [svc.version_out(v) for v in rows]}


@router.post("/{diagram_id}/versions", status_code=201)
def save_version(diagram_id: int, body: VersionSaveIn, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.save_version(db, user, diagram_id, body.comment, body.doc)


@router.get("/{diagram_id}/versions/{n}")
def get_version(diagram_id: int, n: int, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    d = svc.get_diagram(db, user, diagram_id)
    return svc.version_out(svc.get_version(db, d, n), with_doc=True)


@router.post("/{diagram_id}/versions/{n}/restore", status_code=201)
def restore(diagram_id: int, n: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.restore_version(db, user, diagram_id, n)


@router.get("/{diagram_id}/compare")
def compare(diagram_id: int, a: int = Query(..., alias="from"), b: int = Query(..., alias="to"), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return svc.compare(db, user, diagram_id, a, b)


# ---- approval workflow
@router.get("/{diagram_id}/versions/{n}/review")
def review(diagram_id: int, n: int, user: Principal = Depends(require_any("sld:approve", "sld:edit")), db: Session = Depends(get_db)):
    out = svc.review(db, user, diagram_id, n)
    db.rollback()  # the applicability dry-run never persists
    return out


@router.post("/{diagram_id}/versions/{n}/submit")
def submit(diagram_id: int, n: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.submit(db, user, diagram_id, n)


@router.post("/{diagram_id}/versions/{n}/withdraw")
def withdraw(diagram_id: int, n: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.withdraw(db, user, diagram_id, n)


@router.post("/{diagram_id}/versions/{n}/approve")
def approve(diagram_id: int, n: int, body: ReviewIn | None = None, user: Principal = Depends(_approve), db: Session = Depends(get_db)):
    return svc.approve(db, user, diagram_id, n, body.comment if body else None)


@router.post("/{diagram_id}/versions/{n}/reject")
def reject(diagram_id: int, n: int, body: ReviewIn, user: Principal = Depends(_approve), db: Session = Depends(get_db)):
    return svc.reject(db, user, diagram_id, n, body.comment)


# ---- drafts (server-side working copy + persistent undo/redo)
@router.get("/{diagram_id}/draft")
def get_draft(diagram_id: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.get_draft(db, user, diagram_id)


@router.put("/{diagram_id}/draft")
def put_draft(diagram_id: int, body: DraftPutIn, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.put_draft(db, user, diagram_id, body.doc, body.base_version, body.reset_history)


@router.delete("/{diagram_id}/draft", status_code=204)
def discard_draft(diagram_id: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    svc.discard_draft(db, user, diagram_id)
    return Response(status_code=204)


@router.post("/{diagram_id}/draft/ops")
def push_op(diagram_id: int, body: DraftOpIn, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.push_op(db, user, diagram_id, body.label, body.do, body.undo)


@router.post("/{diagram_id}/draft/undo")
def undo(diagram_id: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.undo(db, user, diagram_id)


@router.post("/{diagram_id}/draft/redo")
def redo(diagram_id: int, user: Principal = Depends(_edit), db: Session = Depends(get_db)):
    return svc.redo(db, user, diagram_id)
