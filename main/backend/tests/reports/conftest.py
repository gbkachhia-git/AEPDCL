"""Fixtures for the REPORTS test-suite.

Run on its own database (the shared conftest reads TEST_DB_NAME at import time, so streams never drop each other's DB):

    $env:TEST_DB_NAME = "discom_main_rep_test"
    <venv>\\python.exe -m pytest tests/reports -q

`net` builds a small but complete network with DETERMINISTIC telemetry (numpy arrays on a 15-min grid, 130 steps) and returns the raw
arrays, so every test computes its expectation INDEPENDENTLY of the report code (plain numpy/pandas on those arrays, or closed forms).
Engineered situations (all inside the window [ts[40], ts[100]] used by `WIN`):
  * FDR-SS01-02 voltage 0.93 pu on k=60..69 (under-warning, 10 samples) and 0.88 pu on k=70..74 (under-critical, 5 samples)
  * DT-0004 voltage 1.07 pu on k=90..95 (over-warning, 6) and 1.12 pu on k=96..97 (over-critical, 2)
  * DT-0005, DT-0006 and FDR-SS02-01 de-energised (0 pu) on k=50..59 (10 samples) — an OUTAGE, never a voltage violation
  * feeder energy = Σ child-DT energy ÷ (1 − loss) with loss 5 % / 20 % / 8 % (FDR-SS01-02 is the hotspot); substations add 2 % station loss
  * two outages: O1 (FDR-SS02-01, k=50→60, 4 consumers) and O2 (DT-0001, from k=80, still active, 2 consumers) ⇒ with N = 12 active consumers
    CI = 6, CML = 2·150 + 2·150 + 2·300 = 1 200 ⇒ SAIFI 0.5, SAIDI 100, CAIDI 200 (window end = ts[100])
"""
from __future__ import annotations

import math
import os
import tempfile

os.environ["REPORTS_DIR"] = tempfile.mkdtemp(prefix="discom_reports_test_")
os.environ["REPORTS_WORKERS"] = "false"
os.environ.setdefault("INTEG_AUTOSTART", "false")
os.environ.setdefault("ALERTS_WORKERS", "false")

from datetime import date, datetime, timedelta, timezone  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402

UTC = timezone.utc
STEP_MIN = 15
N_STEPS = 130
STEP_H = STEP_MIN / 60.0
WIN = (40, 100)  # inclusive sample indexes of the report window used by most tests


def _grid_end(now: datetime) -> datetime:
    end = now.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=45)
    return end if end <= now else end - timedelta(hours=1)


def _sin(k: np.ndarray, base: float, amp: float, period: float, phase: float = 0.0) -> np.ndarray:
    return base + amp * np.sin(2 * math.pi * k / period + phase)


DT_DEF = {"DT-0001": (250, 300.0, "FDR-SS01-01"), "DT-0002": (200, 120.0, "FDR-SS01-01"), "DT-0003": (315, 250.0, "FDR-SS01-02"),
          "DT-0004": (100, 60.0, "FDR-SS01-02"), "DT-0005": (630, 380.0, "FDR-SS02-01"), "DT-0006": (400, 240.0, "FDR-SS02-01")}
FEEDERS = {"FDR-SS01-01": ("SS01", 60.0, 0.05), "FDR-SS01-02": ("SS01", 30.0, 0.20), "FDR-SS02-01": ("SS02", 80.0, 0.08)}  # substation, rated A, HV loss fraction
PTR = {"PTR-SS01-1": ("SS01", 10000), "PTR-SS01-2": ("SS01", 5000), "PTR-SS02-1": ("SS02", 8000)}
CATS = ["residential", "commercial", "industrial", "agricultural"]


def wipe_extra(db) -> None:
    """Tables the shared `clean_network` does not touch."""
    names = ["alert_events", "alert_comments", "notifications", "alerts", "outage_affected", "outages", "lf_results", "lf_studies", "report_runs", "saved_reports", "report_schedules", "ai_proposals"]
    have = [n for n in names if db.execute(text("SELECT to_regclass(:n) IS NOT NULL"), {"n": f"public.{n}"}).scalar()]
    if have:
        db.execute(text("TRUNCATE " + ", ".join(have) + " RESTART IDENTITY CASCADE"))
        db.commit()


