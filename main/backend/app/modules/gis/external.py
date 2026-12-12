"""Guarded readers for data owned by other streams (ALERTS, INTEG). A missing table/column never breaks the GIS:
the reader returns an empty result plus `available=False` so the UI can say *why* a layer is empty."""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

log = logging.getLogger("gis.external")

OPEN_ALERT_STATES = ("open", "acknowledged", "assigned")


def table_columns(db: Session, table: str) -> set[str]:
    try:
        insp = inspect(db.get_bind())
        if not insp.has_table(table):
            return set()
        return {c["name"] for c in insp.get_columns(table)}
    except Exception:  # noqa: BLE001
        log.debug("inspect failed for %s", table, exc_info=True)
        return set()


def _select(db: Session, table: str, wanted: list[str], where: str, params: dict[str, Any], order: str | None, limit: int) -> list[dict[str, Any]] | None:
    cols = table_columns(db, table)
    if not cols:
        return None
    sel = [c for c in wanted if c in cols]
    if not sel:
        return []
    sql = f"SELECT {', '.join(sel)} FROM {table} WHERE {where}"
    if order and order.split()[0] in cols:
        sql += f" ORDER BY {order}"
    sql += f" LIMIT {int(limit)}"
    try:
        rows = db.execute(text(sql), params).mappings().all()
    except Exception:  # noqa: BLE001
        db.rollback()
        log.warning("guarded query on %s failed", table, exc_info=True)
        return None
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- alerts (ALERTS stream)
def active_alerts(db: Session, asset_id: str | None = None, categories: tuple[str, ...] | None = None, limit: int = 50) -> tuple[list[dict], bool]:
    """Open alerts (optionally for one asset). Returns (rows, available)."""
    cols = table_columns(db, "alerts")
    if not cols:
        return [], False
    where = "state IN ('open','acknowledged','assigned')"
    if "condition_active" in cols:
        where += " AND condition_active = true"
    params: dict[str, Any] = {}
    if asset_id:
        where += " AND asset_id = :a"
        params["a"] = asset_id
    if categories:
        where += " AND category IN (" + ",".join(f":c{i}" for i in range(len(categories))) + ")"
        params.update({f"c{i}": c for i, c in enumerate(categories)})
    rows = _select(db, "alerts", ["id", "category", "severity", "title", "message", "state", "asset_id", "asset_type", "asset_name", "feeder_id",
                                  "substation_id", "metric", "value", "threshold", "unit", "raised_at", "source"], where, params, "raised_at DESC", limit)
    return rows or [], rows is not None


# ---------------------------------------------------------------- outages (ALERTS `outages`, INTEG `external_outages` from OMS)
def active_outage_records(db: Session, limit: int = 200) -> tuple[list[dict], dict[str, bool]]:
    out: list[dict] = []
    avail = {"outages": False, "external_outages": False}
    rows = _select(db, "outages", ["id", "outage_id", "asset_id", "asset_type", "feeder_id", "substation_id", "started_at", "start_ts", "restored_at", "end_ts",
                                   "state", "status", "cause", "affected_consumers"], "1=1", {}, None, limit * 3)
    if rows is not None:
        avail["outages"] = True
        for r in rows:
            st = (r.get("state") or r.get("status") or "").lower()
            if st in ("restored", "closed", "resolved") or r.get("restored_at") or r.get("end_ts"):
                continue
            out.append({"outage_id": str(r.get("outage_id") or r.get("id")), "asset_id": r.get("asset_id"), "asset_type": r.get("asset_type"),
                        "feeder_id": r.get("feeder_id"), "substation_id": r.get("substation_id"), "since": r.get("started_at") or r.get("start_ts"),
                        "cause": r.get("cause"), "affected_consumers": r.get("affected_consumers"), "source": "alerts-module"})
    rows = _select(db, "external_outages", ["outage_id", "asset_id", "asset_type", "feeder_id", "substation_id", "start_ts", "end_ts", "state", "cause",
                                            "affected_consumers", "crew_status"], "(state IS NULL OR lower(state) NOT IN ('restored','closed')) AND end_ts IS NULL",
                   {}, "start_ts DESC", limit)
    if rows is not None:
        avail["external_outages"] = True
        seen = {o["asset_id"] for o in out}
        for r in rows:
            if r.get("asset_id") in seen:
                continue
            out.append({"outage_id": r.get("outage_id"), "asset_id": r.get("asset_id"), "asset_type": r.get("asset_type"), "feeder_id": r.get("feeder_id"),
                        "substation_id": r.get("substation_id"), "since": r.get("start_ts"), "cause": r.get("cause"),
                        "affected_consumers": r.get("affected_consumers"), "crew_status": r.get("crew_status"), "source": "OMS"})
    return out, avail


# ---------------------------------------------------------------- fault markers (SCADA alarms/events via INTEG, alerts via ALERTS)
FAULT_ALARM_TYPES = ("feeder_outage", "transformer_failure", "equipment_fault", "fault")
FAULT_ALERT_CATEGORIES = ("feeder_outage", "transformer_failure", "transformer_temperature", "equipment_fault")


def fault_records(db: Session, limit: int = 100) -> tuple[list[dict], dict[str, bool]]:
    out: list[dict] = []
    avail = {"external_alarms": False, "external_events": False, "alerts": False}
    ph = ",".join(f":t{i}" for i in range(len(FAULT_ALARM_TYPES)))
    params = {f"t{i}": v for i, v in enumerate(FAULT_ALARM_TYPES)}
    rows = _select(db, "external_alarms", ["alarm_id", "asset_id", "asset_type", "type", "severity", "message", "raised_at", "state"],
                   f"state = 'active' AND type IN ({ph})", params, "raised_at DESC", limit)
    if rows is not None:
        avail["external_alarms"] = True
        out += [{"fault_id": f"ALM-{r['alarm_id']}", "asset_id": r.get("asset_id"), "asset_type": r.get("asset_type"), "kind": r.get("type"),
                 "severity": r.get("severity"), "message": r.get("message"), "since": r.get("raised_at"), "source": "SCADA alarm"} for r in rows]
    rows = _select(db, "external_events", ["event_id", "asset_id", "asset_type", "type", "severity", "title", "ts"],
                   "type IN ('equipment_fault')", {}, "ts DESC", limit)
    if rows is not None:
        avail["external_events"] = True
        have = {o["asset_id"] for o in out}
        out += [{"fault_id": f"EVT-{r['event_id']}", "asset_id": r.get("asset_id"), "asset_type": r.get("asset_type"), "kind": r.get("type"),
                 "severity": r.get("severity"), "message": r.get("title"), "since": r.get("ts"), "source": "SCADA event"}
                for r in rows if r.get("asset_id") not in have]
    alerts, ok = active_alerts(db, categories=FAULT_ALERT_CATEGORIES, limit=limit)
    avail["alerts"] = ok
    have = {o["asset_id"] for o in out}
    out += [{"fault_id": f"ALERT-{a['id']}", "asset_id": a.get("asset_id"), "asset_type": a.get("asset_type"), "kind": a.get("category"),
             "severity": a.get("severity"), "message": a.get("title"), "since": a.get("raised_at"), "source": "alert"}
            for a in alerts if a.get("asset_id") not in have]
    return out, avail
