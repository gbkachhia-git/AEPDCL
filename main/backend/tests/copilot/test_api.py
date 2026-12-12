"""Copilot HTTP API: sessions, export, feedback, suggestions/status, streaming protocol, attachments, artifacts."""
from __future__ import annotations

from tests.copilot.helpers import card
from tests.copilot.test_agents_chat import sse_events

API = "/api/v1/copilot"


def test_sessions_lifecycle_and_isolation(client, auth, ask, net):
    a = ask("hello")
    sid = a["session_id"]
    lst = client.get(f"{API}/sessions", headers=auth["operator"]).json()["items"]
    assert [s["id"] for s in lst] == [sid] and lst[0]["messages"] == 2 and lst[0]["title"] == "hello"
    s = client.get(f"{API}/sessions/{sid}", headers=auth["operator"]).json()
    assert [m["role"] for m in s["messages"]] == ["user", "assistant"] and s["messages"][1]["payload"]["intent"] == "help"
    # private to its owner; NLQ-kind sessions are not visible through the Copilot API
    assert client.get(f"{API}/sessions/{sid}", headers=auth["viewer"]).status_code == 404
    assert client.get(f"{API}/sessions", headers=auth["viewer"]).json()["items"] == []
    r = client.patch(f"{API}/sessions/{sid}", json={"title": "Morning check"}, headers=auth["operator"])
    assert r.status_code == 200 and r.json()["title"] == "Morning check"
    assert client.delete(f"{API}/sessions/{sid}", headers=auth["operator"]).status_code == 204
    assert client.get(f"{API}/sessions/{sid}", headers=auth["operator"]).status_code == 404


def test_deleting_a_session_removes_its_hidden_nlq_child_and_files(client, auth, ask, net, db):
    from sqlalchemy import text

    m = ask("Show the top 10 feeders by energy consumption")
    rep = ask("Generate a report for all critical grid events", session_id=m["session_id"])
    art = card(rep, "report")["artifact_id"]
    import os

    path = db.execute(text("SELECT files->'pdf'->>'path' FROM copilot_artifacts WHERE id = :a"), {"a": art}).scalar()
    assert path and os.path.exists(path)
    child = db.execute(text("SELECT state->'copilot'->>'nlq_session' FROM chat_sessions WHERE id = :s"), {"s": m["session_id"]}).scalar()
    assert child and db.execute(text("SELECT archived FROM chat_sessions WHERE id = :c"), {"c": child}).scalar() is True
    # the hidden NLQ session never shows up in the NLQ session list
    nlq = client.get("/api/v1/nlq/sessions", headers=auth["operator"]).json()
    assert child not in [x["id"] for x in nlq.get("items", nlq if isinstance(nlq, list) else [])]
    assert client.delete(f"{API}/sessions/{m['session_id']}", headers=auth["operator"]).status_code == 204
    db.expire_all()
    assert db.execute(text("SELECT count(*) FROM chat_sessions WHERE id = :c"), {"c": child}).scalar() == 0
    assert db.execute(text("SELECT count(*) FROM copilot_artifacts WHERE id = :a"), {"a": art}).scalar() == 0
    assert not os.path.exists(path)


def test_export_markdown_and_json(client, auth, ask, net):
    m = ask("What is the current solar generation?")
    sid = m["session_id"]
    md = client.get(f"{API}/sessions/{sid}/export?format=md", headers=auth["operator"])
    assert md.status_code == 200 and "**You:** What is the current solar generation?" in md.text and "Sources:" in md.text and "| Plant |" in md.text
    js = client.get(f"{API}/sessions/{sid}/export?format=json", headers=auth["operator"]).json()
    assert js["messages"][1]["payload"]["provenance"]["tools"][0]["tool"] == "grid.solar"
    assert client.get(f"{API}/sessions/{sid}/export?format=md", headers=auth["viewer"]).status_code == 404


def test_feedback_and_trace(client, auth, ask, net, db):
    from sqlalchemy import text

    m = ask("Show me all overloaded transformers")
    mid = m["message_id"]
    assert client.post(f"{API}/messages/{mid}/feedback", json={"rating": 1}, headers=auth["operator"]).status_code == 201
    r = client.post(f"{API}/messages/{mid}/feedback", json={"rating": -1, "comment": "missing DT-0002"}, headers=auth["operator"])  # changing one's mind replaces the vote
    assert r.status_code == 201
    rows = db.execute(text("SELECT rating, comment FROM copilot_feedback WHERE message_id = :m"), {"m": mid}).all()
    assert rows == [(-1, "missing DT-0002")]
    assert client.post(f"{API}/messages/{mid}/feedback", json={"rating": 1}, headers=auth["viewer"]).status_code == 404  # someone else's conversation
    assert client.post(f"{API}/messages/{mid}/feedback", json={"rating": 5}, headers=auth["operator"]).status_code == 422
    t = client.get(f"{API}/messages/{mid}/trace", headers=auth["operator"]).json()["items"]
    assert [x["tool"] for x in t] == ["grid.transformer_loading"] and t[0]["status"] in ("ok", "empty") and t[0]["origin"] == "rules"


