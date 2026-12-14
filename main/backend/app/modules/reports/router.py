"""Reports API (M12). All under /api/v1.

  GET    /reports/catalog                 reports:read      the 12 reports with parameter schemas
  POST   /reports/preview                 reports:read      the data a report would contain (tables + chart series) as JSON
  POST   /reports/generate                reports:generate  file download (sync) or 202 + run (async=true)
  GET    /reports/runs                    reports:read      history (own; everyone's with audit:read)
  GET    /reports/runs/{run_id}           reports:read
  GET    /reports/runs/{run_id}/download  reports:read      re-download the stored file (checksum verified)
  DELETE /reports/runs/{run_id}           reports:generate  (owner or audit:read)
  GET/POST/PUT/DELETE /reports/saved      saved parameter sets ("saved_reports")
  GET/POST/PUT/DELETE /reports/schedules  recurring runs; POST /reports/schedules/{id}/run  run now
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import PageParams, page_response, require
from app.core.errors import forbidden, not_found
from app.core.principal import Principal
from app.modules.reports import service as svc
from app.modules.reports.models import ReportSchedule, SavedReport

router = APIRouter(tags=["reports"])
_read = require("reports:read")
_gen = require("reports:generate")
Fmt = Literal["pdf", "xlsx", "csv", "zip"]


class ParamsIn(BaseModel):
    """`params`: {range: 15m|1h|6h|12h|24h|7d|30d|90d|custom, from, to, scope_type: network|region|zone|circle|division|subdivision|substation|feeder|asset, scope_id, options:{…per report…}}"""
    report_id: str
    params: dict[str, Any] = Field(default_factory=dict)


class GenerateIn(ParamsIn):
    model_config = ConfigDict(populate_by_name=True)
    format: Fmt = "pdf"
    run_async: bool = Field(False, alias="async")


@router.get("/reports/catalog")
def reports_catalog(user: Principal = Depends(_read)):
    return {"items": svc.catalog(), "formats": list(svc.FORMATS), "disclaimer": "Reports are computed from the platform database at request time; every table and chart carries its data class (measured / calculated / forecast / ai_inferred / simulator)."}


@router.post("/reports/preview")
def reports_preview(body: ParamsIn, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return svc.preview(db, user, body.report_id, body.params)


@router.post("/reports/generate")
def reports_generate(body: GenerateIn, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    if body.run_async:
        run = svc.submit_async(db, user, body.report_id, body.params, body.format)
        return Response(content=_json(svc.run_out(run)), media_type="application/json", status_code=202)
    run = svc.generate_sync(db, user, body.report_id, body.params, body.format)
    if run.status != "done":
        from app.core.errors import ApiError

        raise ApiError(500, "report_failed", run.error or "report generation failed", {"run_id": run.run_id})
    data = svc.read_file(run)
    return Response(content=data, media_type=run.media_type or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{run.file_name}"', "X-Report-Run-Id": run.run_id, "X-Report-Checksum": run.checksum or "",
                             "Access-Control-Expose-Headers": "Content-Disposition, X-Report-Run-Id, X-Report-Checksum"})


def _json(o: Any) -> bytes:
    import json

    return json.dumps(o, default=lambda v: v.isoformat() if hasattr(v, "isoformat") else str(v)).encode()


@router.get("/reports/runs")
def reports_runs(report_id: Optional[str] = None, status: Optional[str] = None, p: PageParams = Depends(), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    rows, total = svc.list_runs(db, user, report_id=report_id, status=status, limit=p.page_size, offset=p.offset)
    return page_response([svc.run_out(r) for r in rows], total, p)


@router.get("/reports/runs/{run_id}")
def reports_run(run_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return svc.run_out(svc.get_run(db, user, run_id))


@router.get("/reports/runs/{run_id}/download")
def reports_download(run_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    run = svc.get_run(db, user, run_id)
    data = svc.read_file(run)
    audit.record(db, user, "report.download", "report_run", run.run_id, detail={"file": run.file_name, "size": run.size_bytes})
    db.commit()
    return Response(content=data, media_type=run.media_type or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{run.file_name}"', "X-Report-Run-Id": run.run_id, "X-Report-Checksum": run.checksum or "",
                             "Access-Control-Expose-Headers": "Content-Disposition, X-Report-Run-Id, X-Report-Checksum"})


@router.delete("/reports/runs/{run_id}", status_code=204)
def reports_run_delete(run_id: str, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    svc.delete_run(db, user, svc.get_run(db, user, run_id))
    return Response(status_code=204)


# ------------------------------------------------------------------------------------------------ saved parameter sets
class SavedIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    report_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    format: Fmt = "pdf"
    shared: bool = False


def _saved_out(s: SavedReport) -> dict[str, Any]:
    return {"id": s.id, "name": s.name, "report_id": s.report_id, "params": s.params, "format": s.fmt, "shared": s.shared, "owner": s.owner, "created_at": s.created_at, "updated_at": s.updated_at}


def _own_saved(db: Session, user: Principal, sid: int) -> SavedReport:
    s = db.get(SavedReport, sid)
    if s is None or (s.user_id != user.id and not svc.can_see_all(user)):
        raise not_found("saved report not found", "saved_not_found")
    return s


@router.get("/reports/saved")
def saved_list(report_id: Optional[str] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    q = select(SavedReport).where(or_(SavedReport.user_id == user.id, SavedReport.shared.is_(True)))
    if report_id:
        q = q.where(SavedReport.report_id == report_id)
    return {"items": [_saved_out(s) for s in db.scalars(q.order_by(SavedReport.name))]}


@router.post("/reports/saved", status_code=201)
def saved_create(body: SavedIn, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    svc.get_def(body.report_id)
    s = SavedReport(name=body.name, report_id=body.report_id, params=svc._clean(body.params), fmt=body.format, shared=body.shared, owner=user.username, user_id=user.id)
    db.add(s)
    db.flush()
    audit.record(db, user, "report.saved.create", "saved_report", s.id, after=_saved_out(s))
    db.commit()
    return _saved_out(s)


@router.put("/reports/saved/{sid}")
def saved_update(sid: int, body: SavedIn, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    s = _own_saved(db, user, sid)
    before = _saved_out(s)
    svc.get_def(body.report_id)
    s.name, s.report_id, s.params, s.fmt, s.shared = body.name, body.report_id, svc._clean(body.params), body.format, body.shared
    audit.record(db, user, "report.saved.update", "saved_report", s.id, before=before, after=_saved_out(s))
    db.commit()
    return _saved_out(s)


@router.delete("/reports/saved/{sid}", status_code=204)
def saved_delete(sid: int, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    s = _own_saved(db, user, sid)
    audit.record(db, user, "report.saved.delete", "saved_report", s.id, before=_saved_out(s))
    db.delete(s)
    db.commit()
    return Response(status_code=204)


# ------------------------------------------------------------------------------------------------ schedules
class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    report_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    format: Fmt = "pdf"
    frequency: Literal["hourly", "daily", "weekly", "monthly"] = "daily"
    hour: int = Field(6, ge=0, le=23)
    minute: int = Field(0, ge=0, le=59)
    weekday: Optional[int] = Field(None, ge=0, le=6)
    day_of_month: Optional[int] = Field(None, ge=1, le=28)
    enabled: bool = True
    recipients: list[str] = Field(default_factory=list)


def _own_schedule(db: Session, user: Principal, sid: int) -> ReportSchedule:
    s = db.get(ReportSchedule, sid)
    if s is None or (s.user_id != user.id and not svc.can_see_all(user)):
        raise not_found("schedule not found", "schedule_not_found")
    return s


def _apply(s: ReportSchedule, b: ScheduleIn) -> None:
    s.name, s.report_id, s.params, s.fmt, s.frequency = b.name, b.report_id, svc._clean(b.params), b.format, b.frequency
    s.hour, s.minute, s.weekday, s.day_of_month, s.enabled, s.recipients = b.hour, b.minute, b.weekday, b.day_of_month, b.enabled, b.recipients
    s.next_run_at = svc.next_run_after(b.frequency, b.hour, b.minute, b.weekday, b.day_of_month, datetime.now(timezone.utc)) if b.enabled else None


@router.get("/reports/schedules")
def schedules_list(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    q = select(ReportSchedule)
    if not svc.can_see_all(user):
        q = q.where(ReportSchedule.user_id == user.id)
    return {"items": [svc.schedule_out(s) for s in db.scalars(q.order_by(ReportSchedule.name))]}


@router.post("/reports/schedules", status_code=201)
def schedules_create(body: ScheduleIn, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    svc.validate_schedule({**body.model_dump(), "format": body.format})
    s = ReportSchedule(owner=user.username, user_id=user.id)
    _apply(s, body)
    db.add(s)
    db.flush()
    audit.record(db, user, "report.schedule.create", "report_schedule", s.id, after=svc.schedule_out(s))
    db.commit()
    return svc.schedule_out(s)


@router.put("/reports/schedules/{sid}")
def schedules_update(sid: int, body: ScheduleIn, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    s = _own_schedule(db, user, sid)
    svc.validate_schedule({**body.model_dump(), "format": body.format})
    before = svc.schedule_out(s)
    _apply(s, body)
    audit.record(db, user, "report.schedule.update", "report_schedule", s.id, before=before, after=svc.schedule_out(s))
    db.commit()
    return svc.schedule_out(s)


@router.delete("/reports/schedules/{sid}", status_code=204)
def schedules_delete(sid: int, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    s = _own_schedule(db, user, sid)
    audit.record(db, user, "report.schedule.delete", "report_schedule", s.id, before=svc.schedule_out(s))
    db.delete(s)
    db.commit()
    return Response(status_code=204)


@router.post("/reports/schedules/{sid}/run")
def schedules_run_now(sid: int, user: Principal = Depends(_gen), db: Session = Depends(get_db)):
    s = _own_schedule(db, user, sid)
    run = svc.run_schedule(db, s)
    audit.record(db, user, "report.schedule.run", "report_schedule", s.id, detail={"run_id": run.run_id if run else None})
    db.commit()
    return {"schedule": svc.schedule_out(s), "run": svc.run_out(run) if run else None}
