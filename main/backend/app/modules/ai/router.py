"""AI-CORE HTTP API (all under /api/v1). See docs/05 §7 "AI-CORE" for the table."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.db import get_db, get_engine
from app.core.deps import current_user, require, require_any
from app.core.errors import bad_request, not_found, unprocessable
from app.core.principal import Principal
from app.modules.ai.chat import store as chat_store
from app.modules.ai.llm import get_provider, mode_label
from app.modules.ai.models import ChatMessage, KbChunk, KbDocument, NlqHistory
from app.modules.ai.nlq import executor, parser, presenter
from app.modules.ai.nlq.catalog import get_catalog
from app.modules.ai.nlq.service import answer, run_user_sql
from app.modules.ai.rag import service as rag
from app.modules.ai.rag.extract import ExtractError

router = APIRouter(tags=["ai"])

NLQ = require("ai:nlq")
KB_READ = require("knowledge:read")
KB_MANAGE = require("knowledge:manage")
CHAT_ANY = require_any("ai:nlq", "ai:copilot")


# ------------------------------------------------------------------------------------------------ status / LLM
@router.get("/ai/status")
def ai_status(user: Principal = Depends(require_any("ai:nlq", "ai:copilot", "knowledge:read", "admin:config")), db: Session = Depends(get_db)) -> dict[str, Any]:
    p = get_provider()
    cat = get_catalog(get_engine())
    return {
        "llm": p.describe(), "mode": "llm" if p.available else "deterministic", "mode_label": mode_label(p),
        "nlq": {"tables": list(cat.tables), "read_only_role": executor.ro_status()},
        "knowledge": {"documents": db.scalar(select(func.count()).select_from(KbDocument).where(KbDocument.scope == "kb")) or 0,
                      "chunks": db.scalar(select(func.count()).select_from(KbChunk).join(KbDocument, KbDocument.id == KbChunk.document_id).where(KbDocument.scope == "kb")) or 0},
    }


@router.post("/ai/llm/test")
def llm_test(user: Principal = Depends(require("admin:config")), db: Session = Depends(get_db)) -> dict[str, Any]:
    res = get_provider().test_connection()
    audit.record(db, user, "ai.llm_test", "llm", res.get("provider"), detail={k: v for k, v in res.items() if k != "reply"}, outcome="success" if res.get("ok") else "failure")
    db.commit()
    return res


# ------------------------------------------------------------------------------------------------ NLQ
class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None
    chart: str | None = Field(default=None, pattern="^(bar|line|pie|table)$")


class SqlBody(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)


class RenameBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)


@router.get("/nlq/examples")
def nlq_examples(user: Principal = Depends(NLQ)) -> dict[str, Any]:
    return {"examples": parser.HELP_EXAMPLES,
            "followups": ["Filter only Zone 1", "Compare their loading with yesterday", "Show as a line chart", "Show top 5"],
            "demo_chain": ["Show the top 10 overloaded feeders and generate a bar chart", "Filter only Zone 1.", "Compare their loading with yesterday."]}


@router.get("/nlq/catalog")
def nlq_catalog(user: Principal = Depends(NLQ)) -> dict[str, Any]:
    return get_catalog(get_engine()).to_dict()


@router.get("/nlq/sessions")
def nlq_sessions(user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": chat_store.list_sessions(db, user, "nlq")}


@router.post("/nlq/sessions", status_code=201)
def nlq_new_session(user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = chat_store.create_session(db, user, "nlq")
    db.commit()
    return {"id": s.id, "title": s.title}


@router.get("/nlq/sessions/{sid}")
def nlq_session(sid: str, user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = chat_store.get_session(db, user, sid, "nlq")
    msgs = chat_store.messages(db, sid)
    return {"id": s.id, "title": s.title, "state": s.state and {"query": (s.state or {}).get("query")},
            "messages": [{"id": m.id, "role": m.role, "content": m.content, "payload": m.payload, "created_at": m.created_at} for m in msgs]}


@router.patch("/nlq/sessions/{sid}")
def nlq_rename(sid: str, body: RenameBody, user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = chat_store.get_session(db, user, sid, "nlq")
    chat_store.rename(db, s, body.title)
    db.commit()
    return {"id": s.id, "title": s.title}


@router.delete("/nlq/sessions/{sid}", status_code=204)
def nlq_delete(sid: str, user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> Response:
    s = chat_store.get_session(db, user, sid, "nlq")
    chat_store.delete_session(db, s)
    audit.record(db, user, "nlq.session_deleted", "chat_session", sid)
    db.commit()
    return Response(status_code=204)


@router.post("/nlq/ask")
def nlq_ask(body: AskBody, user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> dict[str, Any]:
    return answer(db, user, body.question, body.session_id, chart=body.chart)


@router.post("/nlq/sql")
def nlq_sql(body: SqlBody, user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Run an (edited) SELECT through the same validator, org-scope restriction and read-only executor."""
    return run_user_sql(db, user, body.sql)


