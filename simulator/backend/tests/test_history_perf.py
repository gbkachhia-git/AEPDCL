"""History generation / playback, and performance measurements (recorded to tests/perf_report.json)."""
from __future__ import annotations

import json
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import text

from tests.conftest import API, KEY, tick, val, wait_until

REPORT = Path(__file__).parent / "perf_report.json"


def _record(**kv):
    d = json.loads(REPORT.read_text()) if REPORT.exists() else {}
    d.update(kv)
    REPORT.write_text(json.dumps(d, indent=2))


def _wait_job(client, jid, timeout=180):
    def poll():
        j = client.get(f"{API}/history/jobs/{jid}", headers=KEY).json()
        return j if j["state"] in ("done", "failed") else None
    return wait_until(poll, timeout, 0.5)


def test_history_generation_job_and_integrity(client, rt):
    t0 = time.time()
    r = client.post(f"{API}/history/generate", headers=KEY, json={"days": 1, "resolution_min": 15, "include_meters": "hourly"})
    assert r.status_code == 200
    job = _wait_job(client, r.json()["job_id"])
    assert job and job["state"] == "done", job
    elapsed = time.time() - t0
    assert job["progress_pct"] == 100.0 and job["rows_written"] > 0 and job["params"]["result"]["rows_written"] == job["rows_written"]
    # 302 HT assets × 96 steps + 2000 meters × 24 hourly rows (minus communication-failure gaps)
    assert 70_000 < job["rows_written"] < 78_000, job["rows_written"]
    cov = client.get(f"{API}/history/coverage", headers=KEY).json()
    span = datetime.fromisoformat(cov["to"].replace("Z", "+00:00")) - datetime.fromisoformat(cov["from"].replace("Z", "+00:00"))
    assert timedelta(hours=23, minutes=30) <= span <= timedelta(hours=24, minutes=1) and cov["rows"] == job["rows_written"]
    from app.db import get_engine
    with get_engine().connect() as c:
        idx = {r[0] for r in c.execute(text("SELECT indexname FROM pg_indexes WHERE tablename='telemetry_history'"))}
        dup = c.execute(text("SELECT count(*) FROM (SELECT asset_id, ts FROM telemetry_history GROUP BY 1,2 HAVING count(*)>1) x")).scalar()
        per_type = dict(c.execute(text("SELECT asset_type, count(DISTINCT asset_id) FROM telemetry_history GROUP BY 1")).all())
    assert {"telemetry_history_pkey", "ix_telemetry_history_type_ts"} <= idx, "indexes restored after bulk load"
    assert dup == 0
    assert per_type == {"substation": 10, "power_transformer": 30, "feeder": 50, "distribution_transformer": 200, "smart_meter": 2000, "solar_pv": 10, "bess": 2}
    assert rt.loaded and rt.state == "stopped"
    _record(history_1day_job_seconds=round(elapsed, 1))


def test_history_follows_daily_load_profile(client):
    pts = {}
    for i in range(1, 11):
        for p in client.get(f"{API}/telemetry/history?asset_id=SS{i:02d}&fields=p_kw&resolution=15m&limit=500", headers=KEY).json()["points"]:
            pts[p["ts"]] = pts.get(p["ts"], 0) + p["p_kw"]
    ist = lambda s: (datetime.fromisoformat(s.replace("Z", "+00:00")) + timedelta(hours=5, minutes=30)).hour  # noqa: E731
    peak_h = ist(max(pts, key=pts.get))
    low_h = ist(min(pts, key=pts.get))
    assert 18 <= peak_h <= 22, f"system peak should be in the evening (IST), got {peak_h}"
    assert 0 <= low_h <= 6 or low_h == 23, f"night trough expected, got {low_h}"
    assert max(pts.values()) > 1.4 * min(pts.values())


def test_live_registers_continue_from_history(client, rt):
    h = client.get(f"{API}/telemetry/history?asset_id=FDR-SS01-01&fields=energy_kwh&resolution=15m&limit=500", headers=KEY).json()["points"]
    last = h[-1]["energy_kwh"]
    tick(rt, 2)
    assert val(rt, "FDR-SS01-01", "energy_kwh") >= last, "energy counters never go backwards across history → live"
    assert val(rt, "FDR-SS01-01", "energy_kwh") < last * 1.01


