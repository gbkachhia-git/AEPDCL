"""Outage detection, restoration tracking and reliability analytics.

Time bases: `started_at`/`restored_at` use telemetry (simulator) time so durations stay correct when the simulator runs faster than
real time; `detected_at` and manual operations use platform wall-clock time.

Reliability indices (IEEE-1366 style, per period [from, to], N = consumers served in scope):
    customers interrupted  CI  = Σ consumers behind every affected transformer row
    customer-minutes lost  CML = Σ consumers × minutes without supply (clipped to the period; ongoing outages run to "now")
    SAIFI = CI / N          SAIDI = CML / N          CAIDI = CML / CI (= SAIDI / SAIFI)
    ASAI  = 1 − CML / (N × period minutes)          MTTR = mean duration of outages restored in the period
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.bus import bus
from app.core.deps import scope_unit_ids
from app.core.errors import conflict, not_found, unprocessable
from app.core.principal import Principal
from app.core.ws_hub import hub
from app.models.assets import Asset, Consumer
from app.models.base import utcnow
from app.models.telemetry import TelemetryLatest
from app.modules.alerts import service as asvc
from app.modules.alerts.models import Alert
from app.modules.assets import connectivity as conn
from app.modules.outages.models import Outage, OutageAffected
from app.modules.telemetry import repository as repo

log = logging.getLogger("discom.outages")

OUTAGE_ALERT_CATEGORIES = {
    "feeder_outage": ("feeder_interruption", "Feeder interruption detected: supply lost at the feeder head end"),
    "supply_loss": ("supply_loss", "Supply loss detected at the distribution transformer"),
    "transformer_failure": ("transformer_failure", "Transformer failure suspected: HV side live, LV side dead"),
}
ROW_TYPES = {"feeder", "distribution_transformer", "switch", "circuit_breaker", "isolator", "solar_pv", "wind", "bess", "other_der", "capacitor_bank", "lt_feeder"}
iso, as_utc = asvc.iso, asvc.as_utc


def _minutes(a: datetime, b: datetime) -> float:
    return max(0.0, (b - a).total_seconds() / 60.0)


def _restore_threshold(db: Session) -> float:
    from app.modules.alerts.models import AlertRule

    p = db.scalar(select(AlertRule.params).where(AlertRule.code == "DT_SUPPLY"))
    return float((p or {}).get("restore_v_pu", 0.8))


def _is_live(tl: TelemetryLatest | None, now: datetime, stale_after: float, restore_v: float) -> bool:
    if tl is None or (now - as_utc(tl.last_seen_at)).total_seconds() > stale_after or tl.supply_ok is False:
        return False
    return tl.supply_ok is True or (tl.v_pu is not None and tl.v_pu >= restore_v)


# ------------------------------------------------------------------ serialisation
def outage_out(o: Outage, anchor: datetime | None = None, affected_ids: list[str] | None = None) -> dict[str, Any]:
    end = as_utc(o.restored_at) or anchor or utcnow()
    d = {
        "id": o.id, "outage_no": f"OUT-{o.id:06d}", "kind": o.kind, "state": o.state, "active": o.state != "restored", "source": o.source, "severity": o.severity,
        "asset": {"asset_id": o.root_asset_id, "asset_type": o.root_asset_type, "name": o.root_asset_name}, "root_asset_id": o.root_asset_id, "root_asset_type": o.root_asset_type,
        "root_asset_name": o.root_asset_name, "feeder_id": o.feeder_id, "substation_id": o.substation_id, "org_unit_id": o.org_unit_id, "cause": o.cause, "fault_type": o.fault_type,
        "started_at": iso(o.started_at), "detected_at": iso(o.detected_at), "restored_at": iso(o.restored_at),
        "duration_min": round(o.duration_min if o.duration_min is not None else _minutes(as_utc(o.started_at), end), 1),
        "customers_affected": o.customers_affected, "dt_count": o.dt_count, "meter_count": o.meter_count, "lost_load_kw": o.lost_load_kw,
        "crew_status": o.crew_status, "crew_note": o.crew_note, "restoration_method": o.restoration_method, "restoration_note": o.restoration_note,
        "alert_id": o.alert_id, "external_ref": o.external_ref, "data_class": "measured" if o.source == "telemetry" else "simulator" if o.source in ("SCADA", "OMS") else "measured",
        "links": {"asset": f"/assets/{o.root_asset_id}", "gis": f"/gis?outage={o.id}", "sld": f"/sld?asset={o.root_asset_id}"},
    }
    if affected_ids is not None:
        d["affected_asset_ids"] = affected_ids
    return d


# ------------------------------------------------------------------ affected computation
def affected_breakdown(db: Session, root_id: str) -> dict[str, Any]:
    """Downstream assets (respecting open switches/ties) and the consumers behind each distribution transformer."""
    t = conn.traverse(db, root_id, "down")
    nodes = t["nodes"]
    dts = [n["asset_id"] for n in nodes if n["asset_type"] == "distribution_transformer"]
    per_dt: dict[str, int] = {}
    if dts:
        per_dt = dict(db.execute(select(Consumer.dt_id, func.count()).where(Consumer.dt_id.in_(dts)).group_by(Consumer.dt_id)).all())
    meters = sum(1 for n in nodes if n["asset_type"] == "smart_meter")
    rows = [{"asset_id": n["asset_id"], "asset_type": n["asset_type"], "name": n["name"], "consumers": per_dt.get(n["asset_id"], 0) if n["asset_type"] == "distribution_transformer" else 0}
            for n in nodes if n["asset_type"] in ROW_TYPES]
    return {"rows": rows, "customers": sum(per_dt.values()), "dt_count": len(dts), "meters": meters, "boundary": t.get("boundary", [])}


def _last_load(db: Session, asset_id: str, before: datetime) -> float | None:
    from app.models.telemetry import Telemetry

    return db.scalar(select(Telemetry.p_kw).where(Telemetry.asset_id == asset_id, Telemetry.ts < before, Telemetry.p_kw > 0).order_by(Telemetry.ts.desc()).limit(1))


def active_outage(db: Session, root_id: str) -> Outage | None:
    return db.scalar(select(Outage).where(Outage.root_asset_id == root_id, Outage.state != "restored").order_by(Outage.id.desc()).limit(1))


# ------------------------------------------------------------------ create / restore
def _publish(db: Session, kind: str, o: Outage) -> None:
    d = outage_out(o)
    hub.publish("events", {"type": "event", "event": {"kind": kind, "outage": d, "ts": iso(utcnow())}, "_ancestors": asvc.ancestors(db, o.org_unit_id)})
    if kind == "outage_started":
        bus.publish("outage.started", d)
    elif kind == "outage_restored":
        bus.publish("outage.restored", d)


def create_outage(db: Session, *, root_asset_id: str, kind: str = "fault", source: str = "telemetry", cause: str | None = None, fault_type: str | None = None,
                  started_at: datetime | None = None, alert_id: int | None = None, severity: str = "high", external_ref: str | None = None, actor: str = "system",
                  now: datetime | None = None, publish: bool = True) -> tuple[Outage, bool]:
    """Create the outage record for `root_asset_id` (idempotent: an active outage for the same root is returned unchanged)."""
    now = now or utcnow()
    existing = active_outage(db, root_asset_id)
    if existing is not None:
        if alert_id and not existing.alert_id:
            existing.alert_id = alert_id
        return existing, False
    ctx = asvc.ASSETS.get(db, root_asset_id)
    if ctx is None:
        raise not_found(f"Unknown asset '{root_asset_id}'", "asset_not_found")
    started = as_utc(started_at) or now
    b = affected_breakdown(db, root_asset_id)
    o = Outage(kind=kind, root_asset_id=root_asset_id, root_asset_type=ctx.asset_type, root_asset_name=ctx.name, feeder_id=ctx.feeder_id or (root_asset_id if ctx.asset_type == "feeder" else None),
               substation_id=ctx.substation_id, org_unit_id=ctx.org_unit_id, state="active", source=source, cause=cause, fault_type=fault_type, severity=severity, started_at=started,
               detected_at=now, customers_affected=b["customers"], dt_count=b["dt_count"], meter_count=b["meters"], lost_load_kw=_last_load(db, root_asset_id, started), alert_id=alert_id,
               external_ref=external_ref, created_by=actor, extra={"boundary": b["boundary"]})
    db.add(o)
    db.flush()
    for r in b["rows"]:
        db.add(OutageAffected(outage_id=o.id, asset_id=r["asset_id"], asset_type=r["asset_type"], name=r["name"], consumers=r["consumers"]))
    # merge outages rooted at assets that are now covered by this (larger) outage — prevents double counting in SAIDI
    covered = {r["asset_id"] for r in b["rows"]} - {root_asset_id}
    if covered:
        for other in db.scalars(select(Outage).where(Outage.id != o.id, Outage.state != "restored", Outage.root_asset_id.in_(covered))):
            other.state, other.restored_at, other.duration_min = "restored", started, 0.0
            other.customers_affected, other.restoration_method = 0, "merged"
            other.restoration_note = f"merged into OUT-{o.id:06d}"
            for ar in db.scalars(select(OutageAffected).where(OutageAffected.outage_id == other.id)):
                ar.restored_at, ar.restored_by = started, "merged"
    audit.record(db, actor, "outage.start", "outage", o.id, after={"root": root_asset_id, "kind": kind, "source": source, "customers": b["customers"], "dts": b["dt_count"], "started_at": iso(started)})
    if publish:
        db.commit()
        _publish(db, "outage_started", o)
    return o, True


def finalize(db: Session, o: Outage, when: datetime, method: str, actor: str = "system", note: str | None = None, publish: bool = True) -> Outage:
    when = as_utc(when)
    started = as_utc(o.started_at)
    if when < started:
        when = started
    o.state, o.restored_at, o.duration_min, o.restoration_method = "restored", when, round(_minutes(started, when), 2), method
    if note:
        o.restoration_note = note
    for r in db.scalars(select(OutageAffected).where(OutageAffected.outage_id == o.id, OutageAffected.restored_at.is_(None))):
        r.restored_at, r.restored_by = when, "source" if method == "source_restored" else "manual" if method == "manual" else "telemetry"
    audit.record(db, actor, "outage.restore", "outage", o.id, after={"restored_at": iso(when), "method": method, "duration_min": o.duration_min})
    if publish:
        db.commit()
        _publish(db, "outage_restored", o)
    return o


def evaluate_active(db: Session, now: datetime | None = None, only_id: int | None = None) -> dict[str, int]:
    """Detect (partial) restoration from live telemetry. Returns counters."""
    now = now or utcnow()
    stale_after = float(ss.get_setting("telemetry.stale_after_s", 120) or 120)
    restore_v = _restore_threshold(db)
    q = select(Outage).where(Outage.state != "restored")
    if only_id:
        q = q.where(Outage.id == only_id)
    restored = partial = 0
    to_publish: list[tuple[str, Outage]] = []
    for o in db.scalars(q):
        rows = db.scalars(select(OutageAffected).where(OutageAffected.outage_id == o.id)).all()
        ids = {r.asset_id for r in rows} | {o.root_asset_id}
        tl = {x.asset_id: x for x in db.scalars(select(TelemetryLatest).where(TelemetryLatest.asset_id.in_(ids)))}
        root_tl = tl.get(o.root_asset_id)
        root_live = _is_live(root_tl, now, stale_after, restore_v)
        if root_live:  # the source came back: whatever is still dead downstream is its own (new) event
            finalize(db, o, as_utc(root_tl.ts), "source_restored", publish=False)
            to_publish.append(("outage_restored", o))
            restored += 1
            continue
        dt_rows = [r for r in rows if r.asset_type == "distribution_transformer"]
        newly = False
        for r in dt_rows:
            if r.restored_at is None and _is_live(tl.get(r.asset_id), now, stale_after, restore_v):
                r.restored_at, r.restored_by = as_utc(tl[r.asset_id].ts), "telemetry"
                newly = True
        if dt_rows and all(r.restored_at for r in dt_rows):
            finalize(db, o, max(as_utc(r.restored_at) for r in dt_rows), "alternate_supply", note="All transformers re-energised while the faulted source is still out (alternate supply)", publish=False)
            to_publish.append(("outage_restored", o))
            restored += 1
        elif newly or any(r.restored_at for r in dt_rows):
            if o.state != "partially_restored":
                o.state = "partially_restored"
                audit.record(db, "system", "outage.partial", "outage", o.id, after={"restored_dts": sum(1 for r in dt_rows if r.restored_at), "total_dts": len(dt_rows)})
                to_publish.append(("outage_updated", o))
                partial += 1
    db.commit()
    for kind, o in to_publish:
        _publish(db, kind, o)
    return {"restored": restored, "partially_restored": partial}


def restore_manual(db: Session, user: Principal, outage_id: int, note: str | None, when: datetime | None = None, method: str = "manual") -> dict:
    o = get_outage(db, user, outage_id)
    if o.state == "restored":
        raise conflict("Outage is already restored", "already_restored")
    finalize(db, o, as_utc(when) or utcnow(), method, actor=user.username, note=note)
    return outage_out(o)


def update_outage(db: Session, user: Principal, outage_id: int, data: dict[str, Any]) -> dict:
    o = get_outage(db, user, outage_id)
    before = {k: getattr(o, k) for k in data}
    for k, v in data.items():
        setattr(o, k, v)
    audit.record(db, user, "outage.update", "outage", o.id, before, data)
    db.commit()
    _publish(db, "outage_updated", o)
    return outage_out(o)


# ------------------------------------------------------------------ bus handlers (own sessions)
def on_alert_raised(topic: str, a: Any) -> None:
    from app.core.db import session_scope

    if not isinstance(a, dict) or a.get("category") not in OUTAGE_ALERT_CATEGORIES or not a.get("condition_active", True):
        return
    ftype, cause = OUTAGE_ALERT_CATEGORIES[a["category"]]
    try:
        with session_scope() as db:
            alert = db.get(Alert, a["id"])
            ev = (alert.evidence or {}) if alert else {}
            started = None
            for k in ("first_ts", "ts"):
                if ev.get(k):
                    try:
                        started = repo.parse_ts(ev[k])
                        break
                    except Exception:  # noqa: BLE001
                        pass
            create_outage(db, root_asset_id=a["asset_id"], kind="fault", source="telemetry", cause=cause, fault_type=ftype, started_at=started, alert_id=a["id"],
                          severity="critical" if a["category"] != "supply_loss" else "high")
    except Exception:  # noqa: BLE001
        log.exception("outage creation from alert %s failed", a.get("id"))


def on_alert_updated(topic: str, a: Any) -> None:
    from app.core.db import session_scope

    if not isinstance(a, dict) or a.get("event") != "alert_cleared" or a.get("category") not in OUTAGE_ALERT_CATEGORIES:
        return
    try:
        with session_scope() as db:
            o = db.scalar(select(Outage).where(Outage.state != "restored", or_(Outage.alert_id == a["id"], Outage.root_asset_id == a["asset_id"])).order_by(Outage.id.desc()).limit(1))
            if o is not None:
                tsv = db.scalar(select(TelemetryLatest.ts).where(TelemetryLatest.asset_id == o.root_asset_id))
                finalize(db, o, as_utc(tsv) or utcnow(), "source_restored")
    except Exception:  # noqa: BLE001
        log.exception("outage restoration from alert %s failed", a.get("id"))


def on_source_event(topic: str, e: Any) -> None:
    from app.core.db import session_scope

    if not isinstance(e, dict) or str(e.get("type")) not in ("outage_started", "outage_restored") or not e.get("asset_id"):
        return
    try:
        with session_scope() as db:
            ts = repo.parse_ts(e["ts"]) if e.get("ts") else None
            if e["type"] == "outage_started":
                src = str(e.get("source") or "SCADA")
                d = e.get("details") or {}
                create_outage(db, root_asset_id=e["asset_id"], kind="fault", source="OMS" if "OMS" in src.upper() else "SCADA", cause=d.get("cause") or e.get("title"), fault_type=d.get("fault_type") or "reported",
                              started_at=ts, external_ref=f"{src}:event:{e.get('event_id')}", severity="critical")
            else:
                o = active_outage(db, e["asset_id"])
                if o is not None:
                    finalize(db, o, ts or utcnow(), "source_restored", note="Restoration reported by external system")
    except Exception:  # noqa: BLE001
        log.exception("outage source-event handling failed")


# ------------------------------------------------------------------ queries
def _scope(db: Session, user: Principal):
    sc = scope_unit_ids(db, user)
    return None if sc is None else Outage.org_unit_id.in_(sc)


def get_outage(db: Session, user: Principal, outage_id: int) -> Outage:
    o = db.get(Outage, outage_id)
    if o is None:
        raise not_found("Outage not found", "outage_not_found")
    sc = scope_unit_ids(db, user)
    if sc is not None and o.org_unit_id not in sc:
        raise not_found("Outage not found", "outage_not_found")
    return o


def list_outages(db: Session, user: Principal, *, state=None, kind=None, source=None, feeder_id=None, substation_id=None, asset_id=None, q=None, frm=None, to=None,
                 sort=None, offset=0, limit=50) -> tuple[list[dict], int]:
    conds = []
    sc = _scope(db, user)
    if sc is not None:
        conds.append(sc)
    for col, val in ((Outage.state, state), (Outage.kind, kind), (Outage.source, source)):
        vals = [x.strip() for x in (val or "").split(",") if x.strip()]
        if vals:
            conds.append(col.in_(vals))
    if feeder_id:
        conds.append(Outage.feeder_id == feeder_id)
    if substation_id:
        conds.append(Outage.substation_id == substation_id)
    if asset_id:
        conds.append(Outage.root_asset_id == asset_id)
    if q:
        like = f"%{q.strip()}%"
        conds.append(or_(Outage.root_asset_id.ilike(like), Outage.root_asset_name.ilike(like), Outage.cause.ilike(like)))
    if frm is not None:  # overlap with the window
        conds.append(or_(Outage.restored_at.is_(None), Outage.restored_at >= frm))
    if to is not None:
        conds.append(Outage.started_at <= to)
    total = db.scalar(select(func.count()).select_from(Outage).where(*conds)) or 0
    fields = {"started_at": Outage.started_at, "duration_min": Outage.duration_min, "customers_affected": Outage.customers_affected, "state": Outage.state, "root_asset_id": Outage.root_asset_id, "id": Outage.id}
    field, desc = "started_at", True
    if sort:
        desc, field = sort.startswith("-"), sort.lstrip("-+")
        if field not in fields:
            raise unprocessable(f"sort must be one of {sorted(fields)}", "invalid_sort")
    col = fields[field]
    rows = db.scalars(select(Outage).where(*conds).order_by(col.desc() if desc else col.asc(), Outage.id.desc()).offset(offset).limit(limit)).all()
    anchor = repo.time_anchor(db)
    return [outage_out(o, anchor) for o in rows], total


def affected_rows(db: Session, user: Principal, outage_id: int, *, asset_type=None, restored: bool | None = None, offset=0, limit=200) -> tuple[list[dict], int]:
    o = get_outage(db, user, outage_id)
    conds = [OutageAffected.outage_id == o.id]
    if asset_type:
        conds.append(OutageAffected.asset_type == asset_type)
    if restored is True:
        conds.append(OutageAffected.restored_at.isnot(None))
    elif restored is False:
        conds.append(OutageAffected.restored_at.is_(None))
    total = db.scalar(select(func.count()).select_from(OutageAffected).where(*conds)) or 0
    rows = db.scalars(select(OutageAffected).where(*conds).order_by(OutageAffected.asset_type, OutageAffected.asset_id).offset(offset).limit(limit)).all()
    return [{"asset_id": r.asset_id, "asset_type": r.asset_type, "name": r.name, "consumers": r.consumers, "restored": r.restored_at is not None, "restored_at": iso(r.restored_at),
             "restored_by": r.restored_by} for r in rows], total


def outage_detail(db: Session, user: Principal, outage_id: int) -> dict[str, Any]:
    o = get_outage(db, user, outage_id)
    rows, total = affected_rows(db, user, outage_id, limit=500)
    d = outage_out(o, repo.time_anchor(db), [r["asset_id"] for r in rows])
    d["affected"] = {"total": total, "items": rows, "restored": sum(1 for r in rows if r["restored"]), "customers_restored": sum(r["consumers"] for r in rows if r["restored"])}
    d["alert"] = None
    if o.alert_id:
        a = db.get(Alert, o.alert_id)
        if a:
            d["alert"] = {"id": a.id, "severity": a.severity, "state": a.state, "title": a.title}
    d["restoration_options"] = restoration_options(db, o)
    return d


def restoration_options(db: Session, o: Outage) -> list[dict]:
    """Normally-open tie points adjacent to the faulted feeder (candidate alternate supplies). Decision support only —
    switching is performed on the simulator after authorised approval (Agentic AI / operator workflow)."""
    if o.state == "restored" or not o.feeder_id:
        return []
    ties = db.execute(select(Asset).join(conn.AssetConnection, or_(conn.AssetConnection.from_asset_id == Asset.asset_id, conn.AssetConnection.to_asset_id == Asset.asset_id))
                      .where(conn.AssetConnection.connection_type == "tie", or_(conn.AssetConnection.from_asset_id == o.feeder_id, conn.AssetConnection.to_asset_id == o.feeder_id),
                             Asset.asset_type.in_(("switch", "circuit_breaker", "isolator")), Asset.deleted_at.is_(None))).scalars().all()
    out = []
    for t in ties:
        out.append({"switch_id": t.asset_id, "name": t.name, "state": t.switch_state, "note": "Closing requires operator approval and is validated by the simulator (radial rule, capacity check)."})
    return out


def active_overview(db: Session, user: Principal) -> dict[str, Any]:
    """Active outages with the affected asset ids — feeds GIS/SLD overlays and the dashboard."""
    conds = [Outage.state != "restored"]
    sc = _scope(db, user)
    if sc is not None:
        conds.append(sc)
    outs = db.scalars(select(Outage).where(*conds).order_by(Outage.started_at.desc())).all()
    anchor = repo.time_anchor(db)
    ids: dict[int, list[str]] = {}
    if outs:
        for oid, aid, rest in db.execute(select(OutageAffected.outage_id, OutageAffected.asset_id, OutageAffected.restored_at).where(OutageAffected.outage_id.in_([o.id for o in outs]))).all():
            if rest is None:
                ids.setdefault(oid, []).append(aid)
    items = [outage_out(o, anchor, ids.get(o.id, [])) for o in outs]
    return {"items": items, "totals": {"outages": len(items), "customers_affected": sum(o.customers_affected for o in outs), "dts": sum(o.dt_count for o in outs),
                                       "assets_without_supply": sum(len(v) for v in ids.values())}, "as_of": iso(anchor), "data_class": "measured", "source": "outages"}


def consumer_base(db: Session, user: Principal, feeder_id: str | None = None, substation_id: str | None = None) -> int:
    q = select(func.count()).select_from(Consumer).where(Consumer.status == "active")
    if feeder_id:
        q = q.where(Consumer.feeder_id == feeder_id)
    if substation_id:
        q = q.where(Consumer.substation_id == substation_id)
    sc = scope_unit_ids(db, user)
    if sc is not None:
        q = q.where(Consumer.feeder_id.in_(select(Asset.asset_id).where(Asset.org_unit_id.in_(sc), Asset.asset_type == "feeder")))
    return db.scalar(q) or 0


def reliability(db: Session, user: Principal, frm: datetime, to: datetime, *, feeder_id: str | None = None, substation_id: str | None = None, min_duration_min: float = 0.0,
                top_n: int = 10) -> dict[str, Any]:
    anchor = repo.time_anchor(db)
    end_of_time = min(to, anchor)
    conds = [OutageAffected.consumers > 0, Outage.started_at < to, or_(OutageAffected.restored_at.is_(None), OutageAffected.restored_at > frm)]
    sc = _scope(db, user)
    if sc is not None:
        conds.append(sc)
    if feeder_id:
        conds.append(Outage.feeder_id == feeder_id)
    if substation_id:
        conds.append(Outage.substation_id == substation_id)
    rows = db.execute(select(Outage, OutageAffected).join(OutageAffected, OutageAffected.outage_id == Outage.id).where(*conds)).all()
    n = consumer_base(db, user, feeder_id, substation_id)
    ci = cml = 0.0
    by_feeder: dict[str, dict[str, Any]] = {}
    by_day: dict[str, dict[str, float]] = {}
    outage_ids: set[int] = set()
    for o, r in rows:
        s = max(as_utc(o.started_at), frm)
        e = min(as_utc(r.restored_at) if r.restored_at else end_of_time, to)
        mins = _minutes(s, e)
        if mins <= 0 or (min_duration_min and mins < min_duration_min):
            continue
        outage_ids.add(o.id)
        ci += r.consumers
        cml += r.consumers * mins
        f = by_feeder.setdefault(o.feeder_id or o.root_asset_id, {"feeder_id": o.feeder_id or o.root_asset_id, "outages": set(), "customers_interrupted": 0, "customer_minutes": 0.0, "name": None})
        f["outages"].add(o.id)
        f["customers_interrupted"] += r.consumers
        f["customer_minutes"] += r.consumers * mins
        day = as_utc(o.started_at).strftime("%Y-%m-%d")
        dd = by_day.setdefault(day, {"outages": set(), "customer_minutes": 0.0, "customers_interrupted": 0})
        dd["outages"].add(o.id)
        dd["customer_minutes"] += r.consumers * mins
        dd["customers_interrupted"] += r.consumers
    period_min = _minutes(frm, to)
    mttr_rows = db.execute(select(Outage.duration_min).where(Outage.state == "restored", Outage.restored_at >= frm, Outage.restored_at <= to, Outage.duration_min > 0, *([sc] if sc is not None else []),
                                                              *([Outage.feeder_id == feeder_id] if feeder_id else []))).scalars().all()
    names = dict(db.execute(select(Asset.asset_id, Asset.name).where(Asset.asset_id.in_(list(by_feeder) or [""]))).all())
    ranking = sorted(by_feeder.values(), key=lambda x: -x["customer_minutes"])[:top_n]
    saifi = ci / n if n else None
    saidi = cml / n if n else None
    return {
        "period": {"from": iso(frm), "to": iso(to), "minutes": round(period_min, 1), "min_duration_min": min_duration_min}, "consumers_served": n,
        "indices": {"saifi": round(saifi, 4) if saifi is not None else None, "saidi_min": round(saidi, 3) if saidi is not None else None,
                    "caidi_min": round(cml / ci, 3) if ci else None, "asai_pct": round((1 - cml / (n * period_min)) * 100, 5) if n and period_min else None,
                    "mttr_min": round(sum(mttr_rows) / len(mttr_rows), 2) if mttr_rows else None},
        "totals": {"outages": len(outage_ids), "customers_interrupted": int(ci), "customer_minutes_lost": round(cml, 1), "restored_outages_in_period": len(mttr_rows)},
        "worst_feeders": [{"feeder_id": f["feeder_id"], "name": names.get(f["feeder_id"]), "outages": len(f["outages"]), "customers_interrupted": f["customers_interrupted"],
                           "customer_minutes": round(f["customer_minutes"], 1), "saidi_contribution_min": round(f["customer_minutes"] / n, 3) if n else None} for f in ranking],
        "by_day": [{"day": d, "outages": len(v["outages"]), "customer_minutes": round(v["customer_minutes"], 1), "customers_interrupted": int(v["customers_interrupted"])} for d, v in sorted(by_day.items())],
        "method": "IEEE-1366 style: SAIFI = ΣCI/N, SAIDI = ΣCML/N, CAIDI = SAIDI/SAIFI; durations clipped to the period, ongoing outages run to the latest telemetry time.",
        "data_class": "calculated", "source": "outages",
    }


def faults(db: Session, user: Principal, frm: datetime, to: datetime, top_n: int = 10) -> dict[str, Any]:
    conds = [Outage.kind == "fault", Outage.started_at >= frm, Outage.started_at <= to]
    sc = _scope(db, user)
    if sc is not None:
        conds.append(sc)
    outs = db.scalars(select(Outage).where(*conds).order_by(Outage.started_at.desc())).all()
    by_type: dict[str, int] = {}
    per_feeder: dict[str, list[Outage]] = {}
    for o in outs:
        by_type[o.fault_type or "unknown"] = by_type.get(o.fault_type or "unknown", 0) + 1
        per_feeder.setdefault(o.feeder_id or o.root_asset_id, []).append(o)
    span_h = max(1e-9, (to - frm).total_seconds() / 3600.0)
    ranking = []
    for fid, lst in per_feeder.items():
        durs = [o.duration_min for o in lst if o.duration_min is not None]
        ranking.append({"feeder_id": fid, "faults": len(lst), "total_duration_min": round(sum(durs), 1), "avg_duration_min": round(sum(durs) / len(durs), 1) if durs else None,
                        "mean_time_between_faults_h": round(span_h / len(lst), 1), "last_fault_at": iso(max(as_utc(o.started_at) for o in lst)), "customers_interrupted": sum(o.customers_affected for o in lst)})
    ranking.sort(key=lambda x: (-x["faults"], -x["total_duration_min"]))
    anchor = repo.time_anchor(db)
    return {"period": {"from": iso(frm), "to": iso(to)}, "total_faults": len(outs), "by_fault_type": [{"fault_type": k, "count": v} for k, v in sorted(by_type.items(), key=lambda kv: -kv[1])],
            "faulted_feeders": ranking[:top_n], "repeat_offenders": [r for r in ranking if r["faults"] >= 2][:top_n], "recent_faults": [outage_out(o, anchor) for o in outs[:10]],
            "data_class": "measured", "source": "outages"}


def summary(db: Session, user: Principal) -> dict[str, Any]:
    anchor = repo.time_anchor(db)
    sc = _scope(db, user)
    base = [sc] if sc is not None else []
    act = db.execute(select(func.count(), func.coalesce(func.sum(Outage.customers_affected), 0)).where(Outage.state != "restored", *base)).one()
    day = db.scalar(select(func.count()).where(Outage.started_at >= anchor - timedelta(hours=24), *base)) or 0
    rest = db.scalar(select(func.count()).where(Outage.state == "restored", Outage.restored_at >= anchor - timedelta(hours=24), *base)) or 0
    return {"active_outages": act[0], "customers_without_supply": int(act[1]), "started_24h": day, "restored_24h": rest, "as_of": iso(anchor), "data_class": "measured", "source": "outages"}


def report_data(db: Session, user: Principal, frm: datetime, to: datetime) -> dict[str, Any]:
    """Table-ready outage report for the Reports module."""
    items, total = list_outages(db, user, frm=frm, to=to, limit=1000, sort="started_at")
    return {"period": {"from": iso(frm), "to": iso(to)}, "total": total, "rows": items, "reliability": reliability(db, user, frm, to), "faults": faults(db, user, frm, to),
            "data_class": "calculated", "source": "outages"}


def outage_counts_by_asset(db: Session, since: datetime) -> dict[str, int]:
    return dict(db.execute(select(Outage.root_asset_id, func.count()).where(Outage.started_at >= since).group_by(Outage.root_asset_id)).all())
