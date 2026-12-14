"""Deterministic, electrically coherent test dataset for AI-CORE (NLQ) tests.

6 substations (SS01-03 in Pune Zone = "Zone 1", SS04-06 in Baramati Zone = "Zone 2"; both under Pune Region) x 2 PTRs x 3 feeders x 4 DTs x 2 meters  (+3 solar plants),
5 days of 15-minute telemetry ending at a FIXED data clock (ANCHOR), so every expectation is reproducible.
Feeders/DTs deliberately have NO org_unit_id (like synced data may) so the substation fallback path is exercised.
Overrides at the anchor create known situations: DT-0003 overloaded (112.4 %), PTR-SS02-1 at 86 %, FDR-SS04-02 at 104 %.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import insert, text
from sqlalchemy.orm import Session

from app.models.assets import Asset, AssetConnection, Consumer, OrgUnit
from app.models.telemetry import Telemetry, TelemetryLatest

ANCHOR = datetime(2026, 11, 10, 6, 30, tzinfo=timezone.utc)  # = 12:00 IST on 10 Nov 2026 (the "data clock")
DAYS = 5
STEP_MIN = 15
IST = timedelta(hours=5, minutes=30)

OVERRIDES = {"DT-0003": 112.4, "PTR-SS02-1": 86.0, "FDR-SS04-02": 104.0}
STALE_METERS = [f"MTR-{i:06d}" for i in range(1, 13)]  # silent for 30 h


def build(db: Session) -> dict:
    rng = np.random.RandomState(42)
    # ---------------- org units
    units = [("DISCOM-01", "MSEDCL (synthetic demo)", "discom", None), ("R1", "Pune Region", "region", "DISCOM-01"),
             ("Z1", "Pune Zone", "zone", "R1"), ("Z2", "Baramati Zone", "zone", "R1"),
             ("Z1-C1", "Rastapeth Urban Circle", "circle", "Z1"), ("Z2-C1", "Baramati Circle", "circle", "Z2"),
             ("Z1-C1-D1", "Rastapeth Division", "division", "Z1-C1"), ("Z2-C1-D1", "Baramati Division", "division", "Z2-C1"),
             ("Z1-C1-D1-S1", "Shivajinagar Sub-division", "subdivision", "Z1-C1-D1"),
             ("Z2-C1-D1-S1", "Baramati Urban Sub-division", "subdivision", "Z2-C1-D1")]
    ids: dict[str, int] = {}
    for uid, name, level, parent in units:
        o = OrgUnit(unit_id=uid, name=name, level=level, parent_id=ids.get(parent) if parent else None)
        db.add(o)
        db.flush()
        ids[uid] = o.id

    assets: list[Asset] = []
    conns: list[AssetConnection] = []
    meta: dict[str, dict] = {}
    dt_n = 0
    mtr_n = 0
    for si in range(1, 7):
        ss = f"SS{si:02d}"
        org = ids["Z1-C1-D1-S1"] if si <= 3 else ids["Z2-C1-D1-S1"]
        assets.append(Asset(asset_id=ss, asset_type="substation", name=f"Substation {si:02d}", org_unit_id=org, substation_id=ss, voltage_kv=33, rated_kva=20000, lat=23.0 + si * 0.02, lon=72.5 + si * 0.02))
        meta[ss] = {"type": "substation", "feeders": []}
        for pi in (1, 2):
            assets.append(Asset(asset_id=f"PTR-{ss}-{pi}", asset_type="power_transformer", name=f"{ss} PTR {pi}", org_unit_id=org, substation_id=ss, voltage_kv=33, rated_kva=10000))
            meta[f"PTR-{ss}-{pi}"] = {"type": "power_transformer", "sub": ss}
        for fi in (1, 2, 3):
            fid = f"FDR-{ss}-{fi:02d}"
            assets.append(Asset(asset_id=fid, asset_type="feeder", name=f"Feeder {ss}-{fi:02d}", substation_id=ss, feeder_id=fid, voltage_kv=11, rated_a=110))
            meta[fid] = {"type": "feeder", "sub": ss, "idx": (si - 1) * 3 + fi - 1, "dts": []}
            meta[ss]["feeders"].append(fid)
            for _ in range(4):
                dt_n += 1
                did = f"DT-{dt_n:04d}"
                rated = int(rng.choice([200, 315, 500, 630]))
                assets.append(Asset(asset_id=did, asset_type="distribution_transformer", name=f"DT {dt_n}", substation_id=ss, feeder_id=fid, parent_asset_id=fid, voltage_kv=11, rated_kva=rated))
                meta[did] = {"type": "distribution_transformer", "sub": ss, "feeder": fid, "rated": rated}
                meta[fid]["dts"].append(did)
                conns.append(AssetConnection(from_asset_id=fid, to_asset_id=did, connection_type="feeds", length_km=0.5))
                for _m in range(2):
                    mtr_n += 1
                    mid = f"MTR-{mtr_n:06d}"
                    assets.append(Asset(asset_id=mid, asset_type="smart_meter", name=f"Meter {mtr_n}", substation_id=ss, feeder_id=fid, parent_asset_id=did, voltage_kv=0.433))
                    meta[mid] = {"type": "smart_meter"}
    for k, ss in ((1, "SS01"), (2, "SS03"), (3, "SS05")):
        assets.append(Asset(asset_id=f"SOL-{k:02d}", asset_type="solar_pv", name=f"Solar Plant {k}", substation_id=ss, voltage_kv=11, rated_kva=1000))
        meta[f"SOL-{k:02d}"] = {"type": "solar_pv"}
    db.add_all(assets)
    db.flush()
    db.add_all(conns)
    for i, a in enumerate([x for x in assets if x.asset_type == "smart_meter"]):
        db.add(Consumer(consumer_id=f"CON-{i + 1:06d}", name=f"Consumer {i + 1}", category=["residential", "commercial", "industrial", "agricultural"][i % 4],
                        connected_load_kw=20 + (i % 7) * 10, dt_id=a.parent_asset_id, feeder_id=a.feeder_id, substation_id=a.substation_id, meter_id=a.asset_id))
    db.flush()

    # ---------------- 15-minute history
    n = DAYS * 24 * 60 // STEP_MIN
    ts = [ANCHOR - timedelta(minutes=STEP_MIN * (n - 1 - i)) for i in range(n)]
    hl = np.array([((t + IST).hour + (t + IST).minute / 60.0) for t in ts])
    lf = 0.5 + 0.35 * np.exp(-(((hl - 20.5) / 2.2) ** 2)) + 0.2 * np.exp(-(((hl - 8.5) / 1.8) ** 2))
    lfn = lf / lf.max()
    series: dict[str, dict[str, np.ndarray]] = {}
    pf = 0.92
    for aid, m in meta.items():
        if m["type"] != "distribution_transformer":
            continue
        pk = float(rng.uniform(0.45, 0.95))
        load = 100 * pk * lfn * (1 + 0.015 * rng.randn(n))
        load = np.clip(load, 5, None)
        s = m["rated"] * load / 100
        p = s * pf
        series[aid] = {"loading_pct": load, "s_kva": s, "p_kw": p, "q_kvar": np.sqrt(np.maximum(s ** 2 - p ** 2, 0)), "pf": np.full(n, pf),
                       "temp_c": 40 + 0.45 * load + rng.randn(n) * 0.4, "energy_kwh": 10000 + np.cumsum(p * STEP_MIN / 60),
                       "v_pu": 1.0 - 0.06 * load / 100}
    for aid, m in meta.items():
        if m["type"] != "feeder":
            continue
        loss = 0.02 + 0.015 * (m["idx"] % 6)  # 2.0 % .. 9.5 % — known, distinct feeder losses
        p = sum(series[d]["p_kw"] for d in m["dts"]) * (1 + loss)
        s = p / 0.93
        i_avg = s / (np.sqrt(3) * 11)
        load = i_avg / 110 * 100
        v = 11.15 - 0.9 * load / 100 - 0.06 * (m["idx"] % 4)
        series[aid] = {"p_kw": p, "s_kva": s, "i_avg_a": i_avg, "loading_pct": load, "v_ll_kv": v, "v_pu": v / 11, "pf": np.full(n, 0.93),
                       "q_kvar": np.sqrt(np.maximum(s ** 2 - p ** 2, 0)), "energy_kwh": 50000 + np.cumsum(p * STEP_MIN / 60), "freq_hz": 50 + 0.02 * rng.randn(n)}
        m["loss"] = loss
    for aid, m in meta.items():
        if m["type"] == "power_transformer":
            feeders = meta[m["sub"]]["feeders"]
            p = sum(series[f]["p_kw"] for f in feeders) / 2
            s = p / 0.93
            series[aid] = {"p_kw": p, "s_kva": s, "loading_pct": s / 10000 * 100, "temp_c": 45 + 0.3 * (s / 10000 * 100) + rng.randn(n) * 0.3, "pf": np.full(n, 0.93)}
    for aid, m in meta.items():
        if m["type"] == "substation":
            p = sum(series[f]["p_kw"] for f in m["feeders"])
            s = p / 0.93
            series[aid] = {"p_kw": p, "s_kva": s, "loading_pct": s / 20000 * 100, "pf": np.full(n, 0.93), "freq_hz": 50 + 0.02 * rng.randn(n), "v_ll_kv": 11.05 + 0.02 * rng.randn(n), "v_pu": 1.0045 + 0.002 * rng.randn(n)}
    for k, aid in enumerate(("SOL-01", "SOL-02", "SOL-03")):
        irr = np.clip(900 * np.sin(np.pi * (hl - 6.5) / 12.0), 0, None)
        series[aid] = {"p_kw": 800 * irr / 1000, "irradiance_wm2": irr}

    # ---- overrides at the anchor (known situations)
    for aid, val in OVERRIDES.items():
        series[aid]["loading_pct"] = series[aid]["loading_pct"].copy()
        series[aid]["loading_pct"][-1] = val

    rows = []
    for aid, cols in series.items():
        for i in range(n):
            r = {"asset_id": aid, "ts": ts[i], "asset_type": meta[aid]["type"], "quality": "good", "origin": "simulator", "supply_ok": True, "comm_ok": True}
            for c, arr in cols.items():
                r[c] = float(arr[i])
            rows.append(r)
    for i in range(0, len(rows), 5000):
        db.execute(insert(Telemetry), rows[i:i + 5000])

    # ---------------- latest (+ meters, which only have a latest row)
    now = datetime.now(timezone.utc)
    latest = []
    for aid, cols in series.items():
        r = {"asset_id": aid, "ts": ts[-1], "asset_type": meta[aid]["type"], "quality": "good", "origin": "simulator", "received_at": now, "last_seen_at": now,
             "stale": False, "supply_ok": True, "comm_ok": True}
        for c, arr in cols.items():
            r[c] = float(arr[-1])
        latest.append(r)
    for aid, m in meta.items():
        if m["type"] == "smart_meter":
            seen = now - timedelta(hours=30) if aid in STALE_METERS else now - timedelta(minutes=2)
            latest.append({"asset_id": aid, "ts": ts[-1], "asset_type": "smart_meter", "quality": "good", "origin": "simulator", "received_at": seen, "last_seen_at": seen,
                           "stale": aid in STALE_METERS, "p_kw": 3.0, "v_r": 231.0, "comm_ok": aid not in STALE_METERS, "supply_ok": True})
    db.execute(insert(TelemetryLatest), latest)
    db.commit()

    # hourly/daily rollups (so the >72 h path uses telemetry_hourly)
    from app.modules.telemetry import repository as repo

    repo.rollup(db, "hourly", ts[0], ANCHOR + timedelta(hours=1))
    repo.rollup(db, "daily", ts[0], ANCHOR + timedelta(days=1))

    # ---------------- alerts + outages
    from app.modules.alerts.models import Alert

    def alert(aid, atype, cat, sev, state="open", hours_ago=2, title=None, sub=None, feeder=None):
        db.add(Alert(dedupe_key=f"{aid}|{cat}", category=cat, severity=sev, title=title or f"{cat} on {aid}", asset_id=aid, asset_type=atype, feeder_id=feeder, substation_id=sub,
                     state=state, raised_at=ANCHOR - timedelta(hours=hours_ago), first_seen_at=ANCHOR - timedelta(hours=hours_ago), last_seen_at=ANCHOR))

    alert("DT-0003", "distribution_transformer", "overloading", "critical", sub="SS01", feeder="FDR-SS01-01")
    alert("FDR-SS04-02", "feeder", "overloading", "high", sub="SS04")
    alert("FDR-SS02-01", "feeder", "undervoltage", "high", sub="SS02")
    alert("FDR-SS05-03", "feeder", "feeder_outage", "critical", state="resolved", hours_ago=30, sub="SS05")
    alert("MTR-000001", "smart_meter", "communication_failure", "medium", sub="SS01")
    alert("PTR-SS02-1", "power_transformer", "overloading", "medium", sub="SS02")
    db.commit()

    out = {"outages": "none"}
    try:
        from app.modules.outages.models import Outage, OutageAffected

        def outage(dt_id, when, state="restored"):
            o = Outage(kind="fault", root_asset_id=meta[dt_id]["feeder"], root_asset_type="feeder", feeder_id=meta[dt_id]["feeder"], substation_id=meta[dt_id]["sub"], state=state,
                       source="telemetry", fault_type="feeder_interruption", severity="high", started_at=when, detected_at=when, dt_count=1, meter_count=2, customers_affected=2)
            db.add(o)
            db.flush()
            db.add(OutageAffected(outage_id=o.id, asset_id=dt_id, asset_type="distribution_transformer", name=dt_id, consumers=2))

        for d in (1, 3, 5, 7, 9):  # DT-0010: 5 outages this month
            outage("DT-0010", ANCHOR - timedelta(days=d, hours=1))
        for d in (2, 4, 6, 8):  # DT-0020: 4 this month
            outage("DT-0020", ANCHOR - timedelta(days=d, hours=2))
        for d in (1, 5, 8):  # DT-0030: 3 (not more than three)
            outage("DT-0030", ANCHOR - timedelta(days=d, hours=3))
        outage("DT-0040", ANCHOR - timedelta(days=20))  # last month — excluded from "this month"
        db.commit()
        out["outages"] = "outages+outage_affected"
    except ImportError:
        pass
    return {"meta": meta, "units": ids, "anchor": ANCHOR, "n_steps": n, **out}