def test_playback_replays_history_as_live_messages(client, rt):
    seq0 = rt.ring.last_seq
    r = client.post(f"{API}/history/playback", headers=KEY, json={"speed_minutes_per_minute": 100_000})
    assert r.status_code == 200 and r.json()["state"] == "running" and r.json()["steps_total"] >= 20
    assert client.get(f"{API}/sim/status", headers=KEY).json()["state"] == "playback"
    assert client.post(f"{API}/history/playback", headers=KEY, json={}).status_code == 409           # one at a time
    done = wait_until(lambda: rt.playback and rt.playback["state"] == "finished", 60)
    assert done and rt.playback["steps_done"] == rt.playback["steps_total"]
    items, _n, _t = rt.ring.after(seq0, 100000)
    assert items and all(e.get("playback") is True for e in items if e["asset_type"] != "circuit_breaker")
    assert all(e["ts"] < datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") for e in items[:50]), "playback messages carry HISTORICAL timestamps"
    assert rt.state == "stopped", "live state restored after playback"
    assert client.post(f"{API}/history/playback/stop", headers=KEY).status_code == 200


def test_tick_performance(rt):
    tick(rt, 2)
    ht, mt = [], []
    for _ in range(8):
        t0 = time.perf_counter()
        tick(rt, 1)
        ht.append(time.perf_counter() - t0)
    for _ in range(4):
        t0 = time.perf_counter()
        tick(rt, 1, meters=True)
        mt.append(time.perf_counter() - t0)
    ht_avg, ht_max = statistics.mean(ht), max(ht)
    mt_avg = statistics.mean(mt)
    _record(tick_ht_avg_s=round(ht_avg, 3), tick_ht_max_s=round(ht_max, 3), tick_with_2000_meters_avg_s=round(mt_avg, 3))
    assert ht_avg < 1.0, f"full HT tick must stay under 1 s, got {ht_avg:.3f}"
    assert mt_avg < 2.0, f"tick incl. 2 000 meters (published once a minute) got {mt_avg:.3f}"


def test_seven_day_history_generation_speed(client, rt):
    from app.history.generator import generate_history
    rt.stop()
    t0 = time.perf_counter()
    info = generate_history(days=7)
    dt_s = time.perf_counter() - t0
    rt.load()
    _record(history_7day_seconds=round(dt_s, 1), history_7day_rows=info["rows_written"], history_7day_incidents=info["incidents"],
            history_7day_outages=info["outages"], history_7day_alarms=info["alarms"])
    assert info["rows_written"] > 500_000 and info["steps"] == 672
    assert info["outages"] >= 1 and info["events"] > 5, "seeded history contains outage + event samples"
    # idle machine: ~18 s; the limit is generous because other streams share this CPU (measured 53 s under load)
    assert dt_s < 120, f"7-day history generation too slow: {dt_s:.1f}"


def test_history_generate_validation(client):
    assert client.post(f"{API}/history/generate", headers=KEY, json={"days": 5}).status_code == 422
    assert client.post(f"{API}/history/generate", headers=KEY, json={"days": 1, "resolution_min": 7}).status_code == 422


def test_api_stays_responsive_during_history_generation(client, rt):
    """Regression (docs/04 §12): a 7-day generation used to run as a thread inside the API process (GIL + CPU contention) and stalled the API/MQTT
    (measured worst case 4.4 s for /telemetry/latest). It now runs in a separate lower-priority worker process: probes must stay fast throughout."""
    import statistics
    r = client.post(f"{API}/history/generate", headers=KEY, json={"days": 7})
    assert r.status_code == 200
    jid = r.json()["job_id"]
    lat = {"/health": [], "/telemetry/latest?asset_type=feeder": [], "/sim/status": []}
    saw_job_in_status = False
    t0 = time.time()
    deadline = t0 + 300
    state = "running"
    last_poll = 0.0
    while time.time() < deadline:
        for path in lat:
            s = time.perf_counter()
            resp = client.get(f"{API}{path}", headers=KEY)
            lat[path].append(time.perf_counter() - s)
            assert resp.status_code == 200, (path, resp.status_code)
            if path == "/sim/status" and resp.json().get("history_job"):
                saw_job_in_status = True
        if time.time() - last_poll > 1.0:                      # job state is polled ~1/s, not on every probe
            last_poll = time.time()
            state = client.get(f"{API}/history/jobs/{jid}", headers=KEY).json()["state"]
            if state in ("done", "failed"):
                break
        time.sleep(0.1)
    elapsed = time.time() - t0
    job = client.get(f"{API}/history/jobs/{jid}", headers=KEY).json()
    assert job["state"] == "done", job
    assert job["params"]["result"]["rows_written"] > 500_000 and job["params"]["worker_pid"]
    assert wait_until(lambda: rt.history_job is None and rt.loaded, 30), "watcher reloaded the runtime after the worker finished"
    assert rt.state == "stopped"
    assert saw_job_in_status, "/sim/status exposes the running history_job"
    n = len(lat["/health"])
    assert n >= 30, f"job finished too quickly to measure ({n} samples)"
    stats = {}
    for p, v in lat.items():
        p95 = sorted(v)[min(len(v) - 1, int(len(v) * 0.95))]
        stats[p] = dict(p50_ms=round(statistics.median(v) * 1000), p95_ms=round(p95 * 1000), max_ms=round(max(v) * 1000))
        assert p95 < 0.5, f"{p}: p95 {p95 * 1000:.0f} ms while history was generating"
        assert max(v) < 3.0, f"{p}: a single request stalled for {max(v):.1f} s"
    _record(history_job_probe=dict(job_seconds=round(elapsed, 1), samples_per_endpoint=n, endpoints=stats))


# ------------------------------------------------------------------------------------------------ INTEG follow-ups (export speed, billing latency, seed default)
def test_export_ndjson_throughput(client):
    """Regression: the export streamed only ~500 lines/s (per-row dict mapping + JSON encoding in Python). JSON is now built in PostgreSQL → ≥ 10× faster."""
    cov = client.get(f"{API}/history/coverage", headers=KEY).json()
    t0 = time.perf_counter()
    r = client.get(f"{API}/telemetry/history/export?asset_types=feeder,transformer,substation,solar&resolution=15m&from={cov['from']}&to={cov['to']}", headers=KEY)
    dt_s = time.perf_counter() - t0
    assert r.status_code == 200
    lines = r.text.splitlines()
    rate = len(lines) / dt_s
    first = json.loads(lines[0])
    assert first["historical"] is True and first["seq"] == 0 and first["values"] and "quality" in first and first["ts"].endswith("Z")
    assert all(json.loads(x)["values"] for x in lines[:200:7])
    assert len({json.loads(x)["msg_id"] for x in lines[:5000]}) == min(5000, len(lines))
    _record(export_lines=len(lines), export_seconds=round(dt_s, 2), export_lines_per_s=int(rate))
    assert len(lines) > 20_000
    assert rate >= 5000, f"export only {rate:.0f} lines/s (target ≥ 5 000 = 10× the old ~500)"


def test_billing_cold_call_is_fast(client):
    """Regression: GET /billing/bills took 23 s cold (re-aggregating all meters per page, no planner statistics)."""
    from app.routers import facades
    facades._METERED_CACHE.clear()
    t0 = time.perf_counter()
    r = client.get(f"{API}/billing/bills?limit=500", headers=KEY)
    cold = time.perf_counter() - t0
    assert r.status_code == 200 and len(r.json()["items"]) == 500
    t0 = time.perf_counter()
    r2 = client.get(f"{API}/billing/bills?limit=500&offset=500", headers=KEY)
    warm = time.perf_counter() - t0
    assert len(r2.json()["items"]) == 500
    _record(billing_cold_s=round(cold, 3), billing_next_page_s=round(warm, 3))
    assert cold < 1.0, f"cold billing call {cold:.2f}s"
    assert warm < 0.3


def test_seed_history_default_is_14_days(monkeypatch):
    from app import config
    monkeypatch.delenv("SIM_SEED_HISTORY_DAYS", raising=False)
    config.reset_settings_cache()
    try:
        assert config.get_settings().seed_history_days == 14
        monkeypatch.setenv("SIM_SEED_HISTORY_DAYS", "21")
        config.reset_settings_cache()
        assert config.get_settings().seed_history_days == 21                       # still configurable
    finally:
        monkeypatch.setenv("SIM_SEED_HISTORY_DAYS", "3")
        config.reset_settings_cache()
