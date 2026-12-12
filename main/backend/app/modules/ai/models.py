"""AI-CORE tables (docs/03 §4):

kb_documents     knowledge-base documents AND per-chat uploaded documents (scope='kb' | 'chat'; chat docs carry session_id
                 and are NEVER returned by KB queries — RFP "uploaded documents … strictly as context for the specific chat")
kb_chunks        retrievable passages of a document (+ optional embedding vector as JSON)
chat_sessions    conversation containers shared by NLQ and (later) the Copilot (kind = nlq | copilot); `state` = query state
chat_messages    ordered messages (role user|assistant|system|tool) with a structured `payload` (sql, columns, chart …)
nlq_history      one row per executed Text-to-SQL request (audit/analytics: question, sql, status, rows, timing, mode)
llm_calls        audit of every LLM provider call (prompt HASH only, never the prompt text or API keys)
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import BigInteger, Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class KbDocument(Base):
    __tablename__ = "kb_documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    doc_key: Mapped[str] = mapped_column(String(80), index=True)  # stable key e.g. "SOP-01" (seed) or "UP-<n>" (uploads)
    scope: Mapped[str] = mapped_column(String(8), default="kb", index=True)  # kb | chat
    session_id: Mapped[Optional[str]] = mapped_column(String(40), index=True)  # only for scope='chat'
    title: Mapped[str] = mapped_column(String(255))
    filename: Mapped[Optional[str]] = mapped_column(String(255))
    mime: Mapped[Optional[str]] = mapped_column(String(100))
    category: Mapped[Optional[str]] = mapped_column(String(48), index=True)
    source: Mapped[str] = mapped_column(String(12), default="upload")  # seed | upload
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)  # seed material is synthetic training content
    content: Mapped[Optional[str]] = mapped_column(Text)  # full extracted text (viewer)
    n_chunks: Mapped[int] = mapped_column(Integer, default=0)
    n_chars: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    uploaded_by: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_kb_doc_scope_key", "scope", "doc_key"),)


class KbChunk(Base):
    __tablename__ = "kb_chunks"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("kb_documents.id", ondelete="CASCADE"), index=True)
    ord: Mapped[int] = mapped_column(Integer, default=0)
    section: Mapped[Optional[str]] = mapped_column(String(255))
    page: Mapped[Optional[int]] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[Optional[Any]] = mapped_column(JSONType)  # list[float] when the provider supports embeddings


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # uuid4 hex
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(12), default="nlq", index=True)  # nlq | copilot
    title: Mapped[str] = mapped_column(String(200), default="New conversation")
    state: Mapped[Optional[Any]] = mapped_column(JSONType)  # structured query state (follow-up context)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow, index=True)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # user | assistant | system | tool
    content: Mapped[Optional[str]] = mapped_column(Text)
    payload: Mapped[Optional[Any]] = mapped_column(JSONType)  # assistant answers: sql, columns, rows(preview), chart, status, provenance …
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)


class NlqHistory(Base):
    __tablename__ = "nlq_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(40), index=True)
    message_id: Mapped[Optional[int]] = mapped_column(Integer)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    question: Mapped[str] = mapped_column(Text)
    sql: Mapped[Optional[str]] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))  # ok | empty | blocked | error | clarify
    row_count: Mapped[Optional[int]] = mapped_column(Integer)
    exec_ms: Mapped[Optional[float]] = mapped_column(Float)
    mode: Mapped[Optional[str]] = mapped_column(String(16))  # deterministic | llm | llm+fallback
    intent: Mapped[Optional[str]] = mapped_column(String(32))
    error: Mapped[Optional[str]] = mapped_column(Text)


class LlmCall(Base):
    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    provider: Mapped[str] = mapped_column(String(24))
    model: Mapped[Optional[str]] = mapped_column(String(120))
    purpose: Mapped[Optional[str]] = mapped_column(String(48))
    prompt_hash: Mapped[Optional[str]] = mapped_column(String(64))
    latency_ms: Mapped[Optional[float]] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(12))  # ok | error
    error: Mapped[Optional[str]] = mapped_column(Text)
    tokens_in: Mapped[Optional[int]] = mapped_column(BigInteger)
    tokens_out: Mapped[Optional[int]] = mapped_column(BigInteger)
    user_id: Mapped[Optional[int]] = mapped_column(Integer)
