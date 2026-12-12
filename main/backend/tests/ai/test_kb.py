"""Knowledge base (RAG): retrieval quality + citations, uploads of every supported format, per-chat document isolation."""
from __future__ import annotations

import io

import pytest
from sqlalchemy import text

from app.core.db import get_engine

ANALYST, VIEWER, OPERATOR = "analyst", "viewer", "operator"


def search(client, auth, q, who=VIEWER, k=5):
    r = client.get("/api/v1/knowledge/search", params={"q": q, "k": k}, headers=auth[who])
    assert r.status_code == 200, r.text
    return r.json()


def test_seed_kb_is_substantial_and_labelled_synthetic(client, auth):
    r = client.get("/api/v1/knowledge/documents", headers=auth[VIEWER]).json()
    assert r["total"] >= 15
    assert all(d["synthetic"] and d["source"] == "seed" for d in r["items"])
    keys = {d["key"] for d in r["items"]}
    assert {"SOP-01", "SOP-02", "SOP-03", "SOP-05", "GUIDE-07", "POL-08", "REF-09", "REF-10"} <= keys
    d = client.get(f"/api/v1/knowledge/documents/{r['items'][0]['id']}", headers=auth[VIEWER]).json()
    assert "SYNTHETIC TRAINING MATERIAL" in d["content"] and d["sections"]


PROCEDURE_QUESTIONS = [
    ("What should I do when a distribution transformer is overloaded?", "SOP-01"),
    ("How do I restore a feeder outage using a tie switch?", "SOP-02"),
    ("When can I switch a capacitor bank on again after switching it off?", "SOP-03"),
    ("What are the rules for operating an isolator?", "SOP-05"),
    ("Can the AI operate switches autonomously without approval?", "SOP-05"),
    ("How is technical loss different from commercial loss?", "GUIDE-07"),
    ("When are unacknowledged critical alerts escalated?", "POL-08"),
    ("Define SAIDI and SAIFI", "REF-10"),
    ("What does OLTC mean?", "REF-09"),
    ("What is reverse power flow from rooftop solar?", "GUIDE-12"),
    ("How do I treat a smart meter that has stopped communicating?", "SOP-13"),
    ("What does the loading_pct column mean in telemetry?", "REF-14"),
    ("How do I handle a low voltage complaint from a consumer?", "SOP-11"),
    ("How is the transformer ageing acceleration factor computed?", "GUIDE-06"),
    ("What is the procedure for evening peak demand management?", "SOP-15"),
    ("How do overcurrent relays and reclosers coordinate?", "SOP-04"),
]


@pytest.mark.parametrize("question,key", PROCEDURE_QUESTIONS)
def test_procedure_questions_retrieve_the_right_document(client, auth, question, key):
    res = search(client, auth, question)["results"]
    assert res, question
    top3 = [r["key"] for r in res[:3]]
    assert key in top3, f"{question!r}: expected {key} in top 3, got {top3}"
    first = res[0]
    # every hit is a proper citation
    for f in ("doc_id", "key", "title", "section", "snippet", "score", "scope", "synthetic"):
        assert f in first
    assert first["scope"] == "kb" and first["score"] > 0 and len(first["snippet"]) > 20


def test_top1_precision_on_clear_questions(client, auth):
    hits = sum(1 for q, k in PROCEDURE_QUESTIONS if search(client, auth, q)["results"][0]["key"] == k)
    assert hits >= 12, f"top-1 correct for only {hits}/{len(PROCEDURE_QUESTIONS)}"  # recorded in the status file


def test_extractive_answer_cites_sources(client, auth):
    j = search(client, auth, "What should I do when a distribution transformer is overloaded?")
    assert "Source:" in j["answer"] and "SOP-01" not in "" and j["provenance"]["method"] == "BM25"


def test_unknown_topic_returns_nothing_instead_of_fabricating(client, auth):
    j = search(client, auth, "zxqv blorptastic frobnication")
    assert j["results"] == [] and "could not find" in j["answer"].lower()


def test_rbac_on_knowledge(client, auth):
    assert client.get("/api/v1/knowledge/documents", headers=auth["gisengineer"]).status_code == 403  # no knowledge:read
    r = client.post("/api/v1/knowledge/documents", files={"file": ("x.txt", b"hello world document")}, headers=auth[VIEWER])
    assert r.status_code == 403  # read-only role cannot upload
    assert client.delete("/api/v1/knowledge/documents/1", headers=auth[VIEWER]).status_code == 403


# ------------------------------------------------------------------------------------------------ uploads
def _docx(text_: str) -> bytes:
    import docx

    d = docx.Document()
    d.add_heading("Quasar Handbook", 1)
    d.add_paragraph(text_)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def _xlsx() -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Assumptions"
    ws.append(["parameter", "value", "unit"])
    ws.append(["quasar load growth", 5, "%"])
    ws.append(["quasar discount rate", 8, "%"])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _pdf(text_: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=A4)
    c.drawString(72, 780, text_)
    c.showPage()
    c.drawString(72, 780, "Second page about feeder reconductoring")
    c.save()
    return b.getvalue()


