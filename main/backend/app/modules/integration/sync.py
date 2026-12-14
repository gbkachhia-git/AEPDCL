"""Master-data synchronisation (GIS / AMI / Billing / Asset-Management → assets, connections, consumers, maintenance)
and incremental pulls (OMS outages, ERP work orders, billing bills, AMI interval readings, SCADA events/alarms).

All writes into the asset registry go through MAIN-PLAT's idempotent `bulk_upsert` (second run ⇒ everything `skipped`)."""
from __future__ import annotations

import functools
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.bus import bus
from app.core.principal import Principal
from app.core.ws_hub import hub
from app.core import audit
from app.models.assets import Asset, AssetConnection, MaintenanceRecord, OrgUnit
from app.modules.assets import service as asvc
from app.modules.assets.bulk import bulk_upsert
from app.modules.integration.connectors.base import ExternalSystemError, RestClient, RunResult, touch_connector, utcnow
from app.modules.integration.models import (
    BillingRecord, ExternalOutage, ExternalWorkOrder, IntegrationRun,
)

log = logging.getLogger("integ.sync")

# ONE master-data operation at a time: the startup sync, scheduled syncs and manual triggers must never interleave
# (they would race on org-unit/asset inserts and pull data before the assets they refer to exist).
_SYNC_LOCK = threading.RLock()


