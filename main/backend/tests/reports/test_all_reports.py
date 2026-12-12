"""Every report × every format: HTTP contract, file validity (parsed back), provenance, key-figures table, honest empty handling, RBAC."""
from __future__ import annotations

import csv
import io
import zipfile

import openpyxl
import pytest
from pypdf import PdfReader

from tests.reports.conftest import kpi_map, window_params

ALL = ["grid_performance", "substation_performance", "feeder_performance", "transformer_loading", "load_flow", "voltage_violation", "power_loss", "outage",
       "energy_consumption", "der_generation", "ai_insights", "asset_health"]
MEDIA = {"pdf": "application/pdf", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "csv": "text/csv", "zip": "application/zip"}


def test_catalog_lists_the_twelve_reports(client, net):
    r = client.get("/api/v1/reports/catalog", headers=net.headers["viewer"])
    assert r.status_code == 200
    items = r.json()["items"]
    assert sorted(i["id"] for i in items) == sorted(ALL)
    for i in items:
        assert i["title"] and i["domain"] in ("Grid", "Network", "Operations", "Energy", "AI & Assets") and i["description"]
        assert set(i["formats"]) == {"pdf", "xlsx", "csv"} and "7d" in i["ranges"] and i["scope_types"]
    assert {i["domain"] for i in items} == {"Grid", "Network", "Operations", "Energy", "AI & Assets"}


def test_requires_authentication(client, net):
    assert client.get("/api/v1/reports/catalog").status_code == 401
    assert client.post("/api/v1/reports/generate", json={"report_id": "outage"}).status_code == 401


def test_unknown_report_is_404(client, net):
    r = client.post("/api/v1/reports/preview", json={"report_id": "nope", "params": {}}, headers=net.headers["viewer"])
    assert r.status_code == 404 and r.json()["error"]["code"] == "unknown_report"


@pytest.mark.parametrize("report_id", ALL)
def test_preview_has_provenance_and_key_figures(preview, report_id):
    p = preview(report_id)
    assert p["report_id"] == report_id and p["title"] and p["window"]["hours"] > 0
    assert p["data_classes"], "every report must declare the data classes it contains"
    assert all(s["provenance"] and s["provenance"]["data_class"] in ("measured", "calculated", "forecast", "ai_inferred", "simulator") for s in p["sections"] if s["type"] in ("table", "chart"))
    if report_id != "load_flow":  # the factory network has no topology → load flow is honestly 'not available' (tested separately)
        assert p["kpis"] and p["sections"][0]["title"] == "Key figures"
    assert any(s["type"] == "text" for s in p["sections"]), "method / basis notes are mandatory"
    assert p["disclaimer"] and "simulator" in p["disclaimer"].lower()  # synthetic data is labelled


@pytest.mark.parametrize("report_id", ALL)
def test_all_three_formats_generate_and_parse(generate, report_id):
    # ---- PDF
    r = generate(report_id, "pdf")
    assert r.headers["content-type"].startswith(MEDIA["pdf"]) and r.content[:5] == b"%PDF-"
    text = "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(r.content)).pages)
    assert "Data class" in text or "Data classes" in text
    assert r.headers["x-report-run-id"].startswith("RPT-") and r.headers["x-report-checksum"].startswith("sha256:")
    # ---- XLSX
    r = generate(report_id, "xlsx")
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert len(wb.sheetnames) >= 1
    # ---- CSV (stacked tables with comment metadata)
    r = generate(report_id, "csv")
    body = r.content.decode("utf-8")
    assert body.startswith("# ") and "# data classes:" in body
    rows = list(csv.reader(io.StringIO(body)))
    assert any(row and row[0].startswith("# table:") for row in rows) or report_id == "load_flow"
    # ---- ZIP (one csv per table + report.json)
    r = generate(report_id, "zip")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert "report.json" in z.namelist()


def test_load_flow_without_topology_is_explicit_not_fabricated(preview):
    p = preview("load_flow")
    assert p["empty"] is True
    notes = " ".join(" ".join(s["paragraphs"]) for s in p["sections"] if s["type"] == "text")
    assert "not available" in notes.lower()
    assert not any(s["type"] == "table" and s["title"] in ("Bus results", "Line results") for s in p["sections"])


def test_empty_window_reports_no_data_instead_of_zeros(client, net, preview):
    # a window long before any telemetry exists
    body = {"report_id": "grid_performance", "params": {"range": "custom", "from": "2020-01-01T00:00:00Z", "to": "2020-01-02T00:00:00Z", "scope_type": "network"}}
    r = client.post("/api/v1/reports/preview", json=body, headers=net.headers["sysadmin"])
    assert r.status_code == 200
    p = r.json()
    assert p["empty"] is True
    k = kpi_map(p)
    assert k["Peak demand"] is None and k["Energy imported at substations"] == 0
    txt = " ".join(" ".join(s["paragraphs"]) for s in p["sections"] if s["type"] == "text")
    assert "No data" in txt
    # and a file can still be produced
    r = client.post("/api/v1/reports/generate", json={"report_id": "grid_performance", "format": "pdf", "params": body["params"]}, headers=net.headers["sysadmin"])
    assert r.status_code == 200 and r.content[:5] == b"%PDF-"


def test_invalid_parameters_are_rejected(client, net):
    h = net.headers["sysadmin"]
    for params, code in (({"range": "5y"}, "invalid_range"), ({"scope_type": "substation"}, "invalid_scope"), ({"scope_type": "galaxy", "scope_id": "x"}, "invalid_scope"),
                         ({"range": "custom"}, "invalid_range")):
        r = client.post("/api/v1/reports/preview", json={"report_id": "grid_performance", "params": params}, headers=h)
        assert r.status_code == 422 and r.json()["error"]["code"] == code, (params, r.text)
    r = client.post("/api/v1/reports/preview", json={"report_id": "grid_performance", "params": {"scope_type": "substation", "scope_id": "SS99"}}, headers=h)
    assert r.status_code == 404
    r = client.post("/api/v1/reports/preview", json={"report_id": "feeder_performance", "params": {"scope_type": "asset", "scope_id": "DT-0001"}}, headers=h)
    assert r.status_code == 422  # report does not support asset scope
    r = client.post("/api/v1/reports/generate", json={"report_id": "outage", "format": "docx", "params": {}}, headers=h)
    assert r.status_code == 422


def test_rbac_read_vs_generate(client, net):
    """gis_engineer holds reports:read only; viewer holds read+generate; ai_analyst too."""
    p = {"report_id": "outage", "params": window_params(net)}
    assert client.get("/api/v1/reports/catalog", headers=net.headers["gisengineer"]).status_code == 200
    assert client.post("/api/v1/reports/preview", json=p, headers=net.headers["gisengineer"]).status_code == 200
    r = client.post("/api/v1/reports/generate", json={**p, "format": "pdf"}, headers=net.headers["gisengineer"])
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert client.post("/api/v1/reports/generate", json={**p, "format": "pdf"}, headers=net.headers["viewer"]).status_code == 200
    assert client.post("/api/v1/reports/generate", json={**p, "format": "csv"}, headers=net.headers["analyst"]).status_code == 200
    r = client.post("/api/v1/reports/preview", json=p, headers=net.headers["operator"])  # operator: reports:read/generate
    assert r.status_code == 200