@pytest.fixture()
def net(client, db, auth):  # noqa: C901 — one explicit builder keeps the arithmetic readable
    from app.models.assets import Asset, Consumer, MaintenanceRecord, OrgUnit
    from app.modules.alerts.models import Alert
    from app.modules.outages.models import Outage, OutageAffected
    from app.modules.telemetry import repository as repo

    wipe_extra(db)
    now = datetime.now(UTC).replace(microsecond=0)
    END = _grid_end(now)
    ts = [END - timedelta(minutes=STEP_MIN * (N_STEPS - 1 - i)) for i in range(N_STEPS)]
    k = np.arange(N_STEPS, dtype=float)

    # ------------------------------------------------------------------ org + assets
    units = {}
    for uid, name, level, parent in (("DISCOM-01", "Demo DISCOM", "discom", None), ("R1", "Region 1", "region", "DISCOM-01"), ("Z1", "Zone 1", "zone", "R1"), ("Z2", "Zone 2", "zone", "R1"),
                                     ("Z1S", "Subdivision Z1", "subdivision", "Z1"), ("Z2S", "Subdivision Z2", "subdivision", "Z2")):
        o = OrgUnit(unit_id=uid, name=name, level=level, parent_id=units[parent].id if parent else None)
        db.add(o)
        db.flush()
        units[uid] = o
    org_of = {"SS01": "Z1S", "SS02": "Z2S"}
    A = []  # (id, type, name, substation, feeder, parent, kv, rated_kva, rated_a, rated_kw, commissioned, health)
    for s in ("SS01", "SS02"):
        A.append((s, "substation", f"Substation {s}", s, None, None, 33.0, None, None, None, None, None))
    for pid, (s, kva) in PTR.items():
        A.append((pid, "power_transformer", f"{pid} 33/11 kV", s, None, None, 33.0, float(kva), None, None, date(2005, 1, 1) if pid == "PTR-SS01-1" else None, 90.0 if pid == "PTR-SS01-1" else None))
    for fid, (s, ra, _) in FEEDERS.items():
        A.append((fid, "feeder", f"{fid} 11 kV feeder", s, fid, None, 11.0, None, ra, None, None, None))
    for did, (kva, _, fid) in DT_DEF.items():
        s = FEEDERS[fid][0]
        A.append((did, "distribution_transformer", f"{did} {kva} kVA", s, fid, fid, 11.0, float(kva), None, None, date(2015, 6, 1) if did == "DT-0001" else None,
                  {"DT-0002": 72.0, "DT-0003": 55.0}.get(did)))
    meter_dt = {}
    for i in range(1, 13):
        did = f"DT-000{(i + 1) // 2}"
        meter_dt[f"MTR-{i:03d}"] = did
        s = FEEDERS[DT_DEF[did][2]][0]
        A.append((f"MTR-{i:03d}", "smart_meter", f"Meter {i}", s, DT_DEF[did][2], did, 0.415, None, None, None, None, None))
    A += [("SOL-01", "solar_pv", "Rooftop solar 1", "SS01", "FDR-SS01-01", "FDR-SS01-01", 11.0, 1000.0, None, 1000.0, None, None),
          ("SOL-02", "solar_pv", "Ground solar 2", "SS02", "FDR-SS02-01", "FDR-SS02-01", 11.0, 600.0, None, 600.0, None, None),
          ("BESS-01", "bess", "BESS at SS01", "SS01", None, None, 11.0, 500.0, None, 500.0, None, None)]
    for aid, typ, name, sub, fdr, parent, kv, kva, ra, rkw, comm, hs in A:
        db.add(Asset(asset_id=aid, asset_type=typ, name=name, org_unit_id=units[org_of[sub]].id, substation_id=sub, feeder_id=fdr, parent_asset_id=parent, voltage_kv=kv, rated_kva=kva, rated_a=ra, rated_kw=rkw,
                     commissioned_on=comm, health_score=hs, lat=23.0 + 0.001 * len(aid), lon=72.5, status="in_service"))
    for i in range(1, 13):
        did = meter_dt[f"MTR-{i:03d}"]
        db.add(Consumer(consumer_id=f"CON-{i:03d}", name=f"Consumer {i}", category=CATS[i % 4], dt_id=did, feeder_id=DT_DEF[did][2], substation_id=FEEDERS[DT_DEF[did][2]][0], meter_id=f"MTR-{i:03d}", status="active"))
    db.add(Consumer(consumer_id="CON-X", name="Disconnected", category="residential", dt_id="DT-0001", feeder_id="FDR-SS01-01", substation_id="SS01", status="inactive"))
    today = date.today()
    for aid, st, due, kind in (("DT-0001", "planned", today - timedelta(days=2), "preventive"), ("PTR-SS01-1", "in_progress", today + timedelta(days=3), "corrective"),
                               ("DT-0005", "planned", today + timedelta(days=30), "inspection"), ("DT-0002", "completed", today - timedelta(days=9), "inspection")):
        db.add(MaintenanceRecord(asset_id=aid, status=st, due_date=due, kind=kind, description=f"{kind} on {aid}"))
    db.commit()

    # ------------------------------------------------------------------ telemetry arrays (independent ground truth)
    S: dict[str, pd.DataFrame] = {}

    def add(aid: str, typ: str, p: np.ndarray, q: np.ndarray, v: np.ndarray, rated_kva: float | None = None, rated_a: float | None = None, **extra):
        s = np.hypot(p, q)
        df = pd.DataFrame({"ts": ts, "p": p, "q": q, "s": s, "v": v})
        df["pf"] = np.where(s > 0, np.abs(p) / np.where(s > 0, s, 1), 1.0)
        if rated_kva:
            df["loading"] = s / rated_kva * 100.0
        if rated_a:
            df["i"] = s / (math.sqrt(3) * 11.0)
            df["loading"] = df["i"] / rated_a * 100.0
        for key, val in extra.items():
            df[key] = val
        df.attrs["type"] = typ
        S[aid] = df

    base_v = lambda: 1.0 + 0.004 * np.sin(k / 9.0)  # noqa: E731 — always inside the normal band
    dt_p = {d: _sin(k, base, base * 0.25, 96, 0.5 * i) for i, (d, (_, base, _f)) in enumerate(DT_DEF.items())}
    dt_q = {d: dt_p[d] * 0.3 for d in DT_DEF}
    fd_dts = {f: [d for d, (_, _, ff) in DT_DEF.items() if ff == f] for f in FEEDERS}
    fd_p = {f: sum(dt_p[d] for d in ds) / (1 - FEEDERS[f][2]) for f, ds in fd_dts.items()}
    fd_q = {f: sum(dt_q[d] for d in ds) / (1 - FEEDERS[f][2]) for f, ds in fd_dts.items()}
    ss_p = {s: sum(fd_p[f] for f in FEEDERS if FEEDERS[f][0] == s) / 0.98 for s in ("SS01", "SS02")}
    ss_q = {s: sum(fd_q[f] for f in FEEDERS if FEEDERS[f][0] == s) / 0.98 for s in ("SS01", "SS02")}
    freq = 50.0 + 0.02 * np.sin(k / 7.0)
    for s in ("SS01", "SS02"):
        add(s, "substation", ss_p[s], ss_q[s], base_v(), freq_hz=freq)
    for pid, (s, kva) in PTR.items():
        share = {"PTR-SS01-1": 0.7, "PTR-SS01-2": 0.3, "PTR-SS02-1": 1.0}[pid]
        add(pid, "power_transformer", ss_p[s] * share, ss_q[s] * share, base_v(), rated_kva=kva, temp=55 + 10 * np.sin(k / 8.0))
    v_f = {f: base_v() for f in FEEDERS}
    v_f["FDR-SS01-02"][60:70], v_f["FDR-SS01-02"][70:75] = 0.93, 0.88
    v_f["FDR-SS02-01"][50:60] = 0.0
    for f, (s, ra, _) in FEEDERS.items():
        add(f, "feeder", fd_p[f], fd_q[f], v_f[f], rated_a=ra)
    v_d = {d: 0.985 + 0.004 * np.sin(k / 15.0) for d in DT_DEF}
    v_d["DT-0004"][90:96], v_d["DT-0004"][96:98] = 1.07, 1.12
    for d in ("DT-0005", "DT-0006"):
        v_d[d][50:60] = 0.0
    for d, (kva, _, f) in DT_DEF.items():
        add(d, "distribution_transformer", dt_p[d], dt_q[d], v_d[d], rated_kva=kva, temp=60 + 15 * np.sin(k / 10.0 + 0.3))
    sol = np.maximum(0, _sin(k, 400, 380, 96, -1.2))
    add("SOL-01", "solar_pv", sol, sol * 0.0, base_v(), irr=np.maximum(0, _sin(k, 500, 480, 96, -1.2)), avail=np.full(N_STEPS, 98.0))
    add("SOL-02", "solar_pv", sol * 0.5, sol * 0.0, base_v(), irr=np.maximum(0, _sin(k, 500, 480, 96, -1.2)), avail=np.full(N_STEPS, 96.0))
    bp = _sin(k, 0, 200, 64)  # + discharge / − charge
    add("BESS-01", "bess", bp, bp * 0.0, base_v(), soc=60 + 30 * np.sin(k / 12.0))
    # reverse flow (DER export > local demand) on FDR-SS02-01 for k=45..54 (inside WIN). Its loss figure is therefore checked against the
    # arrays, not the closed form; FDR-SS01-01 / FDR-SS01-02 keep exact 5 % / 20 % losses.
    S["FDR-SS02-01"].loc[45:54, "p"] = -150.0
    # meters: hourly samples; each meter carries 0.9 of half of its DT's power (⇒ DT→meter gap ≈ 10 %)
    mts_idx = [i for i, t in enumerate(ts) if t.minute == 0]
    M: dict[str, pd.DataFrame] = {}
    for m, d in meter_dt.items():
        mp = dt_p[d][mts_idx] * 0.45
        M[m] = pd.DataFrame({"ts": [ts[i] for i in mts_idx], "p": mp})

    rows = []
    for aid, df in S.items():
        typ = df.attrs["type"]
        for r in df.itertuples():
            vals = {"p_kw": float(r.p), "q_kvar": float(r.q), "s_kva": float(r.s), "pf": float(r.pf), "v_pu": float(r.v)}
            if "loading" in df:
                vals["loading_pct"] = float(r.loading)
            if "i" in df:
                vals["i_avg_a"] = float(r.i)
            if "freq_hz" in df:
                vals["freq_hz"] = float(r.freq_hz)
            if "temp" in df:
                vals["temp_c"] = float(r.temp)
            if "irr" in df:
                vals["irradiance_wm2"], vals["availability_pct"] = float(r.irr), float(r.avail)
            if "soc" in df:
                vals["soc_pct"] = float(r.soc)
            rows.append(repo.normalize_message({"asset_id": aid, "ts": r.ts, "asset_type": typ, "values": vals, "seq": 1}))
    for aid, df in M.items():
        for r in df.itertuples():
            rows.append(repo.normalize_message({"asset_id": aid, "ts": r.ts, "asset_type": "smart_meter", "values": {"p_kw": float(r.p), "v_pu": 0.99}, "seq": 1}))
    repo.bulk_insert(db, rows)
    over = {"DT-0001": {"loading_pct": 112.0}, "DT-0002": {"v_pu": 0.93, "loading_pct": 95.0}, "PTR-SS01-1": {"loading_pct": 101.5}, "DT-0005": {"v_pu": 0.0, "loading_pct": 0.0}}
    lrows = []
    for aid, df in S.items():
        r = df.iloc[-1]
        vals = {"p_kw": float(r.p), "q_kvar": float(r.q), "s_kva": float(r.s), "v_pu": float(r.v)}
        if "loading" in df:
            vals["loading_pct"] = float(r.loading)
        vals.update(over.get(aid, {}))
        lrows.append(repo.normalize_message({"asset_id": aid, "ts": r.ts, "asset_type": df.attrs["type"], "values": vals, "seq": 2, "origin": "simulator"}))
    repo.upsert_latest(db, lrows)
    db.commit()

    # ------------------------------------------------------------------ alerts + outages
    def alert(cat, sev, aid, typ, k_idx, **kw):
        a = Alert(dedupe_key=f"{aid}|{cat}", category=cat, severity=sev, peak_severity=sev, title=f"{cat} on {aid}", asset_id=aid, asset_type=typ, asset_name=aid, raised_at=ts[k_idx], first_seen_at=ts[k_idx],
                  last_seen_at=ts[k_idx], **kw)
        db.add(a)
        return a

    alert("undervoltage", "high", "FDR-SS01-02", "feeder", 65, source="rule", data_class="measured", metric="v_pu", value=0.93, threshold=0.95, feeder_id="FDR-SS01-02", substation_id="SS01")
    alert("overvoltage", "medium", "DT-0004", "distribution_transformer", 92, source="rule", data_class="measured", metric="v_pu", value=1.07, threshold=1.05, feeder_id="FDR-SS01-02", substation_id="SS01")
    alert("overloading", "critical", "DT-0001", "distribution_transformer", 70, source="rule", data_class="measured", feeder_id="FDR-SS01-01", substation_id="SS01")
    alert("predicted_overload", "medium", "DT-0001", "distribution_transformer", 85, source="analytics", data_class="forecast", feeder_id="FDR-SS01-01", substation_id="SS01")
    alert("abnormal_consumption", "low", "FDR-SS01-01", "feeder", 90, source="analytics", data_class="ai_inferred", feeder_id="FDR-SS01-01", substation_id="SS01")
    alert("overloading", "high", "DT-0005", "distribution_transformer", 45, source="rule", data_class="measured", feeder_id="FDR-SS02-01", substation_id="SS02")
    alert("overloading", "low", "DT-0002", "distribution_transformer", 5, source="rule", data_class="measured", feeder_id="FDR-SS01-01", substation_id="SS01")  # outside WIN
    db.flush()
    o1 = Outage(kind="fault", root_asset_id="FDR-SS02-01", root_asset_type="feeder", feeder_id="FDR-SS02-01", substation_id="SS02", state="restored", source="telemetry", fault_type="feeder_interruption",
                started_at=ts[50], detected_at=ts[50], restored_at=ts[60], duration_min=150.0, customers_affected=4, dt_count=2, lost_load_kw=500.0, restoration_method="source_restored", org_unit_id=units["Z2S"].id)
    o2 = Outage(kind="fault", root_asset_id="DT-0001", root_asset_type="distribution_transformer", feeder_id="FDR-SS01-01", substation_id="SS01", state="active", source="telemetry", fault_type="transformer_failure",
                started_at=ts[80], detected_at=ts[80], customers_affected=2, dt_count=1, lost_load_kw=300.0, org_unit_id=units["Z1S"].id)
    db.add_all([o1, o2])
    db.flush()
    db.add_all([OutageAffected(outage_id=o1.id, asset_id="DT-0005", asset_type="distribution_transformer", consumers=2, restored_at=ts[60]),
                OutageAffected(outage_id=o1.id, asset_id="DT-0006", asset_type="distribution_transformer", consumers=2, restored_at=ts[60]),
                OutageAffected(outage_id=o2.id, asset_id="DT-0001", asset_type="distribution_transformer", consumers=2, restored_at=None)])
    db.commit()
    from app.core.deps import clear_principal_cache, clear_scope_cache

    clear_scope_cache()
    clear_principal_cache()
    yield SimpleNamespace(ts=ts, END=END, S=S, M=M, units=units, headers=auth, win=(ts[WIN[0]], ts[WIN[1]]), meter_dt=meter_dt, dt_def=DT_DEF, feeders=FEEDERS, ptr=PTR, now=now,
                          fd_dts=fd_dts, k=k, ids=[a[0] for a in A])
    db.rollback()
    wipe_extra(db)


