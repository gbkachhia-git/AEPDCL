"""Outage & fault analytics REST API (all under /api/v1)."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import PageParams, page_response, require
from app.core.errors import unprocessable
from app.core.principal import Principal
from app.modules.alerts import service as asvc
from app.modules.outages import service as svc
from app.modules.telemetry import repository as repo

router = APIRouter(prefix="/outages", tags=["outages"])
CREW = ("unassigned", "dispatched", "on_site", "completed")
KINDS = ("fault", "planned", "interruption")


class OutageCreate(BaseModel):
    asset_id: str = Field(min_length=1, max_length=64)
    kind: str = "fault"
    cause: Optional[str] = Field(None, max_length=1000)
    fault_type: Optional[str] = Field(None, max_length=48)
    started_at: Optional[datetime] = None


class OutagePatch(BaseModel):
    cause: Optional[str] = Field(None, max_length=1000)
    fault_type: Optional[str] = Field(None, max_length=48)
    kind: Optional[str] = None
    crew_status: Optional[str] = None
    crew_note: Optional[str] = Field(None, max_length=2000)
    restoration_note: Optional[str] = Field(None, max_length=2000)


class RestoreBody(BaseModel):
    note: Optional[str] = Field(None, max_length=2000)
    when: Optional[datetime] = None


def _window(db: Session, rng: Optional[str], frm: Optional[datetime], to: Optional[datetime], default: str = "30d"):
    return repo.resolve_range(db, rng, frm, to, default)


# ---- static paths first
@router.get("", summary="List outages (filters, paging)")
def list_outages(state: Optional[str] = Query(None, description="csv: active,partially_restored,restored"), kind: Optional[str] = None, source: Optional[str] = None,
                 feeder_id: Optional[str] = None, substation_id: Optional[str] = None, asset_id: Optional[str] = None, q: Optional[str] = None,
                 range: Optional[str] = Query(None, description="15m|1h|6h|24h|7d|30d|90d (omit for all)"), from_: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None,
                 sort: Optional[str] = None, p: PageParams = Depends(), db: Session = Depends(get_db), user: Principal = Depends(require("outages:read"))):
    frm = to_ = None
    if range or from_:
        frm, to_ = _window(db, range, from_, to)
    items, total = svc.list_outages(db, user, state=state, kind=kind, source=source, feeder_id=feeder_id, substation_id=substation_id, asset_id=asset_id, q=q, frm=frm, to=to_,
                                    sort=sort, offset=p.offset, limit=p.page_size)
    return {**page_response(items, total, p), "data_class": "measured", "source": "outages"}


@router.get("/active", summary="Active outages with affected asset ids (GIS / SLD overlays)")
def active(db: Session = Depends(get_db), user: Principal = Depends(require("outages:read"))):
    return svc.active_overview(db, user)


@router.get("/summary", summary="Headline outage counters for dashboards")
def summary(db: Session = Depends(get_db), user: Principal = Depends(require("outages:read"))):
    return svc.summary(db, user)


@router.get("/reliability", summary="SAIFI / SAIDI / CAIDI / ASAI / MTTR, worst feeders and daily trend")
def reliability(range: Optional[str] = "30d", from_: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, feeder_id: Optional[str] = None,
                substation_id: Optional[str] = None, min_duration_min: float = Query(0.0, ge=0, description="exclude interruptions shorter than this (IEEE-1366 uses 5)"),
                top_n: int = Query(10, ge=1, le=100), db: Session = Depends(get_db), user: Principal = Depends(require("outages:read"))):
    frm, to_ = _window(db, range, from_, to)
    return svc.reliability(db, user, frm, to_, feeder_id=feeder_id, substation_id=substation_id, min_duration_min=min_duration_min, top_n=top_n)


@router.get("/faults", summary="Fault analytics: by type, faulted-feeder ranking, repeat offenders")
def faults(range: Optional[str] = "30d", from_: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, top_n: int = Query(10, ge=1, le=100),
           db: Session = Depends(get_db), user: Principal = Depends(require("outages:read"))):
    frm, to_ = _window(db, range, from_, to)
    return svc.faults(db, user, frm, to_, top_n)


@router.get("/report", summary="Table-ready outage report data (Reports module)")
def report(range: Optional[str] = "30d", from_: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, db: Session = Depends(get_db),
           user: Principal = Depends(require("outages:read"))):
    frm, to_ = _window(db, range, from_, to)
    return svc.report_data(db, user, frm, to_)


@router.post("/evaluate", summary="Re-evaluate restoration of active outages from live telemetry now")
def evaluate(db: Session = Depends(get_db), user: Principal = Depends(require("outages:manage"))):
    return svc.evaluate_active(db)


@router.post("", status_code=201, summary="Register an outage manually (planned shutdown / reported fault)")
def create(body: OutageCreate, db: Session = Depends(get_db), user: Principal = Depends(require("outages:manage"))):
    if body.kind not in KINDS:
        raise unprocessable(f"kind must be one of {KINDS}", "invalid_kind")
    o, created = svc.create_outage(db, root_asset_id=body.asset_id, kind=body.kind, source="manual", cause=body.cause, fault_type=body.fault_type or ("planned" if body.kind == "planned" else "reported"),
                                   started_at=body.started_at, severity="medium" if body.kind == "planned" else "high", actor=user.username)
    return {**svc.outage_out(o), "created": created}


# ---- single outage
@router.get("/{outage_id:int}", summary="Outage detail: affected assets, alert link, restoration options")
def detail(outage_id: int, db: Session = Depends(get_db), user: Principal = Depends(require("outages:read"))):
    return svc.outage_detail(db, user, outage_id)


@router.get("/{outage_id:int}/affected", summary="Affected assets / consumers of an outage")
def affected(outage_id: int, asset_type: Optional[str] = None, restored: Optional[bool] = None, p: PageParams = Depends(), db: Session = Depends(get_db),
             user: Principal = Depends(require("outages:read"))):
    items, total = svc.affected_rows(db, user, outage_id, asset_type=asset_type, restored=restored, offset=p.offset, limit=p.page_size)
    return page_response(items, total, p)


@router.patch("/{outage_id:int}", summary="Update cause / fault type / crew status / notes")
def patch(outage_id: int, body: OutagePatch, db: Session = Depends(get_db), user: Principal = Depends(require("outages:manage"))):
    data = body.model_dump(exclude_none=True)
    if "crew_status" in data and data["crew_status"] not in CREW:
        raise unprocessable(f"crew_status must be one of {CREW}", "invalid_crew_status")
    if "kind" in data and data["kind"] not in KINDS:
        raise unprocessable(f"kind must be one of {KINDS}", "invalid_kind")
    if not data:
        raise unprocessable("No fields supplied", "no_changes")
    return svc.update_outage(db, user, outage_id, data)


@router.post("/{outage_id:int}/restore", summary="Record restoration manually")
def restore(outage_id: int, body: RestoreBody = RestoreBody(), db: Session = Depends(get_db), user: Principal = Depends(require("outages:manage"))):
    return svc.restore_manual(db, user, outage_id, body.note, body.when)
