"""Copilot tables (docs/03 §4). Conversations themselves live in AI-CORE's `chat_sessions` (kind='copilot') / `chat_messages`.

copilot_feedback     thumbs up/down (+ comment) on an assistant message
copilot_tool_calls   trace of every whitelisted tool call made while answering (also written to the audit log)
copilot_artifacts    files produced in a chat (e.g. the Critical Grid Events report: pdf/xlsx/csv) — stored under REPORTS_DIR/copilot
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Float, Index, Integer, SmallInteger, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class CopilotFeedback(Base):
    __tablename__ = "copilot_feedback"
    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(Integer, index=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(40), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    rating: Mapped[int] = mapped_column(SmallInteger)  # +1 | -1
    comment: Mapped[Optional[str]] = mapped_column(Text)
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)


class CopilotToolCall(Base):
    __tablename__ = "copilot_tool_calls"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(40), index=True)
    message_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    tool: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # read | analyse | propose
    args: Mapped[Optional[Any]] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(10))  # ok | empty | error | denied
    duration_ms: Mapped[Optional[float]] = mapped_column(Float)
    summary: Mapped[Optional[str]] = mapped_column(String(400))
    origin: Mapped[str] = mapped_column(String(12), default="rules")  # rules | llm
    ts: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)


class CopilotArtifact(Base):
    __tablename__ = "copilot_artifacts"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(40), index=True)
    message_id: Mapped[Optional[int]] = mapped_column(Integer)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    files: Mapped[Optional[Any]] = mapped_column(JSONType)  # {format: {path, size, sha256, media_type, filename}}
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)

    __table_args__ = (Index("ix_copilot_artifacts_session", "session_id", "created_at"),)
