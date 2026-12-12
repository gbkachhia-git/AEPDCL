"""Scope/RBAC enforcement, run history + integrity, async generation, saved configs, schedules, and format round-trips."""
from __future__ import annotations

import csv
import hashlib
import io
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import openpyxl
import pytest
from pypdf import PdfReader
from sqlalchemy import text

from tests.reports.conftest import kpi_map, table, trap, window_params
from tests.reports.test_figures_grid import I0, I1, energy

UTC = timezone.utc


# ================================================================================================ scope / RBAC
@pytest.fixture()
def scoped_viewer(net, db):
    """The `viewer` account restricted to subdivision Z1S (⇒ substation SS01 only)."""
    from app.core.deps import clear_principal_cache, clear_scope_cache

    db.execute(text("UPDATE users SET scope_org_unit_id = :u WHERE username = 'viewer'"), {"u": net.units["Z1S"].id})
    db.commit()
    clear_scope_cache()
    clear_principal_cache()
    yield net.headers["viewer"]
    db.execute(text("UPDATE users SET scope_org_unit_id = NULL WHERE username = 'viewer'"))
    db.commit()
    clear_scope_cache()
    clear_principal_cache()


def test_scoped_user_network_report_only_contains_their_assets(preview, net, scoped_viewer):
    k = kpi_map(preview("grid_performance", role="viewer"))
    assert (k["Substations in scope"], k["Feeders in scope"], k["Distribution transformers in scope"], k["Smart meters in scope"]) == (1, 2, 4, 8)
    assert k["Energy imported at substations"] == pytest.approx(energy(net, "SS01") / 1000, abs=6e-4)  # SS02 energy is NOT included
    rows = table(preview("transformer_loading", role="viewer"), "Transformer loading")["rows"]
    assert {r["asset_id"] for r in rows} == {"PTR-SS01-1", "PTR-SS01-2", "DT-0001", "DT-0002", "DT-0003", "DT-0004"}
    k = kpi_map(preview("outage", role="viewer"))
    assert (k["Customers served (base N)"], k["Customer interruptions (CI)"], k["SAIFI"]) == (8, 2, 0.25)  # O1 belongs to SS02 and is invisible


def test_scoped_user_cannot_request_out_of_scope_areas(preview, scoped_viewer):
    for kw in ({"scope_type": "zone", "scope_id": "Z2"}, {"scope_type": "substation", "scope_id": "SS02"}, {"scope_type": "feeder", "scope_id": "FDR-SS02-01"}):
        r = preview("grid_performance" if kw["scope_type"] != "feeder" else "feeder_performance", role="viewer", expect=403, **kw)
        assert r.json()["error"]["code"] == "out_of_scope", kw
    # a unit BROADER than the user's own scope is refused too (the label would claim more than the numbers contain)
    assert preview("grid_performance", role="viewer", expect=403, scope_type="zone", scope_id="Z1").json()["error"]["code"] == "out_of_scope"
    assert preview("grid_performance", role="viewer", scope_type="subdivision", scope_id="Z1S")["kpis"]  # their own subdivision is fine
    assert preview("grid_performance", role="viewer", scope_type="substation", scope_id="SS01")["kpis"]


def test_scoped_user_load_flow_needs_a_scope(preview, scoped_viewer):
    r = preview("load_flow", role="viewer", expect=403)
    assert r.json()["error"]["code"] == "out_of_scope"


def test_generation_for_out_of_scope_creates_no_run(client, net, scoped_viewer):
    body = {"report_id": "grid_performance", "format": "pdf", "params": window_params(net, scope_type="substation", scope_id="SS02")}
    assert client.post("/api/v1/reports/generate", json=body, headers=scoped_viewer).status_code == 403
    runs = client.get("/api/v1/reports/runs", headers=scoped_viewer).json()
    assert runs["total"] == 0


