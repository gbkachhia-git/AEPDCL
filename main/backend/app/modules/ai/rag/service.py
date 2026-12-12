"""Knowledge-base + per-chat document retrieval (RAG) with citations.

Python API (for the Copilot / agents):
    search_kb(db, query, k=5, category=None)            -> list[Citation]      enterprise knowledge base only
    search_chat_docs(db, session_id, query, k=5)        -> list[Citation]      documents uploaded to THAT chat only
    retrieve(db, query, session_id=None, k=5)           -> {"kb": [...], "chat": [...]}   kept separate so answers can say
                                                           which assumptions came from user documents vs enterprise knowledge
    extractive_answer(query, citations)                 -> str                 deterministic "answer" assembled from passages
    add_document(...), delete_document(...), reindex(), seed_kb_if_needed(db)

Isolation rule (RFP): chat documents (scope='chat') are stored with their session id, are never indexed in the KB index and
are never returned by KB search. Deleting a chat session removes its documents (see `purge_session_documents`).
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.modules.ai.models import KbChunk, KbDocument

from .bm25 import BM25Index
from .extract import Extracted, extract, extract_parameters
from .text import Chunk, snippet, tokenize

log = logging.getLogger("ai.rag")
SEED_DIR = Path(__file__).resolve().parent.parent / "kb_seed"


@dataclass
class Citation:
    doc_id: int
    doc_key: str
    title: str
    section: str | None
    page: int | None
    snippet: str
    score: float
    scope: str  # kb | chat
    category: str | None = None
    synthetic: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["score"] = round(self.score, 3)
        d["key"] = self.doc_key  # same field name as the document list API
        return d


# --------------------------------------------------------------------------------------- index lifecycle
_lock = threading.RLock()
_kb_index: BM25Index | None = None
_kb_docs: dict[int, tuple[str, str, str | None, bool]] = {}  # doc_id -> (key, title, category, synthetic)


def invalidate() -> None:
    global _kb_index
    with _lock:
        _kb_index = None


def _build(db: Session, scope: str, session_id: str | None = None) -> tuple[BM25Index, dict[int, tuple[str, str, str | None, bool]]]:
    q = (
        select(KbChunk.id, KbChunk.document_id, KbChunk.text, KbChunk.section, KbChunk.page, KbDocument.title, KbDocument.doc_key,
               KbDocument.category, KbDocument.synthetic)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(KbDocument.scope == scope)
        .order_by(KbChunk.document_id, KbChunk.ord)
    )
    if scope == "chat":
        q = q.where(KbDocument.session_id == session_id)
    rows = db.execute(q).all()
    meta = {r.document_id: (r.doc_key, r.title, r.category, bool(r.synthetic)) for r in rows}
    idx = BM25Index().build([(r.id, r.document_id, r.text, r.section, r.page, r.title) for r in rows])
    return idx, meta


def _kb(db: Session) -> tuple[BM25Index, dict]:
    global _kb_index, _kb_docs
    with _lock:
        if _kb_index is None:
            _kb_index, _kb_docs = _build(db, "kb")
        return _kb_index, _kb_docs


def reindex(db: Session) -> dict[str, int]:
    invalidate()
    idx, meta = _kb(db)
    return {"documents": len(meta), "chunks": len(idx.chunks)}


# --------------------------------------------------------------------------------------- embeddings (optional)
def _embeddings_enabled() -> bool:
    return bool(ss.get_setting("ai.use_embeddings", False))


def _embed(texts: list[str]) -> list[list[float]] | None:
    if not _embeddings_enabled():
        return None
    from app.modules.ai.llm import get_provider

    p = get_provider()
    if not p.available:
        return None
    try:
        return p.embed(texts)
    except Exception:  # noqa: BLE001
        log.debug("embedding failed", exc_info=True)
        return None


def _cos(a: list[float], b: list[float]) -> float:
    da = math.sqrt(sum(x * x for x in a)) or 1.0
    db_ = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b)) / (da * db_)


# --------------------------------------------------------------------------------------- documents
def _next_key(db: Session, scope: str) -> str:
    n = db.scalar(select(func.count()).select_from(KbDocument).where(KbDocument.scope == scope)) or 0
    return f"{'UP' if scope == 'kb' else 'CHAT'}-{n + 1:04d}"


def add_document(
    db: Session, *, filename: str, data: bytes, scope: str = "kb", session_id: str | None = None, title: str | None = None,
    category: str | None = None, uploaded_by: str | None = None, source: str = "upload", doc_key: str | None = None,
    synthetic: bool = False,
) -> KbDocument:
    ex: Extracted = extract(filename, data)
    return _store(db, ex, filename=filename, scope=scope, session_id=session_id, title=title, category=category,
                  uploaded_by=uploaded_by, source=source, doc_key=doc_key, synthetic=synthetic)


def _store(db: Session, ex: Extracted, *, filename: str | None, scope: str, session_id: str | None, title: str | None,
           category: str | None, uploaded_by: str | None, source: str, doc_key: str | None, synthetic: bool,
           existing: KbDocument | None = None) -> KbDocument:
    h = hashlib.sha256(ex.text.encode("utf-8", "replace")).hexdigest()
    doc = existing or KbDocument(scope=scope, session_id=session_id, doc_key=doc_key or _next_key(db, scope))
    doc.title = (title or (filename or "document").rsplit(".", 1)[0])[:255]
    doc.filename = filename
    doc.mime = ex.mime
    doc.category = category
    doc.source = source
    doc.synthetic = synthetic
    doc.content = ex.text
    doc.n_chars = len(ex.text)
    doc.content_hash = h
    doc.uploaded_by = uploaded_by
    doc.n_chunks = len(ex.chunks)
    if existing is None:
        db.add(doc)
    db.flush()
    if existing is not None:
        db.execute(delete(KbChunk).where(KbChunk.document_id == doc.id))
    vecs = _embed([c.text for c in ex.chunks]) if ex.chunks else None
    for i, c in enumerate(ex.chunks):
        db.add(KbChunk(document_id=doc.id, ord=i, section=c.section, page=c.page, text=c.text, embedding=(vecs[i] if vecs and i < len(vecs) else None)))
    db.flush()
    if scope == "kb":
        invalidate()
    return doc


def delete_document(db: Session, doc: KbDocument) -> None:
    scope = doc.scope
    db.delete(doc)
    db.flush()
    if scope == "kb":
        invalidate()


def purge_session_documents(db: Session, session_id: str) -> int:
    ids = list(db.scalars(select(KbDocument.id).where(KbDocument.scope == "chat", KbDocument.session_id == session_id)))
    if ids:
        db.execute(delete(KbDocument).where(KbDocument.id.in_(ids)))
    return len(ids)


def document_parameters(doc: KbDocument) -> list[dict]:
    """Parameters / assumptions found in an uploaded document (name, value, unit) — shown as 'from uploaded document'."""
    return extract_parameters(doc.content or "")


# --------------------------------------------------------------------------------------- search
def _to_citations(hits, meta: dict, scope: str, query: str) -> list[Citation]:
    qt = set(tokenize(query, expand=True))
    out: list[Citation] = []
    per_doc: dict[int, int] = {}
    for ch, score in hits:
        if per_doc.get(ch.doc_id, 0) >= 3:  # diversity: at most 3 passages per document
            continue
        per_doc[ch.doc_id] = per_doc.get(ch.doc_id, 0) + 1
        key, title, cat, syn = meta.get(ch.doc_id, ("?", "?", None, False))
        out.append(Citation(ch.doc_id, key, title, ch.section, ch.page, snippet(ch.text, qt), float(score), scope, cat, syn))
    return out


def _rerank(db: Session, hits, query: str):
    """Optional hybrid step: blend BM25 with cosine similarity when chunk embeddings + a query embedding exist."""
    if not hits or not _embeddings_enabled():
        return hits
    qv = _embed([query])
    if not qv:
        return hits
    ids = [h[0].chunk_id for h in hits]
    emb = dict(db.execute(select(KbChunk.id, KbChunk.embedding).where(KbChunk.id.in_(ids))).all())
    top = max(s for _, s in hits) or 1.0
    scored = []
    for ch, s in hits:
        v = emb.get(ch.chunk_id)
        scored.append((ch, 0.5 * s / top + 0.5 * max(_cos(qv[0], v), 0.0) if v else 0.5 * s / top))
    scored.sort(key=lambda x: -x[1])
    return scored


def search_kb(db: Session, query: str, k: int = 5, category: str | None = None) -> list[Citation]:
    idx, meta = _kb(db)
    allowed = {d for d, m in meta.items() if category is None or m[2] == category}
    hits = idx.search(query, k=max(k * 3, 12), doc_ids=allowed)
    hits = _rerank(db, hits, query)
    return _to_citations(hits, meta, "kb", query)[:k]


def search_chat_docs(db: Session, session_id: str, query: str, k: int = 5) -> list[Citation]:
    if not session_id:
        return []
    idx, meta = _build(db, "chat", session_id)
    hits = idx.search(query, k=max(k * 3, 12))
    return _to_citations(hits, meta, "chat", query)[:k]


def retrieve(db: Session, query: str, session_id: str | None = None, k: int = 5) -> dict[str, list[Citation]]:
    return {"kb": search_kb(db, query, k), "chat": search_chat_docs(db, session_id, query, k) if session_id else []}


def extractive_answer(query: str, citations: list[Citation], max_passages: int = 3) -> str:
    """Deterministic answer for procedure questions: the best passages verbatim, each with its source marker."""
    if not citations:
        return "I could not find this in the knowledge base. Please rephrase, or upload the relevant document."
    parts = []
    for i, c in enumerate(citations[:max_passages], 1):
        loc = f"{c.title}" + (f" — {c.section}" if c.section else "") + (f", p.{c.page}" if c.page else "")
        parts.append(f"[{i}] {c.snippet}\n    Source: {loc}")
    return "\n\n".join(parts)


# --------------------------------------------------------------------------------------- seeding
_FM = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


def _parse_seed(path: Path) -> tuple[dict[str, str], str]:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    m = _FM.match(raw)
    body = raw
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip().lower()] = v.strip()
        body = raw[m.end():]
    return meta, body


def seed_kb_if_needed(db: Session) -> dict[str, int]:
    """Idempotent: inserts missing seed documents and refreshes those whose content changed."""
    from .text import chunk_markdown

    added = updated = 0
    for path in sorted(SEED_DIR.glob("*.md")):
        meta, body = _parse_seed(path)
        key = meta.get("key") or path.stem.split("_")[0]
        title = meta.get("title") or path.stem
        ex = Extracted(body, chunk_markdown(body, title=title), "text/markdown")
        h = hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()
        cur = db.scalar(select(KbDocument).where(KbDocument.scope == "kb", KbDocument.doc_key == key))
        if cur is None:
            _store(db, ex, filename=path.name, scope="kb", session_id=None, title=title, category=meta.get("category"),
                   uploaded_by="system", source="seed", doc_key=key, synthetic=True)
            added += 1
        elif cur.content_hash != h or cur.source == "seed" and cur.title != title:
            _store(db, ex, filename=path.name, scope="kb", session_id=None, title=title, category=meta.get("category"),
                   uploaded_by="system", source="seed", doc_key=key, synthetic=True, existing=cur)
            updated += 1
    if added or updated:
        invalidate()
    return {"added": added, "updated": updated}
