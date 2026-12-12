"""Reports module tables (docs/03 reserves `saved_reports`, `report_runs`; `report_schedules` added by REPORTS).

* ``report_runs``      one row per generated file (who/when/params/format/size/checksum + path of the stored file)
* ``saved_reports``    named parameter sets ("Monthly feeder review for Zone 1") that a user can re-run in one click
* ``report_schedules`` recurring generation (daily/weekly/monthly, relative range) executed by the scheduler thread
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Boolean, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TZDateTime, utcnow


class ReportRun(Base):
    __tablename__ = "report_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    report_id: Mapped[str] = mapped_column(String(48), index=True)
    title: Mapped[Optional[str]] = mapped_column(String(200))
    fmt: Mapped[str] = mapped_column(String(8))  # pdf|xlsx|csv|zip
    params: Mapped[Optional[Any]] = mapped_column(JSONType)  # the request as submitted
    resolved: Mapped[Optional[Any]] = mapped_column(JSONType)  # resolved window + scope actually used
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)  # queued|running|done|failed
    error: Mapped[Optional[str]] = mapped_column(Text)
    file_name: Mapped[Optional[str]] = mapped_column(String(200))
    file_path: Mapped[Optional[str]] = mapped_column(String(500))
    media_type: Mapped[Optional[str]] = mapped_column(String(100))
    size_bytes: Mapped[Optional[int]] = mapped_column(Integer)
    checksum: Mapped[Optional[str]] = mapped_column(String(80))  # sha256:<hex> of the stored bytes
    row_counts: Mapped[Optional[Any]] = mapped_column(JSONType)  # {table title: rows}
    window_from: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    window_to: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    duration_ms: Mapped[Optional[float]] = mapped_column(Float)
    requested_by: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    schedule_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)


class SavedReport(Base):
    __tablename__ = "saved_reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    report_id: Mapped[str] = mapped_column(String(48), index=True)
    params: Mapped[Optional[Any]] = mapped_column(JSONType)
    fmt: Mapped[str] = mapped_column(String(8), default="pdf")
    shared: Mapped[bool] = mapped_column(Boolean, default=False)  # visible to every user who may generate reports
    owner: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)


class ReportSchedule(Base):
    __tablename__ = "report_schedules"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    report_id: Mapped[str] = mapped_column(String(48), index=True)
    params: Mapped[Optional[Any]] = mapped_column(JSONType)  # `range` here is RELATIVE (e.g. 7d) and re-anchored at every run
    fmt: Mapped[str] = mapped_column(String(8), default="pdf")
    frequency: Mapped[str] = mapped_column(String(10), default="daily")  # hourly|daily|weekly|monthly
    hour: Mapped[int] = mapped_column(Integer, default=6)  # local (IST) time of day
    minute: Mapped[int] = mapped_column(Integer, default=0)
    weekday: Mapped[Optional[int]] = mapped_column(Integer)  # 0=Mon … 6=Sun (weekly)
    day_of_month: Mapped[Optional[int]] = mapped_column(Integer)  # 1..28 (monthly)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    recipients: Mapped[Optional[Any]] = mapped_column(JSONType)  # usernames notified when a run completes (owner always is)
    owner: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime)
    next_run_at: Mapped[Optional[datetime]] = mapped_column(TZDateTime, index=True)
    last_run_id: Mapped[Optional[str]] = mapped_column(String(32))
    last_status: Mapped[Optional[str]] = mapped_column(String(12))
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TZDateTime, default=utcnow, onupdate=utcnow)
