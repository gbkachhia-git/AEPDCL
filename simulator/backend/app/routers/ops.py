"""Scenarios, switching and history endpoints."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import models as m
from ..db import get_db
from ..envelopes import iso_sec
from ..history.jobs import Playback, start_job
from ..runtime import runtime as rt
from ..scenarios.catalog import catalog_public
from ..scenarios.engine import ScenarioError
from ..security import Principal, require

router = APIRouter()
playback = Playback(rt)


# ---------------------------------------------------------------------------------------- scenarios
class ScenarioStartIn(BaseModel):
    code: str
    target_asset_id: str | None = None
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    duration_s: float | None = Field(None, ge=1, description="wall-clock seconds; null = until stopped")
    params: dict = Field(default_factory=dict)


class ScenarioStopIn(BaseModel):
    scenario_id: str | None = None
    all: bool = False


@router.get("/scenarios/catalog", tags=["scenarios"])
def scenario_catalog(_: Principal = Depends(require("read"))):
    return catalog_public()


@router.post("/scenarios/start", tags=["scenarios"])
def scenario_start(body: ScenarioStartIn, p: Principal = Depends(require("control"))):
    try:
        return rt.scenario_start(body.code, body.target_asset_id, body.severity, body.duration_s, body.params, p.name)
    except ScenarioError as e:
        raise HTTPException(422, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@router.post("/scenarios/stop", tags=["scenarios"])
def scenario_stop(body: ScenarioStopIn, _: Principal = Depends(require("control"))):
    if not body.all and not body.scenario_id:
        raise HTTPException(422, "provide scenario_id or all=true")
    try:
        return rt.scenario_stop(body.scenario_id, body.all)
    except ScenarioError as e:
        raise HTTPException(404, str(e))


@router.post("/scenarios/{sid}/stop", tags=["scenarios"])
def scenario_stop_id(sid: str, _: Principal = Depends(require("control"))):
    try:
        return rt.scenario_stop(sid)
    except ScenarioError as e:
        raise HTTPException(404, str(e))


@router.post("/scenarios/{sid}/pause", tags=["scenarios"])
def scenario_pause(sid: str, _: Principal = Depends(require("control"))):
    try:
        return rt.scenario_pause(sid)
    except ScenarioError as e:
        raise HTTPException(404, str(e))


@router.post("/scenarios/{sid}/resume", tags=["scenarios"])
def scenario_resume(sid: str, _: Principal = Depends(require("control"))):
    try:
        return rt.scenario_pause(sid, resume=True)
    except ScenarioError as e:
        raise HTTPException(404, str(e))


def _row_public(r: m.ScenarioRun) -> dict:
    return {"scenario_id": r.scenario_id, "code": r.code, "name": r.name, "target_asset_id": r.target_asset_id, "severity": r.severity, "params": r.params,
            "state": r.state, "parent_id": r.parent_id, "started_at": iso_sec(r.started_at.timestamp()), "duration_s": r.duration_s,
            "stopped_at": iso_sec(r.stopped_at.timestamp()) if r.stopped_at else None, "effect_summary": r.effect, "requested_by": r.requested_by}


@router.get("/scenarios", tags=["scenarios"])
def scenarios(state: str = "active", limit: int = Query(100, ge=1, le=1000), db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    if state not in ("active", "all"):
        raise HTTPException(422, "state must be active|all")
    now = time.time()
    if state == "active":
        items = [rt.scen.to_public(i, now) for i in (rt.scen.active() if rt.scen else [])]
        return {"items": items, "total": len(items)}
    live = {i.id: rt.scen.to_public(i, now) for i in (rt.scen.inst.values() if rt.scen else [])}
    rows = db.execute(select(m.ScenarioRun).order_by(m.ScenarioRun.scenario_id.desc()).limit(limit)).scalars().all()
    items = [live.get(r.scenario_id) or _row_public(r) for r in rows]
    return {"items": items, "total": len(items)}


@router.get("/scenarios/{sid}", tags=["scenarios"])
def scenario_get(sid: str, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    inst = rt.scen.get(sid) if rt.scen else None
    if inst:
        out = rt.scen.to_public(inst, time.time())
    else:
        r = db.get(m.ScenarioRun, sid)
        if not r:
            raise HTTPException(404, f"scenario {sid} not found")
        out = _row_public(r)
    t = out.get("target_asset_id")
    metrics = {}
    if t and t in rt.latest:
        v = rt.latest[t]["values"]
        metrics = {k: v[k] for k in ("loading_pct", "v_pu", "p_kw", "q_kvar", "s_kva", "pf", "temp_c", "i_avg_a", "freq_hz", "supply_ok") if k in v}
        metrics["as_of"] = rt.latest[t]["ts"]
    out["target_metrics"] = metrics
    out["live"] = {"frequency_hz": (rt.latest.get(rt.grid.sub_ids[0], {}).get("values", {}).get("freq_hz") if rt.grid and rt.grid.sub_ids else None)}
    return out


# ---------------------------------------------------------------------------------------- switching
class SwitchIn(BaseModel):
    command_id: str | None = None
    asset_id: str
    action: Literal["open", "close"]
    requested_by: str | None = None
    reason: str | None = None
    approval_ref: str | None = None
    dry_run: bool = False


@router.post("/switching/command", tags=["switching"])
def switching_command(body: SwitchIn, p: Principal = Depends(require("control"))):
    if not rt.loaded:
        raise HTTPException(409, "network not generated")
    res = rt.switching.command(body.model_dump(), by=p.name)
    if res["status"] == "executed" and rt.state == "running":
        rt.tick(0.0, kick=True)
    return res


@router.get("/switching/log", tags=["switching"])
def switching_log(limit: int = Query(100, ge=1, le=1000), asset_id: str | None = None, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    stmt = select(m.SwitchingLog)
    if asset_id:
        stmt = stmt.where(m.SwitchingLog.asset_id == asset_id)
    rows = db.execute(stmt.order_by(m.SwitchingLog.ts.desc()).limit(limit)).scalars().all()
    return {"items": [{"command_id": r.command_id, "ts": iso_sec(r.ts.timestamp()), "asset_id": r.asset_id, "action": r.action, "status": r.status,
                       "requested_by": r.requested_by, "reason": r.reason, "approval_ref": r.approval_ref, "dry_run": r.dry_run, "new_state": r.new_state,
                       "result": r.result} for r in rows]}


@router.get("/switching/switches", tags=["switching"])
def switching_switches(feeder_id: str | None = None, substation_id: str | None = None, type: str | None = None, limit: int = Query(500, ge=1, le=2000),
                       offset: int = 0, _: Principal = Depends(require("read"))):
    g = rt.grid
    if not g:
        return {"items": [], "total": 0}
    out = []
    for sid in g.switch_ids:
        t, sub, fdr = g.asset_meta.get(sid, (None, None, None))
        if feeder_id and fdr != feeder_id:
            continue
        if substation_id and sub != substation_id:
            continue
        if type and t != type:
            continue
        meta = rt.sw.get(sid, {})
        out.append({"asset_id": sid, "asset_type": t, "name": g.asset_names.get(sid), "state": meta.get("state", "closed"), "trip": bool(meta.get("trip")),
                    "normally_open": bool(meta.get("normally_open")), "no_load_only": bool(meta.get("no_load_only")), "feeder_id": fdr, "substation_id": sub,
                    "operated_by": meta.get("operated_by"), "reason": meta.get("reason"), "lat": g.asset_pos[sid][0], "lon": g.asset_pos[sid][1]})
    return {"items": out[offset:offset + limit], "total": len(out)}


@router.get("/switching/alternate-paths", tags=["switching"])
def alternate_paths(feeder_id: str, _: Principal = Depends(require("read"))):
    try:
        return {"feeder_id": feeder_id, "paths": rt.switching.alternate_paths(feeder_id)}
    except KeyError:
        raise HTTPException(404, f"feeder {feeder_id} not found")


# ---------------------------------------------------------------------------------------- history
class HistoryGenIn(BaseModel):
    days: Literal[1, 7, 14, 30, 90] = 7
    resolution_min: Literal[5, 10, 15, 30, 60] = 15
    include_meters: Literal["hourly", "daily", "none"] = "hourly"
    seed: int | None = None


class PlaybackIn(BaseModel):
    from_: str | None = Field(None, alias="from")
    to: str | None = None
    speed_minutes_per_minute: float = Field(15.0, gt=0, le=100000)


@router.post("/history/generate", tags=["history"])
def history_generate(body: HistoryGenIn, _: Principal = Depends(require("control"))):
    if not rt.loaded:
        raise HTTPException(409, "network not generated")
    return {"job_id": start_job(rt, body.days, body.resolution_min, body.include_meters, body.seed),
            "note": "simulator is stopped while history regenerates (existing history/events/alarms/outages are replaced)"}


@router.get("/history/jobs/{job_id}", tags=["history"])
def history_job(job_id: str, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    j = db.get(m.HistoryJob, job_id)
    if not j:
        raise HTTPException(404, "job not found")
    state = j.state
    if state == "done" and rt.history_job and rt.history_job.get("job_id") == job_id:
        state = "finalizing"          # the worker has finished but the API process is still reloading the runtime — "done" means usable
    return {"job_id": j.job_id, "state": state, "progress_pct": j.progress_pct, "rows_written": j.rows_written, "params": j.params, "error": j.error,
            "started_at": iso_sec(j.started_at.timestamp()) if j.started_at else None, "finished_at": iso_sec(j.finished_at.timestamp()) if j.finished_at else None}


@router.get("/history/coverage", tags=["history"])
def history_coverage(db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    r = db.execute(text("SELECT min(ts), max(ts), count(*) FROM telemetry_history")).one()
    return {"from": iso_sec(r[0].timestamp()) if r[0] else None, "to": iso_sec(r[1].timestamp()) if r[1] else None, "rows": r[2]}


@router.post("/history/playback", tags=["history"])
def history_playback(body: PlaybackIn, db: Session = Depends(get_db), _: Principal = Depends(require("control"))):
    cov = db.execute(text("SELECT min(ts), max(ts) FROM telemetry_history")).one()
    if cov[0] is None:
        raise HTTPException(409, "no history to play back")
    f = datetime.fromisoformat(body.from_.replace("Z", "+00:00")) if body.from_ else max(cov[0], cov[1] - timedelta(hours=6))
    t = datetime.fromisoformat(body.to.replace("Z", "+00:00")) if body.to else cov[1]
    try:
        return playback.start(f, t, body.speed_minutes_per_minute)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(409, str(e))


@router.post("/history/playback/stop", tags=["history"])
def history_playback_stop(_: Principal = Depends(require("control"))):
    return playback.stop()