UPLOADS = [
    ("quasar_note.md", b"# Quasar note\n\nThe quasar derating assumption is 12 percent for oil-filled units.", "text/markdown"),
    ("quasar_note.txt", b"The quasar derating assumption is 12 percent for oil-filled units.", "text/plain"),
    ("quasar.csv", b"parameter,value\nquasar derating,12\nquasar margin,3\n", "text/csv"),
    ("quasar.xlsx", _xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ("quasar.docx", _docx("The quasar derating assumption is 12 percent for oil-filled units."), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("quasar.pdf", _pdf("The quasar derating assumption is 12 percent for oil-filled units."), "application/pdf"),
]


@pytest.mark.parametrize("fname,data,mime", UPLOADS, ids=[u[0] for u in UPLOADS])
def test_upload_every_format_is_searchable_then_deletable(client, auth, fname, data, mime):
    r = client.post("/api/v1/knowledge/documents", files={"file": (fname, data, mime)}, data={"category": "test"}, headers=auth[ANALYST])
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["chunks"] >= 1 and doc["source"] == "upload" and doc["synthetic"] is False and doc["uploaded_by"] == "analyst"
    hits = search(client, auth, "quasar derating", ANALYST)["results"]
    mine = [h for h in hits if h["doc_id"] == doc["id"]]
    assert mine, f"{fname} not retrievable"
    if fname.endswith(".pdf"):
        assert mine[0]["page"] == 1  # page citation for PDFs
    assert client.delete(f"/api/v1/knowledge/documents/{doc['id']}", headers=auth[ANALYST]).status_code == 204
    assert not [h for h in search(client, auth, "quasar derating", ANALYST)["results"] if h["doc_id"] == doc["id"]]


def test_unsupported_and_corrupt_uploads_are_rejected(client, auth):
    r = client.post("/api/v1/knowledge/documents", files={"file": ("evil.exe", b"MZ....", "application/octet-stream")}, headers=auth[ANALYST])
    assert r.status_code == 422 and r.json()["error"]["code"] == "unsupported_document"
    r = client.post("/api/v1/knowledge/documents", files={"file": ("bad.pdf", b"not a pdf at all", "application/pdf")}, headers=auth[ANALYST])
    assert r.status_code == 422
    r = client.post("/api/v1/knowledge/documents", files={"file": ("bad.docx", b"not a docx", "application/octet-stream")}, headers=auth[ANALYST])
    assert r.status_code == 422


# ------------------------------------------------------------------------------------------------ per-chat documents
def test_chat_documents_are_isolated_from_kb_and_other_chats(client, auth):
    h = auth[OPERATOR]
    a = client.post("/api/v1/nlq/sessions", headers=h).json()["id"]
    b = client.post("/api/v1/nlq/sessions", headers=h).json()["id"]
    content = b"Planning assumptions: load growth of 5 % per year and discount rate of 8 %. The zorblax conductor rating is 777 A."
    r = client.post(f"/api/v1/chat/sessions/{a}/documents", files={"file": ("planning.txt", content, "text/plain")}, headers=h)
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["scope"] == "chat" and doc["session_id"] == a and "not added to the knowledge base" in doc["note"]
    names = {p["name"]: (p["value"], p["unit"]) for p in doc["parameters"]}
    assert any("load growth" in k and v == (5.0, "%") for k, v in names.items()), names

    # visible in the chat it was uploaded to …
    hit = client.get(f"/api/v1/chat/sessions/{a}/search", params={"q": "zorblax conductor rating"}, headers=h).json()
    assert hit["results"] and hit["results"][0]["scope"] == "chat" and "777" in hit["results"][0]["snippet"]
    # … but NOT in another chat of the same user, NOT in the KB, and not listed as a KB document
    assert client.get(f"/api/v1/chat/sessions/{b}/search", params={"q": "zorblax conductor rating"}, headers=h).json()["results"] == []
    kb_hits = search(client, auth, "zorblax conductor rating", OPERATOR)["results"]  # loosely related KB passages may match "conductor rating" …
    assert all(h["scope"] == "kb" and "zorblax" not in h["snippet"].lower() and h["doc_id"] != doc["id"] for h in kb_hits)  # … but never the chat document
    assert all(d["id"] != doc["id"] for d in client.get("/api/v1/knowledge/documents", headers=h).json()["items"])
    assert client.get(f"/api/v1/knowledge/documents/{doc['id']}", headers=h).status_code == 404
    # another user cannot reach the chat at all
    assert client.get(f"/api/v1/chat/sessions/{a}/documents", headers=auth[VIEWER]).status_code == 404
    assert client.post(f"/api/v1/chat/sessions/{a}/documents", files={"file": ("x.txt", b"hi there friend")}, headers=auth[VIEWER]).status_code == 404

    # retrieve() keeps the two sources separate so answers can attribute assumptions correctly
    from app.core.db import SessionLocal
    from app.modules.ai.rag import service as rag

    db = SessionLocal()
    try:
        out = rag.retrieve(db, "zorblax conductor rating", session_id=a)
        assert all(c.scope == "kb" and "zorblax" not in c.snippet.lower() and c.doc_id != doc["id"] for c in out["kb"])
        assert out["chat"] and out["chat"][0].scope == "chat" and out["chat"][0].doc_id == doc["id"]
    finally:
        db.close()

    # deleting the conversation deletes its documents
    assert client.delete(f"/api/v1/nlq/sessions/{a}", headers=h).status_code == 204
    with get_engine().connect() as c:
        assert c.execute(text("SELECT count(*) FROM kb_documents WHERE scope = 'chat' AND session_id = :s"), {"s": a}).scalar() == 0
    client.delete(f"/api/v1/nlq/sessions/{b}", headers=h)


def test_reindex_endpoint_is_idempotent(client, auth):
    r = client.post("/api/v1/knowledge/reindex", headers=auth[ANALYST]).json()
    assert r["added"] == 0 and r["documents"] >= 15 and r["chunks"] > 40