# ================================================================================================ runs, integrity, async
def test_run_history_checksum_download_and_integrity(client, net, db, generate):
    r = generate("grid_performance", "xlsx", role="viewer")
    run_id, checksum = r.headers["x-report-run-id"], r.headers["x-report-checksum"]
    assert checksum == "sha256:" + hashlib.sha256(r.content).hexdigest()
    h = net.headers
    run = client.get(f"/api/v1/reports/runs/{run_id}", headers=h["viewer"]).json()
    assert run["status"] == "done" and run["format"] == "xlsx" and run["size_bytes"] == len(r.content) and run["checksum"] == checksum and run["requested_by"] == "viewer"
    assert "Key figures" in run["row_counts"] and run["window_from"] and run["resolved"]["scope_label"] == "Entire network"
    d = client.get(f"/api/v1/reports/runs/{run_id}/download", headers=h["viewer"])
    assert d.status_code == 200 and d.content == r.content and d.headers["content-disposition"].startswith("attachment")
    # visibility: owner sees it; another ordinary user does not; an auditor (audit:read) does
    assert client.get(f"/api/v1/reports/runs/{run_id}", headers=h["analyst"]).status_code == 404
    assert client.get(f"/api/v1/reports/runs/{run_id}/download", headers=h["analyst"]).status_code == 404
    assert client.get(f"/api/v1/reports/runs/{run_id}", headers=h["sysadmin"]).status_code == 200
    assert [x["run_id"] for x in client.get("/api/v1/reports/runs", headers=h["analyst"]).json()["items"]] == []
    mine = client.get("/api/v1/reports/runs?report_id=grid_performance", headers=h["viewer"]).json()
    assert mine["total"] == 1 and mine["items"][0]["run_id"] == run_id
    # audit trail
    assert db.execute(text("SELECT count(*) FROM audit_log WHERE action IN ('report.generate','report.download') AND entity_id IS NOT NULL")).scalar() >= 2
    # integrity: tamper with the stored file → download refuses
    p = Path(db.execute(text("SELECT file_path FROM report_runs WHERE run_id=:r"), {"r": run_id}).scalar())
    p.write_bytes(p.read_bytes() + b"tamper")
    bad = client.get(f"/api/v1/reports/runs/{run_id}/download", headers=h["viewer"])
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "checksum_mismatch"
    # delete removes row and file
    assert client.delete(f"/api/v1/reports/runs/{run_id}", headers=h["viewer"]).status_code == 204
    assert not p.exists() and client.get(f"/api/v1/reports/runs/{run_id}", headers=h["viewer"]).status_code == 404


def test_async_generation_and_notification(client, net, db):
    body = {"report_id": "outage", "format": "pdf", "async": True, "params": window_params(net)}
    r = client.post("/api/v1/reports/generate", json=body, headers=net.headers["operator"])
    assert r.status_code == 202
    run = r.json()
    assert run["status"] in ("queued", "running", "done")
    for _ in range(120):
        cur = client.get(f"/api/v1/reports/runs/{run['run_id']}", headers=net.headers["operator"]).json()
        if cur["status"] in ("done", "failed"):
            break
        time.sleep(0.5)
    assert cur["status"] == "done", cur
    d = client.get(f"/api/v1/reports/runs/{run['run_id']}/download", headers=net.headers["operator"])
    assert d.status_code == 200 and d.content[:5] == b"%PDF-"
    n = db.execute(text("SELECT subject FROM notifications WHERE kind='report' AND username='operator'")).all()
    assert n and "Report ready" in n[0][0]
    # an invalid async request is rejected up front and creates no run
    bad = client.post("/api/v1/reports/generate", json={**body, "params": window_params(net, scope_type="substation", scope_id="NOPE")}, headers=net.headers["operator"])
    assert bad.status_code == 404


