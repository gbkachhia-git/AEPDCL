"""Telemetry storage layer + read APIs (real Postgres)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.modules.telemetry import repository as repo
from tests.factories import load_sample_network

API = "/api/v1"
T0 = datetime(2026, 11, 10, 12, 0, 0, tzinfo=timezone.utc)


def env(asset_id, ts, seq=None, atype="feeder", **values):
    return {"msg_id": "x", "seq": seq, "ts": ts.isoformat().replace("+00:00", "Z"), "source": "SIM-SCADA", "asset_id": asset_id,
            "asset_type": atype, "quality": "good", "values": values}


@pytest.fixture()
def net(client, auth, clean_network):
    return load_sample_network(client, auth["sysadmin"])


def test_normalize_message_maps_columns_coerces_types_and_keeps_extras():
    row = repo.normalize_message(env("FDR-SS01-01", T0, 7, p_kw="1500.5", loading_pct=82, supply_ok=1, tap_pos="3", bus_voltages_kv={"BUS-A": 11.02}, mode="x"))
    assert row["p_kw"] == 1500.5 and row["loading_pct"] == 82.0 and row["supply_ok"] is True and row["tap_pos"] == 3
    assert row["ts"] == T0 and row["origin"] == "SIM-SCADA" and row["seq"] == 7 and row["v_pu"] is None
    assert row["extra"] == {"bus_voltages_kv": {"BUS-A": 11.02}, "mode": "x"}
    with pytest.raises(ValueError):
        repo.normalize_message({"asset_id": "x"})


def test_bulk_insert_is_idempotent(db, clean_network):
    rows = [repo.normalize_message(env("FDR-SS01-01", T0 + timedelta(seconds=i), i, p_kw=1000 + i)) for i in range(10)]
    assert repo.bulk_insert(db, rows) == 10
    assert repo.bulk_insert(db, rows) == 0                       # duplicates (asset_id, ts) ignored
    more = rows[5:] + [repo.normalize_message(env("FDR-SS01-01", T0 + timedelta(seconds=99), 99, p_kw=1))]
    assert repo.bulk_insert(db, more) == 1
    assert repo.coverage(db)["rows"] == 11


def test_upsert_latest_merges_partial_messages_and_ignores_out_of_order(db, clean_network):
    r1 = repo.normalize_message(env("DT-0001", T0, 1, atype="distribution_transformer", p_kw=300, loading_pct=60, temp_c=55))
    repo.upsert_latest(db, [r1])
    # partial message (only temp) must not erase p_kw / loading
    r2 = repo.normalize_message(env("DT-0001", T0 + timedelta(seconds=5), 2, atype="distribution_transformer", temp_c=57))
    repo.upsert_latest(db, [r2])
    item = repo.latest(db, asset_ids=["DT-0001"])[0]
    assert item["values"]["p_kw"] == 300 and item["values"]["temp_c"] == 57 and item["seq"] == 2
    # an older message (history replay / reordering) must not regress the latest
    r_old = repo.normalize_message(env("DT-0001", T0 - timedelta(minutes=5), 0, atype="distribution_transformer", p_kw=1, temp_c=1))
    repo.upsert_latest(db, [r_old])
    assert repo.latest(db, asset_ids=["DT-0001"])[0]["values"]["temp_c"] == 57
    # several messages for one asset in a single batch: newest wins, no 'row affected twice' error
    batch = [repo.normalize_message(env("DT-0002", T0 + timedelta(seconds=i), i, atype="distribution_transformer", p_kw=i)) for i in (3, 1, 2)]
    repo.upsert_latest(db, batch)
    assert repo.latest(db, asset_ids=["DT-0002"])[0]["values"]["p_kw"] == 3


def test_latest_staleness_uses_configurable_threshold(db, clean_network):
    from sqlalchemy import update

    from app.models.telemetry import TelemetryLatest

    repo.upsert_latest(db, [repo.normalize_message(env("FDR-1", T0, 1, p_kw=1)), repo.normalize_message(env("FDR-2", T0, 2, p_kw=2))])
    assert not any(i["stale"] for i in repo.latest(db))
    db.execute(update(TelemetryLatest).where(TelemetryLatest.asset_id == "FDR-2").values(last_seen_at=datetime.now(timezone.utc) - timedelta(seconds=600)))
    db.commit()
    by = {i["asset_id"]: i for i in repo.latest(db)}
    assert by["FDR-2"]["stale"] is True and by["FDR-2"]["age_s"] >= 600 and by["FDR-1"]["stale"] is False
    assert repo.mark_stale(db) == 1


def _seed_series(db, aid="FDR-SS01-01", minutes=120, atype="feeder"):
    rows = []
    for m in range(minutes):
        ts = T0 + timedelta(minutes=m)
        rows.append(repo.normalize_message(env(aid, ts, m, atype=atype, p_kw=1000 + m, v_pu=1.0 - m / 10000, energy_kwh=100 + m * 10.0, comm_ok=True)))
    repo.bulk_insert(db, rows)
    return rows


def test_series_buckets_aggregates_and_cumulative_registers(db, clean_network):
    _seed_series(db)
    f, t = T0, T0 + timedelta(hours=2)
    raw = repo.series(db, "FDR-SS01-01", ["p_kw"], f, t, "raw")
    assert raw["count"] == 120 and raw["points"][0]["p_kw"] == 1000 and raw["data_class"] == "measured"
    b15 = repo.series(db, "FDR-SS01-01", ["p_kw", "energy_kwh"], f, t, "15m")
    assert b15["count"] == 8 and b15["bucket"] == "15m"
    p0 = b15["points"][0]
    assert p0["p_kw"] == pytest.approx(sum(1000 + m for m in range(15)) / 15)     # AVG for instantaneous values
    assert p0["energy_kwh"] == pytest.approx(100 + 14 * 10.0)                       # MAX for cumulative registers
    mm = repo.series(db, "FDR-SS01-01", ["p_kw"], f, t, "1h", minmax=True)
    assert mm["points"][0]["p_kw_min"] == 1000 and mm["points"][0]["p_kw_max"] == 1059 and mm["count"] == 2
    bl = repo.series(db, "FDR-SS01-01", ["comm_ok"], f, t, "1h")
    assert bl["points"][0]["comm_ok"] is True                                       # booleans stay booleans
    assert repo.series(db, "FDR-SS01-01", ["p_kw"], f, t, "auto")["bucket"] == "5m"                  # 2 h span → 5 m buckets
    assert repo.auto_bucket(T0, T0 + timedelta(minutes=10)) == "raw" and repo.auto_bucket(T0, T0 + timedelta(days=1)) == "15m"
    assert repo.auto_bucket(T0, T0 + timedelta(days=7)) == "1h" and repo.auto_bucket(T0, T0 + timedelta(days=90)) == "1d"
    with pytest.raises(Exception) as e:
        repo.series(db, "FDR-SS01-01", ["p_kw; drop table users"], f, t, "raw")        # field whitelist → no SQL injection
    assert "unknown" in str(e.value).lower() or "Unknown" in str(getattr(e.value, "message", ""))
    with pytest.raises(Exception):
        repo.series(db, "FDR-SS01-01", ["p_kw"], f, t, "7m")


def test_compare_aligns_buckets_across_assets(db, clean_network):
    _seed_series(db, "FDR-SS01-01")
    _seed_series(db, "FDR-SS01-02")
    c = repo.compare(db, ["FDR-SS01-01", "FDR-SS01-02", "FDR-NONE"], "p_kw", T0, T0 + timedelta(hours=2), "1h")
    assert [s["asset_id"] for s in c["series"]] == ["FDR-SS01-01", "FDR-SS01-02", "FDR-NONE"]
    assert len(c["series"][0]["points"]) == 2 and len(c["series"][1]["points"]) == 2 and c["series"][2]["points"] == []


def test_rollups_hourly_and_daily_are_correct_and_idempotent(db, clean_network):
    _seed_series(db, minutes=180)       # 3 hours: 12:00–14:59, energy +10 kWh per minute
    n = repo.rollup(db, "hourly", T0, T0 + timedelta(hours=3))
    assert n == 3
    from sqlalchemy import select

    from app.models.telemetry import TelemetryDaily, TelemetryHourly

    rows = db.scalars(select(TelemetryHourly).where(TelemetryHourly.asset_id == "FDR-SS01-01").order_by(TelemetryHourly.bucket)).all()
    assert [r.n_samples for r in rows] == [60, 60, 60] and rows[0].bucket == T0
    assert rows[0].avg_p_kw == pytest.approx(1029.5) and rows[0].max_p_kw == 1059 and rows[0].min_p_kw == 1000
    # delta across bucket boundary uses the previous bucket's last register value: 10 kWh * 60 min = 600 per full hour
    assert rows[1].energy_kwh_delta == pytest.approx(600.0) and rows[2].energy_kwh_delta == pytest.approx(600.0)
    assert rows[0].energy_kwh_delta == pytest.approx(590.0)                          # first bucket: max-min (59 intervals)
    assert repo.rollup(db, "hourly", T0, T0 + timedelta(hours=3)) == 3                 # re-run: upsert, no duplicates
    assert db.query(TelemetryHourly).count() == 3
    repo.rollup(db, "daily", T0, T0 + timedelta(days=1))
    d = db.scalars(select(TelemetryDaily)).all()
    assert len(d) == 1 and d[0].n_samples == 180 and d[0].bucket == datetime(2026, 11, 10, tzinfo=timezone.utc)
    with pytest.raises(Exception):
        repo.rollup(db, "weekly", T0, T0 + timedelta(days=1))


def test_resolve_range_and_time_anchor(db, clean_network):
    f, t = repo.resolve_range(db, "1h", None, None)
    assert (t - f) == timedelta(hours=1)
    f, t = repo.resolve_range(db, None, T0, T0 + timedelta(minutes=30))
    assert (f, t) == (T0, T0 + timedelta(minutes=30))
    with pytest.raises(Exception):
        repo.resolve_range(db, "3y", None, None)
    with pytest.raises(Exception):
        repo.resolve_range(db, None, T0, T0 - timedelta(hours=1))
    # simulator running ahead of wall-clock: relative ranges anchor on the newest telemetry timestamp
    future = datetime.now(timezone.utc) + timedelta(days=2)
    repo.upsert_latest(db, [repo.normalize_message(env("FDR-F", future, 1, p_kw=1))])
    assert repo.time_anchor(db) == future


# ------------------------------------------------------------------ HTTP API
def test_latest_series_compare_api_with_permissions(client, auth, net, db):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = []
    for aid, atype, p in (("FDR-SS01-01", "feeder", 1200), ("FDR-SS01-02", "feeder", 800), ("DT-0001", "distribution_transformer", 300)):
        for m in range(30):
            rows.append(repo.normalize_message(env(aid, now - timedelta(minutes=29 - m), m, atype=atype, p_kw=p + m, v_pu=0.99, loading_pct=70.0)))
    repo.bulk_insert(db, rows)
    repo.upsert_latest(db, rows)
    h = auth["operator"]
    lat = client.get(f"{API}/telemetry/latest", headers=h, params={"asset_type": "feeder"}).json()
    assert lat["total"] == 2 and lat["data_class"] == "measured" and lat["items"][0]["name"] == "Feeder 01"
    assert lat["items"][0]["values"]["p_kw"] == 1229
    one = client.get(f"{API}/telemetry/latest", headers=h, params={"asset_ids": "DT-0001", "substation_id": "SS01"}).json()
    assert [i["asset_id"] for i in one["items"]] == ["DT-0001"]
    s = client.get(f"{API}/telemetry/series", headers=h, params={"asset_id": "FDR-SS01-01", "fields": "p_kw,v_pu", "range": "1h", "bucket": "5m"}).json()
    assert s["bucket"] == "5m" and s["count"] >= 5 and set(s["points"][0]) == {"ts", "p_kw", "v_pu"}
    bad = client.get(f"{API}/telemetry/series", headers=h, params={"asset_id": "FDR-SS01-01", "fields": "nope", "range": "1h"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "unknown_field"
    assert client.get(f"{API}/telemetry/series", headers=h, params={"asset_id": "FDR-SS01-01", "fields": "p_kw", "range": "5y"}).status_code == 422
    c = client.get(f"{API}/telemetry/compare", headers=h, params={"asset_type": "feeder", "substation_id": "SS01", "field": "p_kw", "range": "1h"}).json()
    assert {x["asset_id"] for x in c["series"]} == {"FDR-SS01-01", "FDR-SS01-02"}
    assert client.get(f"{API}/telemetry/compare", headers=h).status_code == 422
    # management viewer holds dashboard:read (not telemetry:read) → allowed; analyst/operator allowed; no permission → 403
    assert client.get(f"{API}/telemetry/latest", headers=auth["viewer"]).status_code == 200
    assert client.get(f"{API}/telemetry/coverage", headers=h).json()["rows"] == len(rows)
    assert "p_kw" in client.get(f"{API}/telemetry/fields", headers=h).json()["fields"]


def test_geojson_live_status_classes_follow_thresholds(client, auth, net, db):
    """GIS colouring: loading/voltage classes from configurable thresholds, stale -> no_comms, supply lost -> de_energised."""
    from sqlalchemy import update

    from app.models.telemetry import TelemetryLatest

    now = datetime.now(timezone.utc)
    cases = {  # asset -> telemetry values
        "DT-0001": dict(loading_pct=60.0, v_pu=1.00),     # normal
        "DT-0002": dict(loading_pct=85.0, v_pu=1.00),     # warning (80–90)
        "DT-0003": dict(loading_pct=95.0, v_pu=1.00),     # high (90–100)
        "DT-0004": dict(loading_pct=112.0, v_pu=1.00),    # critical (>100)
        "FDR-SS01-01": dict(loading_pct=50.0, v_pu=0.93),  # voltage warning
        "FDR-SS01-02": dict(loading_pct=50.0, v_pu=0.88),  # voltage critical
        "PTR-SS01-1": dict(loading_pct=40.0, v_pu=1.0, supply_ok=False),  # lost supply
    }
    rows = [repo.normalize_message(env(a, now, i, atype="x", **v)) for i, (a, v) in enumerate(cases.items())]
    repo.upsert_latest(db, rows)
    db.execute(update(TelemetryLatest).where(TelemetryLatest.asset_id == "DT-0001").values(last_seen_at=now - timedelta(hours=1)))  # stale
    db.commit()
    feats = client.get(f"{API}/assets/geojson", headers=auth["operator"], params={"include_telemetry": True, "type": "distribution_transformer,feeder,power_transformer"}).json()["features"]
    cls = {f["id"]: f["properties"]["status_class"] for f in feats}
    assert cls == {"DT-0001": "no_comms", "DT-0002": "warning", "DT-0003": "high", "DT-0004": "critical",
                   "FDR-SS01-01": "warning", "FDR-SS01-02": "critical", "PTR-SS01-1": "de_energised"}
    colors = {f["id"]: f["properties"]["color"] for f in feats}
    assert colors["DT-0004"] == "#d64545" and colors["DT-0001"] == "#8b95a1" and colors["DT-0003"] == "#f08a24" and colors["DT-0002"] == "#e6c229"
    live = next(f for f in feats if f["id"] == "DT-0003")["properties"]
    assert live["live"]["loading_pct"] == 95.0 and live["loading_class"] == "high" and live["voltage_class"] == "normal"
    # thresholds are configurable: lowering the normal limit re-classifies without any code change
    client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": {"threshold.loading.normal_max": 50, "threshold.loading.warning_max": 60, "threshold.loading.high_max": 70}})
    try:
        feats = client.get(f"{API}/assets/geojson", headers=auth["operator"], params={"include_telemetry": True, "type": "distribution_transformer"}).json()["features"]
        assert {f["id"]: f["properties"]["loading_class"] for f in feats}["DT-0002"] == "critical"   # 85 % > new 70 % limit
    finally:
        client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": {"threshold.loading.high_max": 100, "threshold.loading.warning_max": 90, "threshold.loading.normal_max": 80}})


def test_telemetry_respects_org_scope(client, auth, net, db):
    client.post(f"{API}/assets", headers=auth["sysadmin"], json={"asset_id": "FDR-Z2", "asset_type": "feeder", "name": "Z2 feeder", "org_unit": "Z2-C1-D1-S1", "voltage_kv": 11})
    now = datetime.now(timezone.utc)
    repo.upsert_latest(db, [repo.normalize_message(env(a, now, 1, p_kw=1)) for a in ("FDR-SS01-01", "FDR-Z2")])
    repo.bulk_insert(db, [repo.normalize_message(env(a, now, 1, p_kw=1)) for a in ("FDR-SS01-01", "FDR-Z2")])
    client.post(f"{API}/admin/users", headers=auth["sysadmin"], json={"username": "tz1", "password": "Valid@1234", "roles": ["control_room_operator"], "scope_unit_id": "Z1"})
    tok = client.post(f"{API}/auth/login", json={"username": "tz1", "password": "Valid@1234"}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert {i["asset_id"] for i in client.get(f"{API}/telemetry/latest", headers=h).json()["items"]} == {"FDR-SS01-01"}
    assert client.get(f"{API}/telemetry/series", headers=h, params={"asset_id": "FDR-Z2", "fields": "p_kw", "range": "1h"}).status_code == 404
    assert client.get(f"{API}/telemetry/series", headers=h, params={"asset_id": "FDR-SS01-01", "fields": "p_kw", "range": "1h"}).status_code == 200
