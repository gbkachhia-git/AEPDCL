"""Fixtures for the dashboard tests.

Run with its own database (the shared conftest reads TEST_DB_NAME at import time):

    TEST_DB_NAME=discom_main_test_dash  python -m pytest tests/dashboard -q

`net` builds a small but complete network and DETERMINISTIC telemetry as numpy/pandas arrays, inserts it through the real repository,
and returns the raw arrays so every test can compute its expectation INDEPENDENTLY of the service code (pandas, not the service's SQL).
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text

UTC = timezone.utc
STEP_MIN = 15
N_STEPS = 130  # 32.5 hours of 15-min samples (covers a full 24 h analysis window)


def _floor_hour(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


def _grid_end(now: datetime) -> datetime:
    """Newest sample time: minute :45 of the current (or previous) hour ⇒ the last hourly meter sample is 45 min older (exercises window truncation)."""
    end = _floor_hour(now) + timedelta(minutes=45)
    return end if end <= now else end - timedelta(hours=1)


class Net(SimpleNamespace):
    pass


# (asset_id, type, name, org unit key, substation, feeder, parent, kv, rated_kva, rated_a)
def _assets_def():
    A = []
    for sub, org in (("SS01", "Z1S"), ("SS02", "Z2S")):
        A.append((sub, "substation", f"Substation {sub}", org, sub, None, None, 33.0, None, None))
    ptr = [("PTR-SS01-1", "SS01", 10000), ("PTR-SS01-2", "SS01", 5000), ("PTR-SS02-1", "SS02", 8000)]
    for pid, sub, kva in ptr:
        A.append((pid, "power_transformer", f"{pid} 33/11 kV", "Z1S" if sub == "SS01" else "Z2S", sub, None, None, 33.0, float(kva), None))
    feeders = [("FDR-SS01-01", "SS01"), ("FDR-SS01-02", "SS01"), ("FDR-SS02-01", "SS02")]
    for fid, sub in feeders:
        A.append((fid, "feeder", f"{fid} 11 kV feeder", "Z1S" if sub == "SS01" else "Z2S", sub, fid, None, 11.0, 4000.0, 300.0))
    dts = [("DT-0001", "FDR-SS01-01", 500), ("DT-0002", "FDR-SS01-01", 200), ("DT-0003", "FDR-SS01-02", 315),
           ("DT-0004", "FDR-SS01-02", 100), ("DT-0005", "FDR-SS02-01", 630), ("DT-0006", "FDR-SS02-01", 400)]
    for did, fid, kva in dts:
        sub = "SS01" if fid.startswith("FDR-SS01") else "SS02"
        A.append((did, "distribution_transformer", f"{did} {kva} kVA", "Z1S" if sub == "SS01" else "Z2S", sub, fid, fid, 11.0, float(kva), None))
    for i in range(1, 13):
        did = f"DT-000{(i + 1) // 2}"
        fid = dict((d, f) for d, f, _ in dts)[did]
        sub = "SS01" if fid.startswith("FDR-SS01") else "SS02"
        A.append((f"MTR-{i:03d}", "smart_meter", f"Meter {i}", "Z1S" if sub == "SS01" else "Z2S", sub, fid, did, 0.415, None, None))
    A += [("SOL-01", "solar_pv", "Rooftop solar 1", "Z1S", "SS01", "FDR-SS01-01", "FDR-SS01-01", 11.0, 1000.0, None),
          ("SOL-02", "solar_pv", "Ground solar 2", "Z2S", "SS02", "FDR-SS02-01", "FDR-SS02-01", 11.0, 600.0, None),
          ("BESS-01", "bess", "BESS at SS01", "Z1S", "SS01", None, None, 11.0, 500.0, None),
          ("CB-SS01-01", "circuit_breaker", "CB feeder 1", "Z1S", "SS01", "FDR-SS01-01", None, 11.0, None, 400.0)]
    return A


def _series(k: np.ndarray, base: float, amp: float, period: float, phase: float = 0.0) -> np.ndarray:
    return base + amp * np.sin(2 * math.pi * k / period + phase)


@pytest.fixture()
def net(client, db, auth):  # noqa: C901 — one explicit builder keeps the arithmetic readable
    from app.models.assets import Asset, Consumer, MaintenanceRecord, OrgUnit
    from app.modules.telemetry import repository as repo

    for tbl in ("alert_events", "alert_comments", "alerts", "outage_affected", "outages"):  # not covered by the shared clean_network fixture
        db.execute(text(f"DELETE FROM {tbl}")) if db.execute(text("SELECT to_regclass(:n)"), {"n": f"public.{tbl}"}).scalar() else None
    db.commit()
    now = datetime.now(UTC).replace(microsecond=0)
    END = _grid_end(now)
    ts = [END - timedelta(minutes=STEP_MIN * (N_STEPS - 1 - i)) for i in range(N_STEPS)]
    k = np.arange(N_STEPS, dtype=float)
    dt_h = STEP_MIN / 60.0

    # ---------------------------------------------------------------- org + assets + consumers + maintenance
    units = {}
    for uid, name, level, parent in (("DISCOM-01", "Demo DISCOM", "discom", None), ("R1", "Region 1", "region", "DISCOM-01"), ("Z1", "Zone 1", "zone", "R1"), ("Z2", "Zone 2", "zone", "R1"),
                                     ("Z1S", "Subdivision Z1", "subdivision", "Z1"), ("Z2S", "Subdivision Z2", "subdivision", "Z2")):
        o = OrgUnit(unit_id=uid, name=name, level=level, parent_id=units[parent].id if parent else None)
        db.add(o)
        db.flush()
        units[uid] = o
    adef = _assets_def()
    for aid, typ, name, org, sub, fdr, parent, kv, kva, a in adef:
        db.add(Asset(asset_id=aid, asset_type=typ, name=name, org_unit_id=units[org].id, substation_id=sub, feeder_id=fdr, parent_asset_id=parent,
                     voltage_kv=kv, rated_kva=kva, rated_a=a, lat=23.0 + 0.001 * len(aid), lon=72.5, status="in_service",
                     attrs=({"rated_kw": 500.0} if typ == "bess" else None), health_score=90.0 if typ == "power_transformer" else None))
    for i in range(1, 13):
        did = f"DT-000{(i + 1) // 2}"
        fid = {x[0]: x[5] for x in adef if x[1] == "distribution_transformer"}[did]
        sub = "SS01" if fid.startswith("FDR-SS01") else "SS02"
        db.add(Consumer(consumer_id=f"CON-{i:03d}", name=f"Consumer {i}", category="residential", dt_id=did, feeder_id=fid, substation_id=sub, meter_id=f"MTR-{i:03d}", status="active"))
    db.add(Consumer(consumer_id="CON-X", name="Disconnected", category="residential", dt_id="DT-0001", feeder_id="FDR-SS01-01", substation_id="SS01", status="inactive"))
    today = date.today()
    for aid, st, due, kind in (("DT-0001", "planned", today - timedelta(days=2), "preventive"), ("PTR-SS01-1", "in_progress", today + timedelta(days=3), "corrective"),
                               ("DT-0005", "planned", today + timedelta(days=30), "inspection"), ("DT-0002", "completed", today - timedelta(days=9), "inspection")):
        db.add(MaintenanceRecord(asset_id=aid, status=st, due_date=due, kind=kind, description=f"{kind} on {aid}"))
    db.commit()

    # ---------------------------------------------------------------- deterministic telemetry arrays (15-min grid)
    S: dict[str, pd.DataFrame] = {}

    def add(aid: str, typ: str, p: np.ndarray, q: np.ndarray, v: np.ndarray, rated: float | None = None, freq: bool = False, extra: dict | None = None):
        s = np.hypot(p, q)
        reg = np.concatenate([[1000.0], 1000.0 + np.cumsum((p[1:] + p[:-1]) / 2 * dt_h)])  # register == trapezoid integral of p (plausible)
        df = pd.DataFrame({"ts": ts, "p": p, "q": q, "s": s, "v": v, "reg": reg})
        df["pf"] = np.where(s > 0, np.abs(p) / np.where(s > 0, s, 1), 1.0)
        if rated:
            df["loading"] = s / rated * 100.0
        if freq:
            df["freq"] = 50.0 + 0.02 * np.sin(k / 9.0)
        for kx, vx in (extra or {}).items():
            df[kx] = vx
        S[aid] = df

    # ---- energy chain: DT loads -> feeder = Σ DT / (1 - HV line loss) -> substation = Σ feeders / (1 - 2 % station loss); PTRs share the substation
    dt_def = {"DT-0001": (500, 300.0), "DT-0002": (200, 120.0), "DT-0003": (315, 250.0), "DT-0004": (100, 60.0), "DT-0005": (630, 380.0), "DT-0006": (400, 240.0)}
    dt_p = {did: _series(k, base, base * 0.2, 24, 0.4 * i) for i, (did, (kva, base)) in enumerate(dt_def.items())}
    dt_q = {did: _series(k, base * 0.3, base * 0.05, 24, 0.4 * i) for i, (did, (kva, base)) in enumerate(dt_def.items())}
    feeder_dts = {"FDR-SS01-01": ["DT-0001", "DT-0002"], "FDR-SS01-02": ["DT-0003", "DT-0004"], "FDR-SS02-01": ["DT-0005", "DT-0006"]}
    hv_loss = {"FDR-SS01-01": 0.05, "FDR-SS01-02": 0.20, "FDR-SS02-01": 0.08}  # FDR-SS01-02 is the loss hotspot (20 %)
    fd_p = {f: sum(dt_p[d] for d in ds) / (1 - hv_loss[f]) for f, ds in feeder_dts.items()}
    fd_q = {f: sum(dt_q[d] for d in ds) / (1 - hv_loss[f]) for f, ds in feeder_dts.items()}
    ss_p = {"SS01": (fd_p["FDR-SS01-01"] + fd_p["FDR-SS01-02"]) / 0.98, "SS02": fd_p["FDR-SS02-01"] / 0.98}
    ss_q = {"SS01": (fd_q["FDR-SS01-01"] + fd_q["FDR-SS01-02"]) / 0.98, "SS02": fd_q["FDR-SS02-01"] / 0.98}
    add("SS01", "substation", ss_p["SS01"], ss_q["SS01"], _series(k, 1.0, 0.01, 17), freq=True)
    add("SS02", "substation", ss_p["SS02"], ss_q["SS02"], _series(k, 1.002, 0.008, 13), freq=True)
    ptr_rated = {"PTR-SS01-1": 10000, "PTR-SS01-2": 5000, "PTR-SS02-1": 8000}
    ptr_p = {"PTR-SS01-1": ss_p["SS01"] * 0.7, "PTR-SS01-2": ss_p["SS01"] * 0.3, "PTR-SS02-1": ss_p["SS02"]}
    ptr_q = {"PTR-SS01-1": ss_q["SS01"] * 0.7, "PTR-SS01-2": ss_q["SS01"] * 0.3, "PTR-SS02-1": ss_q["SS02"]}
    for pid, pp in ptr_p.items():
        add(pid, "power_transformer", pp, ptr_q[pid], _series(k, 1.0, 0.005, 19), rated=ptr_rated[pid], extra={"temp": 55 + 10 * np.sin(k / 8)})
    for fid, fp in fd_p.items():
        add(fid, "feeder", fp, fd_q[fid], _series(k, 1.0, 0.006, 21), rated=4000)
    for did, (kva, base) in dt_def.items():
        add(did, "distribution_transformer", dt_p[did], dt_q[did], _series(k, 0.985, 0.004, 15), rated=kva)
    # DER
    sol = np.maximum(0, _series(k, 400, 380, 32, -1.2))
    add("SOL-01", "solar_pv", sol, sol * 0.0, _series(k, 1.0, 0.002, 23))
    add("SOL-02", "solar_pv", sol * 0.5, sol * 0.0, _series(k, 1.0, 0.002, 23))
    bp = _series(k, 0, 200, 16)  # + discharge / - charge
    bdf = pd.DataFrame({"ts": ts, "p": bp, "q": 0 * bp, "s": np.abs(bp), "v": 1.0, "pf": 1.0})
    dis = np.maximum(bp, 0)
    chg = np.maximum(-bp, 0)
    bdf["reg"] = np.concatenate([[500.0], 500.0 + np.cumsum((dis[1:] + dis[:-1]) / 2 * dt_h)])
    bdf["creg"] = np.concatenate([[200.0], 200.0 + np.cumsum((chg[1:] + chg[:-1]) / 2 * dt_h)])
    S["BESS-01"] = bdf
    # meters: HOURLY samples aligned to the hour
    mts = [t for t in ts if t.minute == 0]
    kh = np.arange(len(mts), dtype=float)
    M: dict[str, pd.DataFrame] = {}
    # consumer meters deliver ≈ 95 % of what the network takes in (import + DER + BESS discharge − BESS charge) ⇒ ≈ 5 % technical loss
    supply = S["SS01"].p.mean() + S["SS02"].p.mean() + S["SOL-01"].p.mean() + S["SOL-02"].p.mean() + dis.mean() - chg.mean()
    per_meter = 0.95 * supply / 12
    for i in range(1, 13):
        mp = _series(kh, per_meter * (0.9 + 0.2 * i / 12), per_meter * 0.08, 12, i * 0.3)
        reg = np.concatenate([[5000.0 * i], 5000.0 * i + np.cumsum((mp[1:] + mp[:-1]) / 2 * 1.0)])
        M[f"MTR-{i:03d}"] = pd.DataFrame({"ts": mts, "p": mp, "q": mp * 0.3, "v": 0.99, "reg": reg})
    JUMP_METER, JUMP_KWH = "MTR-003", 5000.0
    j = M[JUMP_METER].copy()
    j.loc[j.index >= 3, "reg"] += JUMP_KWH  # register jump in the middle of the series (history/live discontinuity, meter swap …)
    M[JUMP_METER] = j

    rows = []
    for aid, df in S.items():
        typ = next(t for a_, t, *_ in adef if a_ == aid)
        for _, r in df.iterrows():
            vals = {"p_kw": float(r.p), "q_kvar": float(r.q), "s_kva": float(r.s), "pf": float(r.pf), "v_pu": float(r.v), "energy_kwh": float(r.reg)}
            if "loading" in df:
                vals["loading_pct"] = float(r.loading)
            if "freq" in df:
                vals["freq_hz"] = float(r.freq)
            if "temp" in df:
                vals["temp_c"] = float(r.temp)
            if aid == "BESS-01":
                vals["energy_charged_kwh"] = float(r.creg)
            rows.append(repo.normalize_message({"asset_id": aid, "ts": r.ts, "asset_type": typ, "values": vals, "seq": 1}))
    for aid, df in M.items():
        for _, r in df.iterrows():
            rows.append(repo.normalize_message({"asset_id": aid, "ts": r.ts, "asset_type": "smart_meter",
                                                "values": {"p_kw": float(r.p), "q_kvar": float(r.q), "v_pu": 0.99, "energy_kwh": float(r.reg)}, "seq": 1}))
    repo.bulk_insert(db, rows)

    # ---------------------------------------------------------------- latest values (engineered operating states)
    over = {  # asset -> overrides of the latest reading
        "DT-0001": {"loading_pct": 112.0}, "DT-0002": {"loading_pct": 95.0, "v_pu": 0.93}, "DT-0003": {"loading_pct": 85.0, "v_pu": 1.07},
        "PTR-SS01-1": {"loading_pct": 101.5}, "FDR-SS02-01": {"v_pu": 0.0, "supply_ok": False, "loading_pct": 0.0},
        "DT-0005": {"v_pu": 0.0, "supply_ok": False, "loading_pct": 0.0}, "DT-0006": {"v_pu": 0.0, "supply_ok": False, "loading_pct": 0.0},
        "DT-0004": {"v_pu": 0.89, "loading_pct": 50.0},
    }
    lrows = []
    for aid, df in S.items():
        typ = next(t for a_, t, *_ in adef if a_ == aid)
        r = df.iloc[-1]
        vals = {"p_kw": float(r.p), "q_kvar": float(r.q), "s_kva": float(r.s), "pf": float(r.pf), "v_pu": float(r.v), "energy_kwh": float(r.reg)}
        if "loading" in df:
            vals["loading_pct"] = float(r.loading)
        if "freq" in df:
            vals["freq_hz"] = float(r.freq)
        if aid == "BESS-01":
            vals["energy_charged_kwh"] = float(r.creg)
        vals.update(over.get(aid, {}))
        lrows.append(repo.normalize_message({"asset_id": aid, "ts": r.ts, "asset_type": typ, "values": vals, "seq": 2}))
    for aid, df in M.items():
        r = df.iloc[-1]
        vals = {"p_kw": float(r.p), "v_pu": 0.99, "energy_kwh": float(r.reg), "comm_ok": True}
        if aid == "MTR-001":
            vals["v_pu"] = 0.94  # low-voltage warning at a consumer
        if aid == "MTR-006":
            vals["comm_ok"] = False
        if aid == "MTR-012":
            continue  # never reports
        lrows.append(repo.normalize_message({"asset_id": aid, "ts": END, "asset_type": "smart_meter", "values": vals, "seq": 2}))
    repo.upsert_latest(db, lrows)
    db.execute(text("UPDATE telemetry_latest SET last_seen_at = now() - interval '10 minutes' WHERE asset_id = 'MTR-005'"))  # stale
    db.commit()
    from app.modules.dashboard import insights
    from app.modules.dashboard.common import cache

    cache.clear()
    from app.modules.dashboard import service as _svc

    _svc.clear_range_cache()
    insights.reset()
    return Net(now=now, END=END, ts=ts, S=S, M=M, adef=adef, units=units, hours=mts, jump_meter=JUMP_METER, jump_kwh=JUMP_KWH, step_h=dt_h,
               headers=auth, over=over, latest_rows=lrows)


@pytest.fixture()
def api(client):
    """GET helper: api(path, role='viewer') -> parsed JSON (asserts 200 unless expect given)."""

    def _get(path: str, headers: dict, expect: int = 200):
        from app.modules.dashboard.common import cache

        cache.clear()
        from app.modules.dashboard import service as _svc

        _svc.clear_range_cache()
        r = client.get(path, headers=headers)
        assert r.status_code == expect, f"{path} -> {r.status_code} {r.text[:400]}"
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    return _get