# ------------------------------------------------------------------------------------------------ API helpers
def window_params(net, **extra) -> dict:
    a, b = net.win
    p = {"range": "custom", "from": a.isoformat(), "to": b.isoformat(), "scope_type": "network", "options": {}}
    p.update(extra)
    return p


@pytest.fixture()
def preview(client, net):
    def _p(report_id: str, role: str = "sysadmin", expect: int = 200, **kw):
        body = {"report_id": report_id, "params": window_params(net, **kw)}
        r = client.post("/api/v1/reports/preview", json=body, headers=net.headers[role])
        assert r.status_code == expect, f"{report_id}: {r.status_code} {r.text[:500]}"
        return r.json() if expect == 200 else r

    return _p


@pytest.fixture()
def generate(client, net):
    def _g(report_id: str, fmt: str = "pdf", role: str = "sysadmin", expect: int = 200, **kw):
        body = {"report_id": report_id, "format": fmt, "params": window_params(net, **kw)}
        r = client.post("/api/v1/reports/generate", json=body, headers=net.headers[role])
        assert r.status_code == expect, f"{report_id}/{fmt}: {r.status_code} {r.text[:500]}"
        return r

    return _g


def kpi_map(prev: dict) -> dict:
    return {k["metric"]: k["value"] for k in prev["kpis"]}


def table(prev: dict, title_start: str) -> dict:
    for s in prev["sections"]:
        if s["type"] == "table" and s["title"].startswith(title_start):
            return s
    raise AssertionError(f"no table starting with {title_start!r}; have {[s['title'] for s in prev['sections'] if s['type'] == 'table']}")


def rows_by(tbl: dict, key: str) -> dict:
    return {r[key]: r for r in tbl["rows"]}


def trap(ts, p, i0, i1, max_gap_h=2.0, sign=None):
    """Reference trapezoid kWh over samples i0..i1 inclusive (independent implementation)."""
    tot = 0.0
    for i in range(i0, i1):
        dt = (ts[i + 1] - ts[i]).total_seconds() / 3600.0
        if dt <= 0 or dt > max_gap_h:
            continue
        a, b = p[i], p[i + 1]
        if sign == "pos":
            a, b = max(a, 0), max(b, 0)
        elif sign == "neg":
            a, b = max(-a, 0), max(-b, 0)
        tot += (a + b) / 2 * dt
    return tot
