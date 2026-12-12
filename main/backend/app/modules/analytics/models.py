"""ANALYTICS tables (docs/03 §4): one generic result cache so heavy analytics (forecast, overload screening, anomalies,
health ranking, loss analysis) are computed on a schedule and served instantly, with a visible `computed_at`."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class AnalyticsResult(Base):
    """Latest computed result per (kind, scope_key, params_hash). `payload` is the JSON the API serves."""

    __tablename__ = "analytics_results"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(48), index=True)         # overloads | health | anomalies:voltage | forecast:network | losses:summary …
    scope_key: Mapped[str] = mapped_column(String(96), default="all")  # asset id / 'network' / 'zone:Z1' / 'all'
    params_hash: Mapped[str] = mapped_column(String(32), default="")
    payload: Mapped[Optional[Any]] = mapped_column(JSONType)
    status: Mapped[str] = mapped_column(String(12), default="ok")      # ok | error
    error: Mapped[Optional[str]] = mapped_column(Text)
    history_hours: Mapped[Optional[float]] = mapped_column(Float)      # hours of history the result was computed from
    n_items: Mapped[Optional[int]] = mapped_column(Integer)
    duration_ms: Mapped[Optional[float]] = mapped_column(Float)
    computed_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)

    __table_args__ = (UniqueConstraint("kind", "scope_key", "params_hash", name="uq_analytics_result"), Index("ix_analytics_kind_computed", "kind", "computed_at"))
