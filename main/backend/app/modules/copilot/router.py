"""Copilot HTTP API (all under /api/v1/copilot). Endpoint table: docs/05 §7 "COPILOT"."""
from __future__ import annotations

import json
import logging
import queue
import threading
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import SessionLocal, get_db
from app.core.deps import require
from app.core.errors import ApiError, forbidden, not_found
from app.core.principal import Principal
from app.modules.ai.chat import store as chat_store
from app.modules.ai.models import ChatMessage, ChatSession
from app.modules.copilot import cards as C
from app.modules.copilot import service as svc
from app.modules.copilot.models import CopilotArtifact, CopilotFeedback, CopilotToolCall

log = logging.getLogger("copilot.api")
router = APIRouter(prefix="/copilot", tags=["copilot"])
COPILOT = require("ai:copilot")


class ChatIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    session_id: Optional[str] = None
    stream: bool = False


class RenameIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)


class FeedbackIn(BaseModel):
    rating: int = Field(..., ge=-1, le=1)
    comment: Optional[str] = Field(None, max_length=1000)


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(C.jsonable(data), default=str)}\n\n"


def _chunks(text: str, n: int = 90):
    words = text.split(" ")
    buf = ""
    for w in words:
        if len(buf) + len(w) + 1 > n and buf:
            yield buf
            buf = ""
        buf += (" " if buf else "") + w
    if buf:
        yield buf


@router.post("/chat")
def chat(body: ChatIn, user: Principal = Depends(COPILOT)):
    """Ask the Copilot. `stream=false` → one JSON message. `stream=true` → Server-Sent Events:
    meta · status* · tool* · agent_run* · agent_step* · delta* (answer text) · done (full message) | error."""
    if not body.stream:
        db = SessionLocal()
        try:
            out = svc.answer(db, user, body.message, body.session_id)
        finally:
            db.close()
        return JSONResponse(C.jsonable(out))

    svc.check_rate(user)  # proper 429 before the stream starts
    q: "queue.Queue[Optional[tuple[str, Any]]]" = queue.Queue()

    def emit(k: str, p: dict[str, Any]) -> None:
        q.put((k, p))

    def work() -> None:
        db = SessionLocal()
        try:
            svc.answer(db, user, body.message, body.session_id, emit=emit, _skip_rate=True)
        except ApiError as e:
            q.put(("error", {"code": e.code, "message": e.message, "status": e.status_code}))
        except Exception as e:  # noqa: BLE001
            log.exception("copilot stream failed")
            q.put(("error", {"code": "internal_error", "message": f"{type(e).__name__}: {str(e)[:160]}", "status": 500}))
        finally:
            db.close()
            q.put(None)

    threading.Thread(target=work, name="copilot-chat", daemon=True).start()

    def gen():
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if item is None:
                return
            k, p = item
            if k == "done":
                for c in _chunks(p.get("answer") or ""):
                    yield _sse("delta", {"text": c + " "})
            yield _sse(k, p)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


# ------------------------------------------------------------------------------------------------ sessions
def _msg_out(m: ChatMessage) -> dict[str, Any]:
    return {"id": m.id, "role": m.role, "content": m.content, "payload": m.payload, "created_at": m.created_at}


