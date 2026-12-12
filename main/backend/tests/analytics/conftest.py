"""ANALYTICS test fixtures (real PostgreSQL). Run with its own DB so concurrent streams never collide:

    $env:TEST_DB_NAME = "discom_main_test_ana"; <venv>\\python.exe -m pytest tests/analytics -q

A deterministic mini network (constant powers => every energy register is an exact linear integral) lets each expected number
be calculated by hand in the test, independently of the implementation.
"""
from __future__ import annotations

import math
import os

os.environ.setdefault("INTEG_AUTOSTART", "false")      # never pull live simulator data into the test app
os.environ.setdefault("ANALYTICS_AUTOSTART", "false")  # no scheduler thread
os.environ.setdefault("ALERTS_WORKERS", "false")

from datetime import datetime, timedelta, timezone  # noqa: E402

import pytest  # noqa: E402

UTC = timezone.utc
BASE = datetime(2026, 3, 10, 0, 0, tzinfo=UTC)
HOURS_DATA = 30
Q_FACTOR = 0.3
LOSS = {"dt": 1.01, "feeder": 1.02, "sub": 1.005}
METER_KW = {"MTR-1": 100.0, "MTR-2": 50.0, "MTR-3": 80.0, "MTR-4": 60.0}
METER_DT = {"MTR-1": "DT-A1", "MTR-2": "DT-A1", "MTR-3": "DT-A2", "MTR-4": "DT-B1"}
DT_FEEDER = {"DT-A1": "FDR-A", "DT-A2": "FDR-A", "DT-B1": "FDR-B"}
SECTIONS = {"DT-A1": (2.0, 0.5), "DT-A2": (3.0, 0.5), "DT-B1": (1.0, 0.5)}   # length km, r ohm/km
V_FEEDER, V_DT = 11.0, 10.8


def expected_powers(outage: dict | None = None):
    """Constant powers [kW] per asset (no outage)."""
    p_dt = {}
    for d in DT_FEEDER:
        p_dt[d] = sum(METER_KW[m] for m in METER_KW if METER_DT[m] == d) * LOSS["dt"]
    p_f = {f: sum(p for d, p in p_dt.items() if DT_FEEDER[d] == f) * LOSS["feeder"] for f in ("FDR-A", "FDR-B")}
    p_sub = sum(p_f.values()) * LOSS["sub"]
    return p_dt, p_f, p_sub


@pytest.fixture(autouse=True)
def _ana_clean(client):
    from sqlalchemy import text

    from app.core.db import get_engine
    from app.modules.analytics import cache as C
    from app.modules.analytics import losses as L
    from app.modules.analytics import network as N

    def wipe():
        with get_engine().begin() as c:
            c.execute(text("TRUNCATE analytics_results"))
            c.execute(text("TRUNCATE billing_records"))
        L.clear_bundles(); N.clear_cache(); C.clear_all()

    wipe()
    yield
    wipe()


def _rows(aid, atype, ts_list, fn):
    return [{"asset_id": aid, "asset_type": atype, "ts": t, "quality": "good", "origin": "test", **fn(t)} for t in ts_list]