# ================================================================================================ saved configurations
def test_saved_report_configs(client, net):
    h = net.headers
    body = {"name": "Zone review", "report_id": "feeder_performance", "format": "xlsx", "shared": True, "params": {"range": "7d", "scope_type": "zone", "scope_id": "Z1", "options": {"top_n": 10}}}
    s = client.post("/api/v1/reports/saved", json=body, headers=h["viewer"])
    assert s.status_code == 201
    sid = s.json()["id"]
    assert client.post("/api/v1/reports/saved", json={**body, "report_id": "nope"}, headers=h["viewer"]).status_code == 404
    mine = client.get("/api/v1/reports/saved?report_id=feeder_performance", headers=h["viewer"]).json()["items"]
    assert [x["name"] for x in mine] == ["Zone review"] and mine[0]["params"]["options"]["top_n"] == 10
    assert [x["id"] for x in client.get("/api/v1/reports/saved", headers=h["analyst"]).json()["items"]] == [sid]  # shared → visible to others
    assert client.put(f"/api/v1/reports/saved/{sid}", json={**body, "name": "Hacked"}, headers=h["analyst"]).status_code == 404  # …but not editable by them
    assert client.put(f"/api/v1/reports/saved/{sid}", json={**body, "name": "Zone review v2", "shared": False}, headers=h["viewer"]).json()["name"] == "Zone review v2"
    assert client.get("/api/v1/reports/saved", headers=h["analyst"]).json()["items"] == []
    assert client.delete(f"/api/v1/reports/saved/{sid}", headers=h["viewer"]).status_code == 204
    assert client.get("/api/v1/reports/saved", headers=h["viewer"]).json()["items"] == []


# ================================================================================================ schedules
def test_next_run_after_in_ist():
    from app.modules.reports.service import next_run_after

    a = datetime(2026, 11, 11, 10, 0, tzinfo=UTC)  # Wednesday 15:30 IST
    assert next_run_after("daily", 6, 0, None, None, a) == datetime(2026, 11, 12, 0, 30, tzinfo=UTC)  # 06:00 IST tomorrow
    assert next_run_after("daily", 16, 0, None, None, a) == datetime(2026, 11, 11, 10, 30, tzinfo=UTC)  # 16:00 IST today
    assert next_run_after("hourly", 0, 30, None, None, a) == datetime(2026, 11, 11, 11, 0, tzinfo=UTC)  # 16:30 IST (15:30 is not strictly after)
    assert next_run_after("weekly", 6, 0, 0, None, a) == datetime(2026, 11, 16, 0, 30, tzinfo=UTC)  # next Monday 06:00 IST
    assert next_run_after("weekly", 6, 0, 2, None, a) == datetime(2026, 11, 18, 0, 30, tzinfo=UTC)  # Wednesday already past 06:00 → next week
    assert next_run_after("monthly", 6, 0, None, 1, a) == datetime(2026, 12, 1, 0, 30, tzinfo=UTC)
    assert next_run_after("monthly", 6, 0, None, 28, a) == datetime(2026, 11, 28, 0, 30, tzinfo=UTC)
    with pytest.raises(Exception):
        next_run_after("yearly", 6, 0, None, None, a)


def _sched(**kw):
    base = {"name": "Daily grid", "report_id": "grid_performance", "format": "csv", "params": {"range": "24h", "scope_type": "network"}, "frequency": "daily", "hour": 6, "minute": 0, "enabled": True, "recipients": ["analyst"]}
    base.update(kw)
    return base


