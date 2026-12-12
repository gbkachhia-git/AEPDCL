"""Chat sessions / messages (shared by NLQ and the future Copilot).

A session is private to its owner (admins can read via the audit trail, not through this API). `state` holds the structured
context that makes follow-up questions work (for NLQ: the previous QueryState and the ids of the previous result)."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.errors import not_found
from app.core.principal import Principal
from app.modules.ai.models import ChatMessage, ChatSession, KbDocument


def create_session(db: Session, user: Principal, kind: str = "nlq", title: str | None = None) -> ChatSession:
    s = ChatSession(id=uuid.uuid4().hex, user_id=user.id, username=user.username, kind=kind, title=(title or "New conversation")[:200], state={})
    db.add(s)
    db.flush()
    return s


def get_session(db: Session, user: Principal, session_id: str, kind: str | None = None) -> ChatSession:
    s = db.get(ChatSession, session_id)
    if s is None or s.user_id != user.id or (kind and s.kind != kind):
        raise not_found("Conversation not found", "session_not_found")
    return s


def get_or_create(db: Session, user: Principal, session_id: str | None, kind: str = "nlq", title: str | None = None) -> ChatSession:
    if session_id:
        return get_session(db, user, session_id, kind)
    return create_session(db, user, kind, title)


def list_sessions(db: Session, user: Principal, kind: str = "nlq", limit: int = 50) -> list[dict[str, Any]]:
    q = (select(ChatSession, func.count(ChatMessage.id)).outerjoin(ChatMessage, ChatMessage.session_id == ChatSession.id)
         .where(ChatSession.user_id == user.id, ChatSession.kind == kind, ChatSession.archived.is_(False))
         .group_by(ChatSession.id).order_by(ChatSession.updated_at.desc()).limit(limit))
    return [{"id": s.id, "title": s.title, "kind": s.kind, "created_at": s.created_at, "updated_at": s.updated_at, "messages": n} for s, n in db.execute(q).all()]


def add_message(db: Session, session_id: str, role: str, content: str | None, payload: dict[str, Any] | None = None) -> ChatMessage:
    m = ChatMessage(session_id=session_id, role=role, content=content, payload=payload)
    db.add(m)
    db.flush()
    return m


def messages(db: Session, session_id: str, limit: int = 200) -> list[ChatMessage]:
    return list(db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id).order_by(ChatMessage.id).limit(limit)))


def rename(db: Session, s: ChatSession, title: str) -> ChatSession:
    s.title = title[:200]
    return s


def delete_session(db: Session, s: ChatSession) -> None:
    """Deletes the conversation, its messages and any documents uploaded to it (chat-scoped docs never outlive the chat)."""
    db.execute(delete(KbDocument).where(KbDocument.scope == "chat", KbDocument.session_id == s.id))
    db.delete(s)
    db.flush()
