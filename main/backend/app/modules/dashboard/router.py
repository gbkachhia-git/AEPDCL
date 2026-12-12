"""Dashboard API (M1) + asset registry view with live state (M3 UI)."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.deps import PageParams, page_response, require
from app.core.errors import unprocessable
from app.core.principal import Principal
from app.modules.dashboard import assets_view, service
from app.modules.dashboard.common import VIEWS, resolve_window

router = APIRouter(tags=["dashboard"])
_dash = require("dashboard:read")
_assets = require("assets:read")


def _window(db: Session, range: str, frm: datetime | None, to: datetime | None):
    return resolve_window(db, range, frm, to)


@router.get("/dashboard/summary")
def dashboard_summary(range: str = Query("24h", description="15m|1h|6h|12h|24h|7d|30d|90d|custom"), from_: datetime | None = Query(None, alias="from"),
                      to: datetime | None = None, user: Principal = Depends(_dash), db: Session = Depends(get_db)):
    """All KPI figures (infrastructure, live electrical, operational), top-N lists and drill-down descriptors."""
    return service.summary(db, user, _window(db, range, from_, to))


@router.get("/dashboard/timeseries")
def dashboard_timeseries(range: str = "24h", from_: datetime | None = Query(None, alias="from"), to: datetime | None = None,
                         user: Principal = Depends(_dash), db: Session = Depends(get_db)):
    """Chart data: demand/generation, energy by source, loading + voltage distributions, alarms over time."""
    return service.timeseries(db, user, _window(db, range, from_, to))


@router.get("/dashboard/insights")
def dashboard_insights(refresh: bool = False, user: Principal = Depends(_dash), db: Session = Depends(get_db)):
    """AI insights (forecast / anomaly / health / loss analytics), cached; `refresh=true` triggers a background recompute."""
    from app.modules.dashboard import insights

    return insights.get_insights(db, user, refresh=refresh)


@router.get("/dashboard/export")
def dashboard_export(format: str = Query("pdf", pattern="^(pdf|csv|xlsx)$"), range: str = "24h", from_: datetime | None = Query(None, alias="from"),
                     to: datetime | None = None, view: str = "executive", user: Principal = Depends(_dash), db: Session = Depends(get_db)):
    """Downloadable snapshot of the dashboard (real data, same figures as the screen)."""
    from app.modules.dashboard import export, insights

    if view not in VIEWS:
        raise unprocessable(f"view must be one of {list(VIEWS)}", "invalid_view")
    win = _window(db, range, from_, to)
    summ = service.summary(db, user, win)
    ins = insights.get_insights(db, user, refresh=False, wait=False)
    ser = service.timeseries(db, user, win)
    rendered = export.render_snapshot(export.snapshot_spec(summ, ins, ser, user.full_name or user.username, view, tabular=format != "pdf"), format)
    audit.record(db, user, "dashboard.export", "dashboard", view, detail={"format": format, "range": win.key})
    db.commit()
    return Response(rendered.content, media_type=rendered.media_type, headers={"Content-Disposition": f'attachment; filename="{rendered.filename}"'})


# ---------------------------------------------------------------- asset registry with live state
def _filters(type, substation_id, feeder_id, org_unit, status, q, parent, container, health_below, source_system, loading_gt, loading_lt,  # noqa: A002
             voltage_lt, voltage_gt, comm, de_energised, health) -> dict:
    return dict(type=type, substation_id=substation_id, feeder_id=feeder_id, org_unit=org_unit, status=status, q=q, parent=parent, container=container,
                health_below=health_below, source_system=source_system, loading_gt=loading_gt, loading_lt=loading_lt, voltage_lt=voltage_lt,
                voltage_gt=voltage_gt, comm=comm, de_energised=de_energised, health=health)


@router.get("/dashboard/assets")
def assets_with_live(
    type: str | None = Query(None, description="asset_type, comma separated"), substation_id: str | None = None, feeder_id: str | None = None,
    org_unit: str | None = None, status: str | None = None, q: str | None = None, parent: str | None = None, container: str | None = None,
    health_below: float | None = None, source_system: str | None = None, loading_gt: float | None = None, loading_lt: float | None = None,
    voltage_lt: float | None = None, voltage_gt: float | None = None, comm: str | None = Query(None, pattern="^(ok|stale|never)$"),
    de_energised: bool | None = None, health: str | None = Query(None, pattern="^(good|fair|poor|critical|unknown)$"), sort: str = "asset_id",
    p: PageParams = Depends(), user: Principal = Depends(_assets), db: Session = Depends(get_db),
):
    """Asset registry rows + latest telemetry snapshot (`live`), with live-state filters used by dashboard drill-downs."""
    f = _filters(type, substation_id, feeder_id, org_unit, status, q, parent, container, health_below, source_system, loading_gt, loading_lt, voltage_lt, voltage_gt,
                 comm, de_energised, health)
    items, total = assets_view.list_assets(db, user, f, p.offset, p.page_size, sort)
    return page_response(items, total, p)


@router.get("/dashboard/assets/export")
def assets_export(
    type: str | None = None, substation_id: str | None = None, feeder_id: str | None = None, org_unit: str | None = None, status: str | None = None,
    q: str | None = None, parent: str | None = None, container: str | None = None, health_below: float | None = None, source_system: str | None = None,
    loading_gt: float | None = None, loading_lt: float | None = None, voltage_lt: float | None = None, voltage_gt: float | None = None,
    comm: str | None = Query(None, pattern="^(ok|stale|never)$"), de_energised: bool | None = None,
    health: str | None = Query(None, pattern="^(good|fair|poor|critical|unknown)$"), sort: str = "asset_id",
    user: Principal = Depends(_assets), db: Session = Depends(get_db),
):
    f = _filters(type, substation_id, feeder_id, org_unit, status, q, parent, container, health_below, source_system, loading_gt, loading_lt, voltage_lt, voltage_gt,
                 comm, de_energised, health)
    audit.record(db, user, "assets.export", "asset", "csv", detail={"filters": {k: v for k, v in f.items() if v is not None}})
    db.commit()
    return StreamingResponse(assets_view.export_csv(db, user, f, sort), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="assets.csv"'})
