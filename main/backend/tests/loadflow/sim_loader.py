"""DEV/TEST support — load the *live simulator's* network and telemetry into a main-app database.

Production data reaches the platform through the Integration Hub (INTEG stream). This loader exists so the GRID-LF stream
can be developed and verified against the real simulator network independently of INTEG's progress. It uses only public
interfaces: the simulator's REST API (read) and the platform's bulk-upsert service + telemetry repository (write).

    python -m tests.loadflow.sim_loader --hours 48        (DATABASE_URL must point at the target DB)
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

SIM = os.environ.get("SIM_BASE_URL", "http://127.0.0.1:8001/api/v1")
KEY = os.environ.get("SIM_API_KEY", "sim-demo-key-change-me")
HIST_TYPES = "feeder,transformer,substation,solar_pv,bess"


def sim_get(path: str, **params: Any) -> Any:
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(f"{SIM}{path}" + (f"?{q}" if q else ""), headers={"X-API-Key": KEY})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def sim_stream(path: str, **params: Any) -> Iterator[dict]:
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{SIM}{path}?{q}", headers={"X-API-Key": KEY})
    with urllib.request.urlopen(req, timeout=600) as r:
        for line in r:
            line = line.strip()
            if line:
                yield json.loads(line)


def sim_assets() -> list[dict]:
    out: list[dict] = []
    for t in ("substation", "grid_source", "busbar", "power_transformer", "circuit_breaker", "isolator", "feeder", "switch",
              "distribution_transformer", "capacitor_bank", "solar_pv", "bess"):
        off = 0
        while True:
            r = sim_get("/network/assets", type=t, limit=500, offset=off)
            items = r["items"] if isinstance(r, dict) else r
            out += items
            if len(items) < 500:
                break
            off += 500
    return out


def _org_units(assets: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {"DISCOM-01": {"unit_id": "DISCOM-01", "name": "Synthetic DISCOM", "level": "discom", "parent_unit_id": None}}
    for a in assets:
        u = a.get("org_unit_id")
        if not u:
            continue
        parts = u.split("-")  # Z1-C1-D2-S1
        levels = ["zone", "circle", "division", "subdivision"]
        parent = "DISCOM-01"
        for i, lvl in enumerate(levels[: len(parts)]):
            uid = "-".join(parts[: i + 1])
            seen.setdefault(uid, {"unit_id": uid, "name": f"{lvl.title()} {uid}", "level": lvl, "parent_unit_id": parent})
            parent = uid
    return list(seen.values())


def build_payload() -> dict[str, Any]:
    assets = sim_assets()
    states = {s["asset_id"]: s.get("state") for s in (sim_get("/switching/switches", limit=1000).get("items") or [])}
    byid = {a["asset_id"]: a for a in assets}
    out_assets = []
    for a in assets:
        d = {k: a.get(k) for k in ("asset_id", "asset_type", "name", "substation_id", "feeder_id", "voltage_kv", "rated_kva", "rated_a",
                                   "lat", "lon", "status", "attrs")}
        d["org_unit"] = a.get("org_unit_id")
        d["parent_asset_id"] = a.get("parent_id")
        d["source_system"] = "sim-gis"
        d["attrs"] = {**(a.get("attrs") or {}), "sim_parent": a.get("parent_id")}
        if a["asset_type"] in ("circuit_breaker", "isolator", "switch"):
            d["switch_state"] = states.get(a["asset_id"]) or ("open" if (a.get("attrs") or {}).get("normally_open") else "closed")
        out_assets.append(d)
    topo = sim_get("/network/topology")
    conns: list[dict] = []
    for e in topo["edges"]:
        f, t, typ, via = e["from"], e["to"], e["type"], e.get("via")
        fa, ta = byid.get(f), byid.get(t)
        if not fa or not ta:
            continue
        if fa["asset_type"] in ("solar_pv", "bess"):
            conns.append({"from_asset_id": f, "to_asset_id": t, "connection_type": "der"})
            continue
        if fa["asset_type"] == "capacitor_bank":
            conns.append({"from_asset_id": t, "to_asset_id": f, "connection_type": "feeds"})
            continue
        if via:  # DT -(switch)- DT : the switch asset becomes an in-line device node
            ctype = "tie" if typ == "tie" else "feeds"  # platform rule matrix: DT->switch allows feeds/tie (not 'switch')
            no = bool(e.get("normally_open"))
            st = e.get("state") or ("open" if no else "closed")
            conns.append({"from_asset_id": f, "to_asset_id": via, "connection_type": ctype, "length_km": e.get("length_km"), "normally_open": no, "state": st})
            conns.append({"from_asset_id": via, "to_asset_id": t, "connection_type": ctype, "normally_open": no, "state": st})
        else:
            conns.append({"from_asset_id": f, "to_asset_id": t, "connection_type": "feeds", "length_km": e.get("length_km")})
    return {"source_system": "sim-gis", "org_units": _org_units(assets), "assets": out_assets, "connections": conns}


def load_network(client, headers: dict) -> dict:
    r = client.post("/api/v1/assets/bulk-upsert", json=build_payload(), headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def load_telemetry(db, hours: float = 48.0, step: str = "15m") -> dict[str, int]:
    """Latest + ``hours`` of history for DT / PTR / feeder / substation / solar / BESS into telemetry(+latest)."""
    from app.modules.telemetry import repository as repo

    now = datetime.now(timezone.utc)
    st = sim_get("/sim/status")
    try:
        now = datetime.fromisoformat(st["sim_time"].replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        pass
    frm = now - timedelta(hours=hours)
    rows: list[dict] = []
    n_hist = 0
    for env in sim_stream("/telemetry/history/export", asset_types=HIST_TYPES, to=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                          **{"from": frm.strftime("%Y-%m-%dT%H:%M:%SZ")}, resolution=step, format="ndjson"):
        try:
            rows.append(repo.normalize_message(env))
        except ValueError:
            continue
        if len(rows) >= 1000:  # repository.bulk_insert is a single multi-row INSERT: 41 cols x rows must stay < 65 535 bind params
            n_hist += repo.bulk_insert(db, rows)
            rows = []
    if rows:
        n_hist += repo.bulk_insert(db, rows)
    latest_rows = []
    for env in sim_get("/telemetry/latest", limit=5000).get("items", []):
        if env.get("asset_type") in ("distribution_transformer", "power_transformer", "feeder", "substation", "solar_pv", "bess"):
            try:
                latest_rows.append(repo.normalize_message(env))
            except ValueError:
                pass
    repo.bulk_insert(db, latest_rows)
    n_latest = repo.upsert_latest(db, latest_rows)
    return {"history_rows": n_hist, "latest_rows": n_latest}


def main() -> None:
    from fastapi.testclient import TestClient

    from app.core.db import SessionLocal
    from tests.loadflow.lf_dev_app import app

    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=48.0)
    ap.add_argument("--skip-network", action="store_true")
    args = ap.parse_args()
    with TestClient(app) as c:
        tok = c.post("/api/v1/auth/login", json={"username": "sysadmin", "password": os.environ.get("SEED_DEFAULT_PASSWORD", "Demo@12345")}).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        if not args.skip_network:
            res = load_network(c, h)
            print({k: ({kk: (vv if kk != "errors" else len(vv)) for kk, vv in v.items()} if isinstance(v, dict) else v) for k, v in res.items()})
            for k, v in res.items():
                if isinstance(v, dict) and v.get("errors"):
                    print("  first errors", k, v["errors"][:3])
        db = SessionLocal()
        try:
            print(load_telemetry(db, args.hours))
        finally:
            db.close()


if __name__ == "__main__":
    main()