@router.get("/nlq/messages/{mid}/export")
def nlq_export(mid: int, format: str = Query("csv", pattern="^(csv|xlsx)$"), user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> Response:
    m = db.get(ChatMessage, mid)
    if m is None or not m.payload:
        raise not_found("Result not found")
    chat_store.get_session(db, user, m.session_id, "nlq")  # ownership
    p = m.payload
    cols = [c["name"] for c in p.get("columns", [])]
    rows = p.get("rows", [])
    if not cols:
        raise unprocessable("This answer has no tabular result to export", "nothing_to_export")
    audit.record(db, user, "nlq.export", "chat_message", mid, detail={"format": format, "rows": len(rows)})
    db.commit()
    if format == "xlsx":
        data = presenter.to_xlsx(cols, rows, p.get("sql"), p.get("interpretation"))
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="nlq_result_{mid}.xlsx"'})
    return Response(presenter.to_csv(cols, rows), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="nlq_result_{mid}.csv"'})


@router.get("/nlq/history")
def nlq_history(limit: int = Query(50, ge=1, le=200), user: Principal = Depends(NLQ), db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.scalars(select(NlqHistory).where(NlqHistory.user_id == user.id).order_by(NlqHistory.id.desc()).limit(limit))
    return {"items": [{"id": r.id, "ts": r.ts, "question": r.question, "sql": r.sql, "status": r.status, "rows": r.row_count, "exec_ms": r.exec_ms, "mode": r.mode} for r in rows]}


# ------------------------------------------------------------------------------------------------ knowledge base
def _doc_dict(d: KbDocument, detail: bool = False) -> dict[str, Any]:
    out = {"id": d.id, "key": d.doc_key, "title": d.title, "filename": d.filename, "mime": d.mime, "category": d.category, "source": d.source,
           "synthetic": d.synthetic, "chunks": d.n_chunks, "chars": d.n_chars, "uploaded_by": d.uploaded_by, "created_at": d.created_at, "updated_at": d.updated_at,
           "scope": d.scope, "session_id": d.session_id}
    if detail:
        out["content"] = d.content
    return out


@router.get("/knowledge/documents")
def kb_list(q: str | None = None, category: str | None = None, user: Principal = Depends(KB_READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    stmt = select(KbDocument).where(KbDocument.scope == "kb").order_by(KbDocument.doc_key)
    if category:
        stmt = stmt.where(KbDocument.category == category)
    if q:
        stmt = stmt.where(KbDocument.title.ilike(f"%{q}%"))
    docs = list(db.scalars(stmt))
    cats = sorted({d.category for d in db.scalars(select(KbDocument).where(KbDocument.scope == "kb")) if d.category})
    return {"items": [_doc_dict(d) for d in docs], "total": len(docs), "categories": cats}


@router.get("/knowledge/documents/{doc_id}")
def kb_get(doc_id: int, user: Principal = Depends(KB_READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    d = db.get(KbDocument, doc_id)
    if d is None or d.scope != "kb":
        raise not_found("Document not found")
    chunks = db.execute(select(KbChunk.id, KbChunk.ord, KbChunk.section, KbChunk.page).where(KbChunk.document_id == d.id).order_by(KbChunk.ord)).all()
    out = _doc_dict(d, True)
    out["sections"] = [{"id": c.id, "ord": c.ord, "section": c.section, "page": c.page} for c in chunks]
    return out


@router.post("/knowledge/documents", status_code=201)
async def kb_upload(file: UploadFile = File(...), title: str | None = Form(None), category: str | None = Form(None),
                    user: Principal = Depends(KB_MANAGE), db: Session = Depends(get_db)) -> dict[str, Any]:
    data = await file.read()
    try:
        doc = rag.add_document(db, filename=file.filename or "upload", data=data, scope="kb", title=title, category=category or "uploaded", uploaded_by=user.username)
    except ExtractError as e:
        raise unprocessable(str(e), "unsupported_document") from e
    audit.record(db, user, "kb.upload", "kb_document", doc.doc_key, after={"title": doc.title, "chunks": doc.n_chunks, "bytes": len(data)})
    db.commit()
    return _doc_dict(doc)


@router.delete("/knowledge/documents/{doc_id}", status_code=204)
def kb_delete(doc_id: int, user: Principal = Depends(KB_MANAGE), db: Session = Depends(get_db)) -> Response:
    d = db.get(KbDocument, doc_id)
    if d is None or d.scope != "kb":
        raise not_found("Document not found")
    audit.record(db, user, "kb.delete", "kb_document", d.doc_key, before={"title": d.title, "source": d.source})
    rag.delete_document(db, d)
    db.commit()
    return Response(status_code=204)


@router.post("/knowledge/reindex")
def kb_reindex(user: Principal = Depends(KB_MANAGE), db: Session = Depends(get_db)) -> dict[str, Any]:
    seeded = rag.seed_kb_if_needed(db)
    db.commit()
    stats = rag.reindex(db)
    audit.record(db, user, "kb.reindex", "kb", None, detail={**seeded, **stats})
    db.commit()
    return {**seeded, **stats}


@router.get("/knowledge/search")
def kb_search(q: str = Query(..., min_length=2, max_length=300), k: int = Query(6, ge=1, le=20), category: str | None = None,
              user: Principal = Depends(KB_READ), db: Session = Depends(get_db)) -> dict[str, Any]:
    hits = rag.search_kb(db, q, k, category)
    return {"query": q, "results": [h.to_dict() for h in hits], "answer": rag.extractive_answer(q, hits),
            "provenance": {"data_class": "ai_inferred" if False else "measured", "source": "knowledge base (synthetic training material)", "method": "BM25"}}


# ------------------------------------------------------------------------------------------------ per-chat documents
@router.post("/chat/sessions/{sid}/documents", status_code=201)
async def chat_doc_upload(sid: str, file: UploadFile = File(...), user: Principal = Depends(CHAT_ANY), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = chat_store.get_session(db, user, sid)
    data = await file.read()
    try:
        doc = rag.add_document(db, filename=file.filename or "upload", data=data, scope="chat", session_id=s.id, category="chat_upload", uploaded_by=user.username)
    except ExtractError as e:
        raise unprocessable(str(e), "unsupported_document") from e
    audit.record(db, user, "chat.document_upload", "kb_document", doc.doc_key, after={"session": s.id, "title": doc.title, "bytes": len(data)})
    db.commit()
    out = _doc_dict(doc)
    out["parameters"] = rag.document_parameters(doc)
    out["note"] = "Used only as context for this conversation; not added to the knowledge base."
    return out


@router.get("/chat/sessions/{sid}/documents")
def chat_doc_list(sid: str, user: Principal = Depends(CHAT_ANY), db: Session = Depends(get_db)) -> dict[str, Any]:
    chat_store.get_session(db, user, sid)
    docs = list(db.scalars(select(KbDocument).where(KbDocument.scope == "chat", KbDocument.session_id == sid).order_by(KbDocument.id)))
    return {"items": [{**_doc_dict(d), "parameters": rag.document_parameters(d)} for d in docs]}


@router.delete("/chat/sessions/{sid}/documents/{doc_id}", status_code=204)
def chat_doc_delete(sid: str, doc_id: int, user: Principal = Depends(CHAT_ANY), db: Session = Depends(get_db)) -> Response:
    chat_store.get_session(db, user, sid)
    d = db.get(KbDocument, doc_id)
    if d is None or d.scope != "chat" or d.session_id != sid:
        raise not_found("Document not found")
    rag.delete_document(db, d)
    db.commit()
    return Response(status_code=204)


@router.get("/chat/sessions/{sid}/search")
def chat_doc_search(sid: str, q: str = Query(..., min_length=2), k: int = Query(5, ge=1, le=20), user: Principal = Depends(CHAT_ANY), db: Session = Depends(get_db)) -> dict[str, Any]:
    chat_store.get_session(db, user, sid)
    hits = rag.search_chat_docs(db, sid, q, k)
    return {"query": q, "results": [h.to_dict() for h in hits], "scope": "chat"}