@router.get("/sessions")
def sessions(user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    return {"items": chat_store.list_sessions(db, user, "copilot", 100)}


@router.post("/sessions", status_code=201)
def new_session(user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    s = chat_store.create_session(db, user, "copilot")
    db.commit()
    return {"id": s.id, "title": s.title}


@router.get("/sessions/{sid}")
def session(sid: str, user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    s = chat_store.get_session(db, user, sid, "copilot")
    return {"id": s.id, "title": s.title, "created_at": s.created_at, "updated_at": s.updated_at, "messages": [_msg_out(m) for m in chat_store.messages(db, s.id)]}


@router.patch("/sessions/{sid}")
def rename(sid: str, body: RenameIn, user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    s = chat_store.get_session(db, user, sid, "copilot")
    chat_store.rename(db, s, body.title)
    db.commit()
    return {"id": s.id, "title": s.title}


@router.delete("/sessions/{sid}", status_code=204)
def delete_session(sid: str, user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    s = chat_store.get_session(db, user, sid, "copilot")
    child = ((s.state or {}).get("copilot") or {}).get("nlq_session")
    for a in db.scalars(select(CopilotArtifact).where(CopilotArtifact.session_id == sid)).all():
        for f in (a.files or {}).values():
            try:
                Path(f["path"]).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
    db.execute(delete(CopilotArtifact).where(CopilotArtifact.session_id == sid))
    chat_store.delete_session(db, s)
    if child:
        c = db.get(ChatSession, child)
        if c is not None and c.user_id == user.id:
            chat_store.delete_session(db, c)
    audit.record(db, user, "copilot.session_delete", "chat_session", sid)
    db.commit()
    return Response(status_code=204)


@router.get("/sessions/{sid}/export")
def export(sid: str, format: str = Query("md", pattern="^(md|json)$"), user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    s = chat_store.get_session(db, user, sid, "copilot")
    msgs = chat_store.messages(db, s.id)
    audit.record(db, user, "copilot.export", "chat_session", sid, detail={"format": format})
    db.commit()
    if format == "json":
        return JSONResponse(C.jsonable({"id": s.id, "title": s.title, "messages": [_msg_out(m) for m in msgs]}), headers={"Content-Disposition": f'attachment; filename="copilot_{s.id[:8]}.json"'})
    lines = [f"# {s.title}", ""]
    for m in msgs:
        if m.role == "user":
            lines += [f"**You:** {m.content}", ""]
        else:
            p = m.payload or {}
            lines += [f"**Copilot** ({(p.get('provenance') or {}).get('mode_label', '')}):", "", m.content or "", ""]
            pv = p.get("provenance") or {}
            if pv.get("sources"):
                lines.append(f"_Sources: {', '.join(pv['sources'])}; data class: {pv.get('data_class')}; as of {pv.get('as_of')}_")
            for n in p.get("notes") or []:
                lines.append(f"> {n}")
            for c in p.get("cards") or []:
                if c.get("type") == "table":
                    cols = c.get("columns") or []
                    lines += ["", "| " + " | ".join(x["label"] for x in cols) + " |", "|" + "---|" * len(cols)]
                    for r in (c.get("rows") or [])[:30]:
                        lines.append("| " + " | ".join(str(r.get(x["key"], "")) for x in cols) + " |")
                if c.get("type") == "sql" and c.get("sql"):
                    lines += ["", "```sql", c["sql"], "```"]
            lines.append("")
    return Response("\n".join(lines), media_type="text/markdown", headers={"Content-Disposition": f'attachment; filename="copilot_{s.id[:8]}.md"'})


# ------------------------------------------------------------------------------------------------ feedback / info
@router.post("/messages/{mid}/feedback", status_code=201)
def feedback(mid: int, body: FeedbackIn, user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    m = db.get(ChatMessage, mid)
    if m is None:
        raise not_found("Message not found")
    s = chat_store.get_session(db, user, m.session_id, "copilot")
    if m.role != "assistant":
        raise not_found("Message not found")
    db.execute(delete(CopilotFeedback).where(CopilotFeedback.message_id == mid, CopilotFeedback.user_id == user.id))
    db.add(CopilotFeedback(message_id=mid, session_id=s.id, user_id=user.id, rating=body.rating, comment=body.comment))
    audit.record(db, user, "copilot.feedback", "chat_message", mid, detail={"rating": body.rating})
    db.commit()
    return {"message_id": mid, "rating": body.rating}


@router.get("/messages/{mid}/trace")
def trace(mid: int, user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    """Tool calls made to produce an answer (what ran, with which arguments, how long)."""
    m = db.get(ChatMessage, mid)
    if m is None:
        raise not_found("Message not found")
    chat_store.get_session(db, user, m.session_id, "copilot")
    rows = db.scalars(select(CopilotToolCall).where(CopilotToolCall.message_id == mid).order_by(CopilotToolCall.id)).all()
    return {"items": [{"tool": r.tool, "kind": r.kind, "args": r.args, "status": r.status, "duration_ms": r.duration_ms, "summary": r.summary, "origin": r.origin, "ts": r.ts} for r in rows]}


@router.get("/suggestions")
def suggestions(user: Principal = Depends(COPILOT)):
    return {"items": svc.suggestions(user)}


@router.get("/status")
def status(user: Principal = Depends(COPILOT)):
    return svc.status(user)


# ------------------------------------------------------------------------------------------------ artifacts (generated reports)
@router.get("/artifacts/{aid}/download")
def download(aid: str, format: str = Query("pdf", pattern="^(pdf|xlsx|csv)$"), user: Principal = Depends(COPILOT), db: Session = Depends(get_db)):
    a = db.get(CopilotArtifact, aid)
    if a is None or (a.user_id != user.id and not user.has("admin:config")):
        raise not_found("Artifact not found")
    f = (a.files or {}).get(format)
    if not f:
        raise not_found(f"This artifact has no {format} file")
    p = Path(f["path"])
    if not p.exists():
        raise not_found("The file is no longer available")
    data = p.read_bytes()
    audit.record(db, user, "copilot.artifact_download", "copilot_artifact", aid, detail={"format": format, "size": len(data)})
    db.commit()
    return Response(content=data, media_type=f.get("media_type") or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{f.get("filename") or aid + "." + format}"', "X-Checksum-Sha256": f.get("sha256") or "",
                             "Access-Control-Expose-Headers": "Content-Disposition, X-Checksum-Sha256"})