def test_schedule_lifecycle_and_due_execution(client, net, db):
    from app.modules.reports.service import next_run_after, run_due_schedules

    h = net.headers["operator"]
    r = client.post("/api/v1/reports/schedules", json=_sched(), headers=h)
    assert r.status_code == 201
    s = r.json()
    assert s["next_run_at"] and datetime.fromisoformat(s["next_run_at"]) > datetime.now(UTC) and s["owner"] == "operator"
    # validation: fixed windows are not allowed for recurring reports; unknown report; bad time
    assert client.post("/api/v1/reports/schedules", json=_sched(params={"range": "custom", "from": "2026-01-01T00:00:00Z"}), headers=h).status_code == 422
    assert client.post("/api/v1/reports/schedules", json=_sched(report_id="nope"), headers=h).status_code == 404
    assert client.post("/api/v1/reports/schedules", json=_sched(hour=25), headers=h).status_code == 422
    # not due yet → nothing runs
    assert run_due_schedules(db, now=datetime.now(UTC)) == []
    # injected clock after next_run_at → runs once, stores a file, notifies owner + recipient, advances next_run_at
    clock = datetime.fromisoformat(s["next_run_at"]) + timedelta(minutes=1)
    done = run_due_schedules(db, now=clock)
    assert done == [str(s["id"])]
    cur = client.get("/api/v1/reports/schedules", headers=h).json()["items"][0]
    assert cur["last_status"] == "done" and cur["last_run_id"] and datetime.fromisoformat(cur["next_run_at"]) == next_run_after("daily", 6, 0, None, None, clock)
    run = client.get(f"/api/v1/reports/runs/{cur['last_run_id']}", headers=h).json()
    assert run["schedule_id"] == s["id"] and run["format"] == "csv" and run["downloadable"]
    csvtxt = client.get(f"/api/v1/reports/runs/{run['run_id']}/download", headers=h).content.decode()
    assert "# table: Key figures" in csvtxt
    subs = db.execute(text("SELECT username FROM notifications WHERE kind='report' ORDER BY username")).scalars().all()
    assert subs == ["analyst", "operator"]
    assert run_due_schedules(db, now=clock) == []  # next_run_at is in the future now
    # disabling clears next_run_at and stops execution; update + run-now + delete work
    upd = client.put(f"/api/v1/reports/schedules/{s['id']}", json=_sched(enabled=False), headers=h).json()
    assert upd["enabled"] is False and upd["next_run_at"] is None
    assert run_due_schedules(db, now=clock + timedelta(days=30)) == []
    now_run = client.post(f"/api/v1/reports/schedules/{s['id']}/run", headers=h).json()
    assert now_run["run"]["status"] == "done"
    assert client.get("/api/v1/reports/schedules", headers=net.headers["analyst"]).json()["items"] == []  # not visible to others
    assert client.delete(f"/api/v1/reports/schedules/{s['id']}", headers=h).status_code == 204


def test_schedule_failure_is_recorded_not_fatal(client, net, db):
    """A schedule whose scope disappeared (asset removed) records the failure and still advances."""
    from app.modules.reports.service import run_due_schedules

    h = net.headers["operator"]
    s = client.post("/api/v1/reports/schedules", json=_sched(params={"range": "24h", "scope_type": "substation", "scope_id": "SS01"}), headers=h).json()
    db.execute(text("UPDATE assets SET deleted_at = now() WHERE asset_id = 'SS01'"))
    db.commit()
    assert run_due_schedules(db, now=datetime.fromisoformat(s["next_run_at"]) + timedelta(minutes=1)) == [str(s["id"])]
    cur = client.get("/api/v1/reports/schedules", headers=h).json()["items"][0]
    assert cur["last_status"] == "failed" and "SS01" in (cur["last_error"] or "") and cur["next_run_at"]


# ================================================================================================ format round-trips
def _xlsx_table(content: bytes, title: str):
    wb = openpyxl.load_workbook(io.BytesIO(content))
    ws = next(w for w in wb.worksheets if w["A1"].value == title)
    rows = list(ws.iter_rows(values_only=True))
    hi = next(i for i, r in enumerate(rows) if i >= 2 and r and r[0] is not None and r[1] is not None)  # first row after title + provenance with ≥2 cells = header
    head = rows[hi]
    return [dict(zip(head, r)) for r in rows[hi + 1:] if r and r[0] is not None]


