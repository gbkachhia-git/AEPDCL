"""DEV/TEST TOOL (not part of the product): load the live simulator's network + history into a main-app database so the
dashboard/asset UIs can be verified on the real default network before/without the Integration Hub.

    DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_dash \
    python tests/dash/dev_seed.py load            # master data + consumers + maintenance + history + latest
    python tests/dash/dev_seed.py follow          # keep telemetry_latest/telemetry fresh from the simulator (like the ingestion pipeline)

Production data flow is the Integration Hub (INTEG stream). This script only imports INTEG's pure mapping helper
(`build_gis_payload`) so both produce identical master data.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_dash")

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.core.deps import build_principal  # noqa: E402
from app.models.assets import Asset, MaintenanceRecord  # noqa: E402
from app.models.security import User  # noqa: E402
from app.modules.assets import bulk  # noqa: E402
from app.modules.integration.connectors.base import RestClient  # noqa: E402
from app.modules.integration.sync import build_gis_payload  # noqa: E402
from app.modules.telemetry import repository as repo  # noqa: E402

SIM = os.environ.get("SIM_BASE_URL", "http://127.0.0.1:8001/api/v1")
KEY = os.environ.get("SIM_API_KEY", "sim-demo-key-change-me")


def principal(db):
    return build_principal(db.scalar(select(User).where(User.username == "sysadmin")))


def load_master(db, client: RestClient) -> None:
    payload = build_gis_payload(client)
    res = bulk.bulk_upsert(db, principal(db), payload)
    db.commit()
    print("master:", {k: {kk: (len(vv) if kk == "errors" else vv) for kk, vv in v.items()} for k, v in res.items() if isinstance(v, dict)})
    cons = [{**{k: c.get(k) for k in ("consumer_id", "name", "category", "tariff", "connected_load_kw", "dt_id", "feeder_id", "substation_id", "meter_id", "status")}}
            for c in client.paged("/billing/consumers")]
    res = bulk.bulk_upsert(db, principal(db), {"source_system": "BILLING", "consumers": cons})
    db.commit()
    print("consumers:", {k: (len(v) if k == "errors" else v) for k, v in res["consumers"].items()})


def load_maintenance(db, client: RestClient) -> None:
    if db.scalar(select(MaintenanceRecord.id).limit(1)):
        print("maintenance: already present")
        return
    known = set(db.scalars(select(Asset.asset_id)))
    n = 0
    for m in client.paged("/assetmgmt/maintenance"):
        if m["asset_id"] not in known:
            continue
        st = {"done": "completed", "completed": "completed"}.get(m.get("status"), m.get("status") or "completed")
        ts = datetime.fromisoformat(m["ts"].replace("Z", "+00:00"))
        db.add(MaintenanceRecord(asset_id=m["asset_id"], ts=ts, kind=(m.get("kind") or "inspection")[:32], description=m.get("description"),
                                 status=st if st in ("planned", "in_progress", "completed", "cancelled") else "completed",
                                 performed_by=m.get("performed_by"), completed_at=ts if st == "completed" else None, created_by="sim-assetmgmt"))
        n += 1
    try:
        for w in client.paged("/erp/work-orders"):
            if w.get("asset_id") not in known:
                continue
            st = (w.get("status") or "").lower()
            if st in ("open", "planned", "scheduled", "in_progress", "assigned"):
                due = w.get("due_date") or w.get("planned_date")
                db.add(MaintenanceRecord(asset_id=w["asset_id"], kind=(w.get("type") or w.get("kind") or "corrective")[:32], description=w.get("description") or w.get("title"),
                                         status="in_progress" if st == "in_progress" else "planned", due_date=date.fromisoformat(due[:10]) if due else None,
                                         created_by="sim-erp"))
                n += 1
    except Exception as e:  # noqa: BLE001
        print("erp work orders skipped:", e)
    db.commit()
    print("maintenance rows:", n)


def load_history(db, client: RestClient) -> None:
    cov = client.get_json("/history/coverage")
    frm, to = cov["from"], cov["to"]
    total = 0
    t0 = time.time()
    for types, res in (("substation,power_transformer,distribution_transformer,feeder,solar_pv,bess", "15m"), ("smart_meter", "1h")):
        url = f"{SIM}/telemetry/history/export"
        batch: list[dict] = []
        with httpx.stream("GET", url, params={"asset_types": types, "from": frm, "to": to, "resolution": res, "format": "ndjson"},
                          headers={"X-API-Key": KEY}, timeout=600) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line.strip():
                    continue
                try:
                    batch.append(repo.normalize_message(json.loads(line)))
                except ValueError:
                    continue
                if len(batch) >= 20000:
                    total += repo.bulk_insert(db, batch)
                    batch = []
        total += repo.bulk_insert(db, batch)
        print(f"history {types[:28]}… @ {res}: cumulative inserted {total} ({time.time() - t0:.0f}s)")
    repo.rollup(db, "hourly", datetime.fromisoformat(frm.replace("Z", "+00:00")), datetime.fromisoformat(to.replace("Z", "+00:00")) + timedelta(hours=1))
    repo.rollup(db, "daily", datetime.fromisoformat(frm.replace("Z", "+00:00")), datetime.fromisoformat(to.replace("Z", "+00:00")) + timedelta(days=1))
    print("rollups done")


def sync_latest(db, client: RestClient, store: bool = False) -> int:
    items = client.get_json("/telemetry/latest")["items"]
    rows = [repo.normalize_message(i) for i in items]
    repo.upsert_latest(db, rows)
    if store:
        repo.bulk_insert(db, [r for r in rows if r["asset_type"] != "smart_meter"])
    return len(rows)


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "load"
    client = RestClient(SIM, KEY, timeout=120)
    db = SessionLocal()
    try:
        if cmd == "load":
            load_master(db, client)
            load_maintenance(db, client)
            load_history(db, client)
            print("latest rows:", sync_latest(db, client))
        elif cmd == "follow":
            i = 0
            while True:
                n = sync_latest(db, client, store=(i % 12 == 0))
                if i % 12 == 0:
                    print(time.strftime("%H:%M:%S"), "synced", n, flush=True)
                i += 1
                time.sleep(5)
        else:
            raise SystemExit(__doc__)
    finally:
        db.close()


if __name__ == "__main__":
    main()