@pytest.fixture()
def mini(db):
    """Factory: build the mini network + telemetry (+billing). Returns a dict of handles; options inject faults."""
    from sqlalchemy import text

    from app.models.assets import Asset, AssetConnection, Consumer, OrgUnit
    from app.modules.telemetry import repository as repo

    def build(*, ratios=None, billing=True, outage_dt=None, outage_hours=(10, 16), reset_meter=None, solar=False, consumers=True, sub_attrs=None):
        z1 = OrgUnit(unit_id="Z1", name="Zone 1", level="zone")
        db.add(z1); db.flush()
        org = z1.id
        A = lambda aid, t, name, **kw: Asset(asset_id=aid, asset_type=t, name=name, org_unit_id=org, **kw)
        db.add_all([
            A("SS-T", "substation", "Substation T", voltage_kv=33, lat=23.0, lon=72.5, attrs={"zone": "Z1", **(sub_attrs or {})}),
            A("PTR-T1", "power_transformer", "PTR T1", substation_id="SS-T", voltage_kv=33, rated_kva=8000, attrs={"pfe_kw": 8.0, "pcu_kw": 44.0}),
            A("FDR-A", "feeder", "Feeder A", substation_id="SS-T", voltage_kv=11, lat=23.01, lon=72.51, attrs={"ptr_id": "PTR-T1"}),
            A("FDR-B", "feeder", "Feeder B", substation_id="SS-T", voltage_kv=11, lat=23.02, lon=72.52, attrs={"ptr_id": "PTR-T1"}),
        ])
        for d, f in DT_FEEDER.items():
            db.add(A(d, "distribution_transformer", d, substation_id="SS-T", feeder_id=f, parent_asset_id=f, voltage_kv=11, rated_kva=500, lat=23.03, lon=72.53,
                     attrs={"pfe_kw": 1.0, "pcu_kw": 5.0, "pos_in_feeder": 2 if d == "DT-A2" else 1, "n_consumers": sum(1 for m in METER_DT if METER_DT[m] == d)}))
        for m, d in METER_DT.items():
            db.add(A(m, "smart_meter", m, substation_id="SS-T", feeder_id=DT_FEEDER[d], parent_asset_id=d, voltage_kv=0.415, attrs={"consumer_id": "CON-" + m[-1]}))
        if solar:
            db.add_all([A("SOL-T", "solar_pv", "Solar T", substation_id="SS-T", feeder_id="FDR-A", attrs={"rated_kw": 100.0, "dt_id": "DT-A1"}),
                        A("BESS-T", "bess", "BESS T", substation_id="SS-T", attrs={"rated_kw": 50.0, "capacity_kwh": 200.0})])
        db.flush()
        db.add_all([AssetConnection(from_asset_id="FDR-A", to_asset_id="DT-A1", connection_type="feeds", length_km=2.0, r_ohm_per_km=0.5, x_ohm_per_km=0.3),
                    AssetConnection(from_asset_id="DT-A1", to_asset_id="DT-A2", connection_type="feeds", length_km=3.0, r_ohm_per_km=0.5, x_ohm_per_km=0.3),
                    AssetConnection(from_asset_id="FDR-B", to_asset_id="DT-B1", connection_type="feeds", length_km=1.0, r_ohm_per_km=0.5, x_ohm_per_km=0.3)])
        if consumers:
            for m in METER_DT:
                db.add(Consumer(consumer_id="CON-" + m[-1], meter_id=m, dt_id=METER_DT[m], feeder_id=DT_FEEDER[METER_DT[m]], substation_id="SS-T",
                                category="residential" if m != "MTR-4" else "commercial", connected_load_kw=500.0))
        db.commit()

        p_dt, p_f, p_sub = expected_powers()
        ht_times = [BASE + timedelta(minutes=7 + 15 * k) for k in range(HOURS_DATA * 4)]
        m_times = [BASE + timedelta(minutes=20 + 60 * k) for k in range(HOURS_DATA)]
        rows: list = []

        def reg(p, t, dead=None):
            """linear register p*kWh/h; `dead`=(h0,h1) freezes the register for that hour range."""
            h = (t - BASE).total_seconds() / 3600.0
            if dead:
                h0, h1 = dead
                h = h if h <= h0 else (h0 if h <= h1 else h - (h1 - h0))
            return p * h

        def ht(aid, atype, p, dead=None, **extra):
            q = Q_FACTOR * p
            def f(t):
                dd = dead and dead[0] <= (t - BASE).total_seconds() / 3600 <= dead[1]
                pp = 0.0 if dd else p
                return {"p_kw": pp, "q_kvar": Q_FACTOR * pp, "s_kva": math.hypot(pp, Q_FACTOR * pp), "energy_kwh": reg(p, t, dead), "loading_pct": 50.0, **extra}
            rows.extend(_rows(aid, atype, ht_times, f))

        ht("SS-T", "substation", p_sub)
        ht("PTR-T1", "power_transformer", sum(p_f.values()))
        for f_, p in p_f.items():
            ht(f_, "feeder", p, v_ll_kv=V_FEEDER)
        for d, p in p_dt.items():
            ht(d, "distribution_transformer", p, dead=outage_hours if d == outage_dt else None, v_hv_kv=V_DT)
        for m, p in METER_KW.items():
            def fm(t, p=p, m=m):
                e = reg(p, t)
                if reset_meter == m and (t - BASE).total_seconds() / 3600 > 12:
                    e = reg(p, t) - reg(p, BASE + timedelta(hours=12))  # counter restarted
                return {"p_kw": p, "energy_kwh": e}
            rows.extend(_rows(m, "smart_meter", m_times, fm))
        if solar:
            ht("SOL-T", "solar_pv", 50.0)
            def fb(t):
                h = (t - BASE).total_seconds() / 3600.0
                return {"p_kw": 10.0, "energy_kwh": 20.0 * h, "energy_charged_kwh": 10.0 * h}
            rows.extend(_rows("BESS-T", "bess", ht_times, fb))
        assert repo.bulk_insert(db, rows) == len(rows)

        month = (BASE + timedelta(hours=29)).astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m")
        if billing:
            ratios_ = {"MTR-1": 1.0, "MTR-2": 1.0, "MTR-3": 1.0, "MTR-4": 1.0, **(ratios or {})}
            for m, r in ratios_.items():
                db.execute(text("INSERT INTO billing_records (consumer_id, month, meter_id, category, dt_id, feeder_id, metered_kwh, billed_kwh, partial, synced_at) "
                                "VALUES (:c, :mo, :m, 'residential', :d, :f, 1000, :b, false, now())"),
                           {"c": "CON-" + m[-1], "mo": month, "m": m, "d": METER_DT[m], "f": DT_FEEDER[METER_DT[m]], "b": 1000.0 * r})
            db.commit()
        return {"month": month, "p_dt": p_dt, "p_f": p_f, "p_sub": p_sub}

    return build