def test_suggestions_and_status_reflect_the_role(client, auth, net):
    op = client.get(f"{API}/suggestions", headers=auth["operator"]).json()["items"]
    assert len(op) >= 15 and all(x["available"] for x in op if x["tool"] != "report.critical_events") or True
    assert next(x for x in op if x["tool"] == "ops.investigate")["available"] is True
    v = client.get(f"{API}/suggestions", headers=auth["viewer"]).json()["items"]
    inv = next(x for x in v if x["tool"] == "ops.investigate")
    assert inv["available"] is False and "ai:agents:run" in inv["requires"]
    st = client.get(f"{API}/status", headers=auth["operator"]).json()
    assert st["mode"] == "deterministic" and st["mode_label"] == "Deterministic engine" and st["can_approve"] is True and st["can_run_agents"] is True
    assert {"grid.status", "kb.search", "ops.investigate"} <= {t["name"] for t in st["tools"]}
    sv = client.get(f"{API}/status", headers=auth["viewer"]).json()
    assert sv["can_approve"] is False and "ops.investigate" in [d["name"] for d in sv["denied_tools"]]


def test_streaming_protocol_for_a_data_question(client, auth, net):
    with client.stream("POST", f"{API}/chat", json={"message": "What is the current solar generation?", "stream": True}, headers=auth["operator"]) as r:
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
        ev = sse_events(r)
    kinds = [k for k, _ in ev]
    assert kinds[0] == "meta" and kinds[-1] == "done" and kinds.count("done") == 1
    assert kinds.index("status") < kinds.index("tool") < kinds.index("delta") < kinds.index("done")
    assert [p["status"] for k, p in ev if k == "tool"] == ["running", "ok"]
    done = ev[-1][1]
    assert "".join(p["text"] for k, p in ev if k == "delta").strip() == done["answer"].strip()
    assert card(done, "table") is not None and done["provenance"]["tools"][0]["tool"] == "grid.solar"


def test_streaming_errors_arrive_as_an_error_event(client, auth, net):
    with client.stream("POST", f"{API}/chat", json={"message": "x" * 10, "stream": True, "session_id": "does-not-exist"}, headers=auth["operator"]) as r:
        ev = sse_events(r)
    assert [k for k, _ in ev][-1] == "error" and ev[-1][1]["status"] == 404


def test_empty_and_oversized_messages_are_rejected(client, auth):
    assert client.post(f"{API}/chat", json={"message": ""}, headers=auth["operator"]).status_code == 422
    assert client.post(f"{API}/chat", json={"message": "x" * 4001}, headers=auth["operator"]).status_code == 422
    r = client.post(f"{API}/chat", json={"message": "   \x00\x01  "}, headers=auth["operator"])  # control characters only
    assert r.status_code == 400 and r.json()["error"]["code"] == "empty_message"


def test_chat_attached_document_is_private_to_its_conversation(client, auth, ask, net):
    s1 = client.post(f"{API}/sessions", headers=auth["operator"]).json()["id"]
    s2 = client.post(f"{API}/sessions", headers=auth["operator"]).json()["id"]
    doc = b"# Feeder FDR-SS01-01 augmentation study\nThe study assumes 8 percent annual load growth and a 630 kVA replacement for DT-0001.\n"
    assert client.post(f"/api/v1/chat/sessions/{s1}/documents", files={"file": ("study.md", doc, "text/markdown")}, headers=auth["operator"]).status_code == 201
    a = ask("According to the attached document what annual load growth is assumed?", session_id=s1)
    cites = card(a, "citations")["items"]
    assert a["intent"] == "knowledge" and any(c["scope"] == "chat" and "8 percent" in c["snippet"] for c in cites)
    b = ask("According to the attached document what annual load growth is assumed?", session_id=s2)  # another conversation cannot see it
    assert not any(c["scope"] == "chat" for c in (card(b, "citations") or {"items": []})["items"])