def serialized(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        with _SYNC_LOCK:
            return fn(*a, **kw)

    return wrapper

SERVICE_PRINCIPAL = Principal(id=None, username="integration-hub", full_name="Integration Hub (service)", email=None,  # type: ignore[arg-type]
                              roles=("system",), permissions=frozenset({"integration:manage"}))
SWITCHING = {"circuit_breaker", "isolator", "switch"}
DER = {"solar_pv", "wind", "bess", "other_der"}
LT_VOLTAGE_KV = 0.415


# ---------------------------------------------------------------- run bookkeeping
def begin_run(db: Session, connector_key: str | None, kind: str, by: str | None) -> IntegrationRun:
    r = IntegrationRun(connector_key=connector_key, kind=kind, triggered_by=by, status="running")
    db.add(r)
    db.commit()
    return r


def end_run(db: Session, run: IntegrationRun, res: RunResult, t0: float, client: RestClient | None = None) -> RunResult:
    run.finished_at = utcnow()
    run.status = res.status
    run.records_read, run.records_ok, run.records_failed = res.read, res.ok, res.failed
    run.duration_ms = round((time.perf_counter() - t0) * 1000, 1)
    run.detail, run.error = res.detail, res.error
    db.commit()
    if run.connector_key:
        touch_connector(run.connector_key, ok=res.status != "failed", error=res.error if res.status == "failed" else None,
                        records_in=res.ok, records_failed=res.failed, latency_ms=(client.avg_ms if client is not None else None),
                        detail=f"{run.kind}: {res.ok} ok / {res.failed} failed in {run.duration_ms / 1000:.1f}s")
    return res


def _flatten_hierarchy(node: dict, parent: str | None, out: list[dict], labels: dict | None = None) -> None:
    """Depth-first (parents before children). Levels: discom → region → zone → circle → division → subdivision.
    The simulator's `level_labels` (root of /network/hierarchy) are kept on the root unit so the UI can show the operator's wording."""
    attrs: dict[str, Any] = {"synthetic": True}
    if parent is None and isinstance(labels, dict) and labels:
        attrs["level_labels"] = {str(k): str(v) for k, v in labels.items()}
    out.append({"unit_id": node["unit_id"], "name": node.get("name") or node["unit_id"], "level": node.get("level") or "discom",
                "parent_unit_id": parent, "attrs": attrs})
    for ch in node.get("children") or []:
        _flatten_hierarchy(ch, node["unit_id"], out)


def _bulk_summary(res: dict) -> tuple[int, int, dict]:
    changed = ok = failed = 0
    detail: dict[str, Any] = {}
    for ent in ("org_units", "assets", "connections", "consumers"):
        r = res[ent]
        changed += r["inserted"] + r["updated"]
        ok += r["inserted"] + r["updated"] + r["skipped"]
        failed += len(r["errors"])
        detail[ent] = {k: (v if k != "errors" else len(v)) for k, v in r.items() if k in ("inserted", "updated", "skipped", "errors")}
        if r["errors"]:
            detail[ent]["sample_errors"] = r["errors"][:10]
    detail["_changed"] = changed
    return ok, failed, detail


def _announce_topology(source: str, changed: int, detail: dict) -> None:
    if changed:
        bus.publish("topology.changed", {"reason": f"sync:{source}", "asset_ids": [], "summary": detail})
        hub.publish("topology", {"type": "asset_changed", "source": source, "changed": changed})



# ---------------------------------------------------------------- reconciliation (assets deleted at the source)
RECONCILE_MIN_RATIO = 0.5  # a source answer containing < 50 % of what we already hold from it is treated as partial → no reconciliation


def reconcile_source(db: Session, source: str, present_assets: set[str], present_conns: set[tuple[str, str, str]]) -> dict[str, Any]:
    """Soft-remove registry entries of `source_system == source` that the source no longer reports.

    * assets  → status `out_of_service`, `attrs.removed_at_source=true` (+ `removed_at`, `prev_status`); history row + one audit record
    * connections (`attrs.source == source`) → `state=open`, `attrs.removed_at_source=true` (+ `prev_state`)
    Never hard-deletes, never touches assets from other source systems (CSV, locally created…). Reversible: when an entry reappears
    the normal upsert rewrites status/attrs/state and the flag disappears. Skipped when the source answer looks partial."""
    held = list(db.scalars(select(Asset).where(Asset.source_system == source, Asset.deleted_at.is_(None))))
    out: dict[str, Any] = {"source": source, "assets_removed": 0, "connections_removed": 0, "skipped": None, "ids": []}
    if not held:
        return out
    missing = [a for a in held if a.asset_id not in present_assets]
    if len(present_assets) < RECONCILE_MIN_RATIO * len(held):
        out["skipped"] = f"source returned {len(present_assets)} of {len(held)} known assets (<{int(RECONCILE_MIN_RATIO * 100)} %) — treated as a partial answer"
        return out
    now = utcnow().isoformat()
    for a in missing:
        attrs = dict(a.attrs or {})
        if attrs.get("removed_at_source"):
            continue
        before = {"status": a.status}
        attrs.update(removed_at_source=True, removed_at=now, prev_status=a.status)
        a.attrs, a.status = attrs, "out_of_service"
        asvc.add_history(db, SERVICE_PRINCIPAL, a.asset_id, "removed_at_source", before, {"status": "out_of_service"}, note=f"no longer reported by {source}")
        out["assets_removed"] += 1
        out["ids"].append(a.asset_id)
    for c in db.scalars(select(AssetConnection)):
        at = dict(c.attrs or {})
        if at.get("source") != source or at.get("removed_at_source"):
            continue
        if (c.from_asset_id, c.to_asset_id, c.connection_type) not in present_conns:
            at.update(removed_at_source=True, removed_at=now, prev_state=c.state)
            c.attrs, c.state = at, "open"
            out["connections_removed"] += 1
    out["ids"] = out["ids"][:25]
    if out["assets_removed"] or out["connections_removed"]:
        audit.record(db, SERVICE_PRINCIPAL, "integration.reconcile", "assets", source, detail=out)
        db.commit()
        bus.publish("topology.changed", {"reason": f"reconcile:{source}", "asset_ids": out["ids"], "removed_at_source": out["assets_removed"]})
        hub.publish("topology", {"type": "asset_changed", "source": source, "removed_at_source": out["assets_removed"]})
    return out


def _reinstated(db: Session, source: str, present_assets: set[str]) -> int:
    n = 0
    for a in db.scalars(select(Asset).where(Asset.source_system == source, Asset.deleted_at.is_(None), Asset.asset_id.in_(present_assets))):
        if (a.attrs or {}).get("removed_at_source"):
            n += 1
    return n


# ---------------------------------------------------------------- GIS: hierarchy + assets + connectivity
def build_gis_payload(client: RestClient) -> dict[str, Any]:
    hier = client.get_json("/network/hierarchy")
    org_units: list[dict] = []
    _flatten_hierarchy(hier, None, org_units, hier.get("level_labels"))
    items = list(client.paged("/network/assets"))
    feats = {f["id"]: f for f in client.get_json("/gis/features").get("features", [])}
    switches = {s["asset_id"]: s for s in client.paged("/switching/switches")}
    topo = client.get_json("/network/topology")

    assets: dict[str, dict] = {}
    for it in items:
        aid = it["asset_id"]
        if it["asset_type"] in ("consumer", "smart_meter"):
            continue  # consumers are mastered by Billing/CIS (`consumers` table), meters by AMI/MDMS — never fought over by two systems
        f = feats.get(aid)
        a = {
            "asset_id": aid, "asset_type": it["asset_type"], "name": it.get("name") or aid, "org_unit": it.get("org_unit_id"),
            "substation_id": it.get("substation_id"), "feeder_id": it.get("feeder_id"), "parent_asset_id": it.get("parent_id"),
            "voltage_kv": it.get("voltage_kv"), "rated_kva": it.get("rated_kva"), "rated_a": it.get("rated_a"),
            "lat": it.get("lat"), "lon": it.get("lon"), "status": it.get("status") or "in_service",
            "source_system": "GIS", "external_id": aid, "attrs": {**(it.get("attrs") or {}), "synthetic": True},
        }
        if f and f.get("geometry"):
            a["geojson"] = f["geometry"]
        sw = switches.get(aid)
        if it["asset_type"] in SWITCHING and sw:
            a["switch_state"] = sw.get("state") or "closed"
            a["attrs"] = {**a["attrs"], "normally_open": bool(sw.get("normally_open")), "no_load_only": bool(sw.get("no_load_only")),
                          "trip": bool(sw.get("trip"))}
        assets[aid] = a
    # nodes present in topology but missing from /network/assets (defensive)
    for n in topo.get("nodes", []):
        if n["asset_id"] not in assets:
            assets[n["asset_id"]] = {"asset_id": n["asset_id"], "asset_type": n["asset_type"], "name": n.get("name") or n["asset_id"],
                                     "substation_id": n.get("substation_id"), "feeder_id": n.get("feeder_id"), "voltage_kv": n.get("voltage_kv"),
                                     "lat": n.get("lat"), "lon": n.get("lon"), "source_system": "GIS", "external_id": n["asset_id"]}
    for a in assets.values():
        for k in [k for k, v in a.items() if v is None and k not in ("org_unit",)]:
            del a[k]  # absent key = leave unchanged on merge
    connections = build_connections(topo.get("edges", []), assets, switches)
    return {"org_units": org_units, "assets": list(assets.values()), "connections": connections, "source_system": "GIS"}


def build_connections(edges: list[dict], assets: dict[str, dict], switches: dict[str, dict]) -> list[dict]:
    """Remap the simulator's edge vocabulary onto the platform's connectivity rule matrix.

    * DT—DT through a sectionalising switch  →  DT ─feeds→ SW ─feeds→ DT   (line section on the downstream edge)
    * DT—DT tie (normally open)              →  DT ─tie→ SW ─tie→ DT       (state mirrors the tie switch)
    * capacitor_bank → busbar                →  busbar ─feeds→ capacitor_bank
    * solar_pv/bess → *                      →  connection_type `der`
    Conductor impedance (r/x per km, conductor type, rated current) is taken from the feeder the edge belongs to."""
    feeder_attrs = {a["asset_id"]: a for a in assets.values() if a["asset_type"] == "feeder"}
    out: list[dict] = []

    def line_props(aid_from: str, aid_to: str, length: Any) -> dict:
        fid = (assets.get(aid_to) or {}).get("feeder_id") or (assets.get(aid_from) or {}).get("feeder_id")
        f = feeder_attrs.get(fid)
        d: dict[str, Any] = {}
        if length:
            d["length_km"] = float(length)
            if f:
                at = f.get("attrs") or {}
                d.update(conductor_type=at.get("conductor"), r_ohm_per_km=at.get("r_ohm_per_km"), x_ohm_per_km=at.get("x_ohm_per_km"),
                         rated_a=f.get("rated_a"))
        return {k: v for k, v in d.items() if v is not None}

    for e in edges:
        f, t, et, via = e["from"], e["to"], e.get("type", "feeds"), e.get("via")
        if f not in assets or t not in assets:
            continue
        ft, tt = assets[f]["asset_type"], assets[t]["asset_type"]
        state = e.get("state") or "closed"
        base_attrs = {"via": via, "source": "GIS"} if via else {"source": "GIS"}
        if ft == "capacitor_bank" and tt == "busbar":
            out.append({"from_asset_id": t, "to_asset_id": f, "connection_type": "feeds", "attrs": base_attrs})
        elif ft in DER:
            out.append({"from_asset_id": f, "to_asset_id": t, "connection_type": "der", "attrs": base_attrs})
        elif via and via in assets and et in ("switch", "tie"):
            sw_state = (switches.get(via) or {}).get("state") or state
            if et == "tie":
                out.append({"from_asset_id": f, "to_asset_id": via, "connection_type": "tie", "normally_open": True, "state": sw_state, "attrs": base_attrs})
                out.append({"from_asset_id": via, "to_asset_id": t, "connection_type": "tie", "normally_open": True, "state": sw_state,
                            "attrs": base_attrs, **line_props(f, t, e.get("length_km"))})
            else:
                out.append({"from_asset_id": f, "to_asset_id": via, "connection_type": "feeds", "attrs": base_attrs})
                out.append({"from_asset_id": via, "to_asset_id": t, "connection_type": "feeds", "state": sw_state if sw_state == "open" else "closed",
                            "attrs": base_attrs, **line_props(f, t, e.get("length_km"))})
        else:
            ctype = "feeds" if et in ("feeds", "switch") else et
            c = {"from_asset_id": f, "to_asset_id": t, "connection_type": ctype, "attrs": base_attrs, **line_props(f, t, e.get("length_km"))}
            if e.get("normally_open"):
                c.update(normally_open=True, state=state)
            out.append(c)
    return out


@serialized
def sync_gis(db: Session, client: RestClient, connector_key: str = "sim-gis", by: str | None = "system") -> RunResult:
    t0 = time.perf_counter()
    run = begin_run(db, connector_key, "sync_master", by)
    try:
        payload = build_gis_payload(client)
        # attrs written by other systems (asset-management nameplate) must survive a GIS re-sync → carry them over,
        # otherwise GIS and ASSET-MGMT would overwrite each other forever and a second sync could never be idempotent.
        keep = dict(db.execute(select(Asset.asset_id, Asset.attrs).where(Asset.deleted_at.is_(None))).all())
        for a in payload["assets"]:
            ex = keep.get(a["asset_id"]) or {}
            for k in ("nameplate", "nameplate_source"):
                if k in ex:
                    a.setdefault("attrs", {})[k] = ex[k]
        present_assets = {a["asset_id"] for a in payload["assets"]}
        present_conns = {(c["from_asset_id"], c["to_asset_id"], c["connection_type"]) for c in payload["connections"]}
        reinstated = _reinstated(db, "GIS", present_assets)
        res = bulk_upsert(db, SERVICE_PRINCIPAL, payload)
        ok, failed, detail = _bulk_summary(res)
        detail["fetched"] = {"org_units": len(payload["org_units"]), "assets": len(payload["assets"]), "connections": len(payload["connections"])}
        if not failed:  # never reconcile against a half-applied sync
            detail["reconciled"] = reconcile_source(db, "GIS", present_assets, present_conns)
            detail["reconciled"]["reinstated"] = reinstated
        _announce_topology("GIS", detail.pop("_changed"), detail)
        return end_run(db, run, RunResult(read=len(payload["assets"]) + len(payload["connections"]), ok=ok, failed=failed, detail=detail), t0, client)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        log.exception("GIS sync failed")
        return end_run(db, run, RunResult(error=f"{type(e).__name__}: {e}"), t0, client)


# ---------------------------------------------------------------- AMI: meters
@serialized
def sync_ami(db: Session, client: RestClient, connector_key: str = "sim-ami", by: str | None = "system") -> RunResult:
    t0 = time.perf_counter()
    run = begin_run(db, connector_key, "sync_master", by)
    try:
        dt_units = dict(db.execute(select(Asset.asset_id, OrgUnit.unit_id).join(OrgUnit, OrgUnit.id == Asset.org_unit_id)
                                   .where(Asset.asset_type == "distribution_transformer")).all())
        meters = list(client.paged("/ami/meters"))
        assets, conns = [], []
        for m in meters:
            mid = m["meter_id"]
            a = {"asset_id": mid, "asset_type": "smart_meter", "name": f"Smart meter {mid}", "substation_id": m.get("substation_id"),
                 "feeder_id": m.get("feeder_id"), "parent_asset_id": m.get("dt_id"), "voltage_kv": LT_VOLTAGE_KV, "phases": m.get("phases"),
                 "lat": m.get("lat"), "lon": m.get("lon"), "status": "in_service" if m.get("status", "active") == "active" else "out_of_service",
                 "source_system": "AMI", "external_id": mid,
                 "attrs": {"consumer_id": m.get("consumer_id"), "category": m.get("category"), "interval_minutes": m.get("interval_minutes"), "synthetic": True}}
            if m.get("dt_id") in dt_units:
                a["org_unit"] = dt_units[m["dt_id"]]
            assets.append({k: v for k, v in a.items() if v is not None})
            if m.get("dt_id"):
                conns.append({"from_asset_id": m["dt_id"], "to_asset_id": mid, "connection_type": "lt", "attrs": {"source": "AMI"}})
        present_assets = {a["asset_id"] for a in assets}
        reinstated = _reinstated(db, "AMI", present_assets)
        res = bulk_upsert(db, SERVICE_PRINCIPAL, {"assets": assets, "connections": conns, "source_system": "AMI"})
        ok, failed, detail = _bulk_summary(res)
        if not failed:
            detail["reconciled"] = reconcile_source(db, "AMI", present_assets, {(c["from_asset_id"], c["to_asset_id"], c["connection_type"]) for c in conns})
            detail["reconciled"]["reinstated"] = reinstated
        _announce_topology("AMI", detail.pop("_changed"), detail)
        return end_run(db, run, RunResult(read=len(meters), ok=ok, failed=failed, detail=detail), t0, client)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        log.exception("AMI sync failed")
        return end_run(db, run, RunResult(error=f"{type(e).__name__}: {e}"), t0, client)


# ---------------------------------------------------------------- Billing: consumers (+ bills)
@serialized
def sync_billing_consumers(db: Session, client: RestClient, connector_key: str = "sim-billing", by: str | None = "system") -> RunResult:
    t0 = time.perf_counter()
    run = begin_run(db, connector_key, "sync_master", by)
    try:
        rows = list(client.paged("/billing/consumers"))
        loc = {i["asset_id"]: (i.get("lat"), i.get("lon")) for i in client.paged("/network/assets", {"type": "consumer"})}  # GIS location of the service point
        for r in rows:
            if r.get("lat") is None and r["consumer_id"] in loc:
                r["lat"], r["lon"] = loc[r["consumer_id"]]
        consumers = [{k: v for k, v in r.items() if k in ("consumer_id", "name", "category", "tariff", "connected_load_kw", "dt_id", "feeder_id",
                                                           "substation_id", "meter_id", "status", "lat", "lon") and v is not None} for r in rows]
        res = bulk_upsert(db, SERVICE_PRINCIPAL, {"consumers": consumers, "source_system": "BILLING"})
        ok, failed, detail = _bulk_summary(res)
        detail.pop("_changed", None)
        return end_run(db, run, RunResult(read=len(rows), ok=ok, failed=failed, detail=detail), t0, client)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        return end_run(db, run, RunResult(error=f"{type(e).__name__}: {e}"), t0, client)


def _months_to_pull(client: RestClient) -> list[str]:
    try:
        st = client.get_json("/sim/status")
        now = datetime.fromisoformat(str(st.get("sim_time")).replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        now = datetime.now(timezone.utc)
    prev = (now.replace(day=1) - timedelta(days=1))
    return [prev.strftime("%Y-%m"), now.strftime("%Y-%m")]


@serialized
def pull_bills(db: Session, client: RestClient, connector_key: str = "sim-billing", by: str | None = "system") -> RunResult:
    t0 = time.perf_counter()
    run = begin_run(db, connector_key, "poll", by)
    read = ok = 0
    detail: dict[str, Any] = {"months": {}}
    try:
        for month in _months_to_pull(client):
            n = 0
            partial = False
            page: list[dict] = []
            for it in client.paged("/billing/bills", {"month": month}):
                page.append(it)
            # the payload is {month,items,total,coverage}; paged() already walked items
            data = client.get_json("/billing/bills", {"month": month, "limit": 1})
            partial = bool((data.get("coverage") or {}).get("partial"))
            for chunk_start in range(0, len(page), 1000):
                chunk = page[chunk_start:chunk_start + 1000]
                vals = [{"consumer_id": b["consumer_id"], "month": month, "meter_id": b.get("meter_id"), "category": b.get("category"),
                         "tariff": b.get("tariff"), "dt_id": b.get("dt_id"), "feeder_id": b.get("feeder_id"), "metered_kwh": b.get("metered_kwh"),
                         "billed_kwh": b.get("billed_kwh"), "amount": b.get("amount"), "currency": b.get("currency"), "partial": partial,
                         "synced_at": utcnow()} for b in chunk]
                stmt = pg_insert(BillingRecord).values(vals)
                up = {c: stmt.excluded[c] for c in ("meter_id", "category", "tariff", "dt_id", "feeder_id", "metered_kwh", "billed_kwh", "amount",
                                                    "currency", "partial", "synced_at")}
                db.execute(stmt.on_conflict_do_update(index_elements=["consumer_id", "month"], set_=up))
                n += len(vals)
            db.commit()
            detail["months"][month] = {"records": n, "partial": partial}
            read += n
            ok += n
        return end_run(db, run, RunResult(read=read, ok=ok, detail=detail), t0, client)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        return end_run(db, run, RunResult(read=read, ok=ok, detail=detail, error=f"{type(e).__name__}: {e}"), t0, client)


# ---------------------------------------------------------------- Asset management: nameplate + maintenance
_MAINT_STATUS = {"done": "completed", "completed": "completed", "complete": "completed", "closed": "completed", "scheduled": "planned",
                 "planned": "planned", "open": "planned", "in_progress": "in_progress", "cancelled": "cancelled"}


@serialized
def sync_assetmgmt(db: Session, client: RestClient, connector_key: str = "sim-assetmgmt", by: str | None = "system") -> RunResult:
    t0 = time.perf_counter()
    run = begin_run(db, connector_key, "sync_master", by)
    try:
        existing = {r.asset_id: r for r in db.execute(select(Asset.asset_id, Asset.name, Asset.asset_type, Asset.attrs)).all()}
        payload_assets = []
        recs = list(client.paged("/assetmgmt/assets"))
        for r in recs:
            cur = existing.get(r["asset_id"])
            if cur is None:
                continue
            nameplate = {k: v for k, v in r.items() if k in ("manufacturer", "serial_no", "install_date", "impedance_pct", "no_load_loss_kw",
                                                             "load_loss_kw", "conductor", "rated_kva", "rated_a", "voltage_kv") and v is not None}
            a: dict[str, Any] = {"asset_id": r["asset_id"], "asset_type": cur.asset_type, "name": cur.name,
                                 "attrs": {**(cur.attrs or {}), "nameplate": nameplate, "nameplate_source": "ASSET-MGMT"}}
            if r.get("install_date"):
                a["commissioned_on"] = r["install_date"]
            payload_assets.append(a)
        res = bulk_upsert(db, SERVICE_PRINCIPAL, {"assets": payload_assets, "source_system": None})
        ok, failed, detail = _bulk_summary(res)
        detail.pop("_changed", None)
        # maintenance history (idempotent on asset/ts/kind)
        have = {(a, t, k) for a, t, k in db.execute(select(MaintenanceRecord.asset_id, MaintenanceRecord.ts, MaintenanceRecord.kind)).all()}
        added = 0
        for m in client.paged("/assetmgmt/maintenance"):
            if m["asset_id"] not in existing:
                continue
            ts = datetime.fromisoformat(str(m["ts"]).replace("Z", "+00:00"))
            key = (m["asset_id"], ts, str(m.get("kind") or "inspection")[:32])
            if key in have:
                continue
            status = _MAINT_STATUS.get(str(m.get("status", "")).lower(), "completed")
            db.add(MaintenanceRecord(asset_id=m["asset_id"], ts=ts, kind=key[2], description=m.get("description"), status=status,
                                     performed_by=m.get("performed_by"), created_by="integration-hub",
                                     completed_at=ts if status == "completed" else None))
            have.add(key)
            added += 1
        db.commit()
        detail["maintenance_added"] = added
        return end_run(db, run, RunResult(read=len(recs), ok=ok + added, failed=failed, detail=detail), t0, client)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        log.exception("asset-mgmt sync failed")
        return end_run(db, run, RunResult(error=f"{type(e).__name__}: {e}"), t0, client)


# ---------------------------------------------------------------- OMS / ERP pulls
def _dt(v: Any) -> datetime | None:
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None


@serialized
def pull_oms(db: Session, client: RestClient, connector_key: str = "sim-oms", by: str | None = "system") -> RunResult:
    t0 = time.perf_counter()
    run = begin_run(db, connector_key, "poll", by)
    try:
        items = list(client.paged("/oms/outages", {"state": "all"}))
        for i in range(0, len(items), 500):
            vals = [{"source": "OMS", "outage_id": o["outage_id"], "asset_id": o.get("asset_id"), "asset_type": o.get("asset_type"),
                     "feeder_id": o.get("feeder_id"), "substation_id": o.get("substation_id"), "scope_asset_id": o.get("scope_asset_id"),
                     "start_ts": _dt(o.get("start_ts")), "end_ts": _dt(o.get("end_ts")), "state": o.get("state"), "cause": o.get("cause"),
                     "restoration_method": o.get("restoration_method"), "affected_consumers": o.get("affected_consumers"),
                     "crew_status": o.get("crew_status"), "duration_s": o.get("duration_s"), "synced_at": utcnow()} for o in items[i:i + 500]]
            stmt = pg_insert(ExternalOutage).values(vals)
            db.execute(stmt.on_conflict_do_update(index_elements=["outage_id"], set_={c: stmt.excluded[c] for c in vals[0] if c not in ("outage_id", "source")}))
        db.commit()
        return end_run(db, run, RunResult(read=len(items), ok=len(items)), t0, client)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        return end_run(db, run, RunResult(error=f"{type(e).__name__}: {e}"), t0, client)


@serialized
def pull_erp(db: Session, client: RestClient, connector_key: str = "sim-erp", by: str | None = "system") -> RunResult:
    t0 = time.perf_counter()
    run = begin_run(db, connector_key, "poll", by)
    try:
        items = list(client.paged("/erp/work-orders"))
        for i in range(0, len(items), 500):
            vals = [{"wo_id": w["wo_id"], "asset_id": w.get("asset_id"), "kind": w.get("kind"), "description": w.get("description"),
                     "status": w.get("status"), "priority": w.get("priority"), "created_at": _dt(w.get("created_at")),
                     "closed_at": _dt(w.get("closed_at")), "est_cost": w.get("est_cost"), "synced_at": utcnow()} for w in items[i:i + 500]]
            stmt = pg_insert(ExternalWorkOrder).values(vals)
            db.execute(stmt.on_conflict_do_update(index_elements=["wo_id"], set_={c: stmt.excluded[c] for c in vals[0] if c != "wo_id"}))
        db.commit()
        return end_run(db, run, RunResult(read=len(items), ok=len(items)), t0, client)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        return end_run(db, run, RunResult(error=f"{type(e).__name__}: {e}"), t0, client)


# ---------------------------------------------------------------- orchestration
@serialized
def run_master_sync(db: Session, client: RestClient, systems: list[str] | None = None, by: str | None = "system") -> dict[str, Any]:
    """gis → ami → billing → assetmgmt (order matters: later steps need the assets created by earlier ones)."""
    want = systems or ["gis", "ami", "billing", "assetmgmt", "oms", "erp"]
    steps: list[tuple[str, Callable[[], RunResult]]] = []
    if "gis" in want:
        steps.append(("gis", lambda: sync_gis(db, client, by=by)))
    if "ami" in want:
        steps.append(("ami", lambda: sync_ami(db, client, by=by)))
    if "billing" in want:
        steps.append(("billing", lambda: sync_billing_consumers(db, client, by=by)))
        steps.append(("billing_bills", lambda: pull_bills(db, client, by=by)))
    if "assetmgmt" in want:
        steps.append(("assetmgmt", lambda: sync_assetmgmt(db, client, by=by)))
    if "oms" in want:
        steps.append(("oms", lambda: pull_oms(db, client, by=by)))
    if "erp" in want:
        steps.append(("erp", lambda: pull_erp(db, client, by=by)))
    out: dict[str, Any] = {}
    for name, fn in steps:
        r = fn()
        out[name] = {"status": r.status, "read": r.read, "ok": r.ok, "failed": r.failed, "error": r.error}
        if name == "gis" and r.status == "failed":
            break  # nothing downstream makes sense without the assets
    out["asset_count"] = db.scalar(select(func.count()).select_from(Asset).where(Asset.deleted_at.is_(None)))
    return out