def _csv_table(content: bytes, title: str):
    lines = list(csv.reader(io.StringIO(content.decode("utf-8"))))
    i = next(i for i, r in enumerate(lines) if r and r[0] == f"# table: {title}")
    j = i + 1
    while lines[j] and lines[j][0].startswith("#"):
        j += 1
    head, out = lines[j], []
    for r in lines[j + 1:]:
        if not r:
            break
        out.append(dict(zip(head, r)))
    return out


@pytest.mark.parametrize("report_id,metrics", [("outage", ["SAIFI", "SAIDI", "CAIDI", "Customers served (base N)"]),
                                              ("voltage_violation", ["Assets with at least one violation", "Total violation exposure", "Lowest voltage"]),
                                              ("grid_performance", ["Peak demand", "Energy imported at substations", "Alerts raised"])])
def test_same_figures_in_preview_pdf_xlsx_csv(client, net, preview, generate, report_id, metrics):
    prev = kpi_map(preview(report_id))
    x = {r["Metric"]: r["Value"] for r in _xlsx_table(generate(report_id, "xlsx").content, "Key figures")}
    c = {r["Metric"]: r["Value"] for r in _csv_table(generate(report_id, "csv").content, "Key figures")}
    pdf = "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(generate(report_id, "pdf").content)).pages)
    for m in metrics:
        want = prev[m]
        assert m in pdf, f"{m} missing from the PDF"
        if isinstance(want, (int, float)) and not isinstance(want, bool):
            assert x[m] == pytest.approx(want), (m, "xlsx")
            assert float(c[m]) == pytest.approx(want), (m, "csv")
            shown = f"{want:,.2f}" if isinstance(want, float) else str(want)
            assert shown in pdf, f"{m}={shown} not found in the PDF text"
    z = zipfile.ZipFile(io.BytesIO(generate(report_id, "zip").content))
    assert any(n.endswith("key_figures.csv") for n in z.namelist())


def test_table_rows_roundtrip_in_xlsx_and_csv(generate, preview):
    prev = table(preview("voltage_violation"), "Assets with voltage violations")["rows"]
    x = _xlsx_table(generate("voltage_violation", "xlsx").content, "Assets with voltage violations")
    c = [r for r in _csv_table(generate("voltage_violation", "csv").content, "Assets with voltage violations") if r["Asset"]]  # drop the totals row
    assert [r["asset_id"] for r in prev] == [r["Asset"] for r in x] == [r["Asset"] for r in c]
    for p_, x_, c_ in zip(prev, x, c):
        assert x_["Off-band (h)"] == pytest.approx(p_["total_h"]) and float(c_["Off-band (h)"]) == pytest.approx(p_["total_h"])
        assert x_["V min (pu)"] == pytest.approx(p_["v_min"]) and float(c_["V min (pu)"]) == pytest.approx(p_["v_min"])


def test_pdf_contains_charts_and_provenance(generate):
    r = generate("transformer_loading", "pdf")
    rd = PdfReader(io.BytesIO(r.content))
    text_ = "\n".join((p.extract_text() or "") for p in rd.pages)
    assert "Transformer Loading Report" in text_ and "Data classes" in text_ and "Basis, method and data availability" in text_
    assert "synthetic" in text_.lower()  # demonstration-data disclaimer
    imgs = sum(len(list(p.images)) for p in rd.pages)
    assert imgs >= 2  # charts are embedded


def test_generation_latency_recorded(client, net, generate):
    """Wall time per report on the fixture network (full-network timing is recorded in docs/status/REPORTS.md from the real run)."""
    worst = 0.0
    for rid in ("grid_performance", "feeder_performance", "transformer_loading", "power_loss", "outage", "energy_consumption"):
        t0 = time.perf_counter()
        generate(rid, "pdf")
        worst = max(worst, time.perf_counter() - t0)
    assert worst < 30.0
