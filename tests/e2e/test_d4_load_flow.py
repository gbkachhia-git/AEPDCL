"""DEMO 4 — AC load flow (pandapower): substation / feeder / whole network, mathematically checked, normal vs overloaded comparison,
time series, and exports that parse back."""
from __future__ import annotations

import csv
import io
import math
import time
from datetime import datetime, timedelta, timezone

import pytest

from conftest import Api, wait_until

pytestmark = pytest.mark.demo


def _check_result(res: dict) -> None:
    assert res["converged"] is True
    pb = res["power_balance"]
    # Σ generation − Σ load − losses must close (this is the independent mathematical check)
    assert abs(pb["generation_mw"] - pb["load_mw"] - pb["losses_mw"]) < 1e-4, pb
    assert abs(pb["mismatch_mw"]) < 1e-4
    assert abs(pb["generation_mvar"] - pb["load_mvar"] - pb["losses_mvar"]) < 1e-3, pb
    assert pb["losses_mw"] > 0
    for t in res["trafo_results"]:
        s_mva = math.hypot(t["p_hv_mw"], t["q_hv_mvar"])
        expect = 100.0 * s_mva / t["sn_mva"]
        assert abs(t["loading_percent"] - expect) <= max(3.0, 0.08 * expect), (t["asset_id"], t["loading_percent"], expect)
    vm = [b["vm_pu"] for b in res["bus_results"] if b.get("vm_pu") is not None]
    assert vm and 0.80 < min(vm) and max(vm) < 1.12, (min(vm), max(vm))
    # energy conservation per transformer: p_hv + p_lv = losses (LV side is negative = delivered)
    for t in res["trafo_results"][:50]:
        assert abs((t["p_hv_mw"] + t["p_lv_mw"]) - t["pl_mw"]) < 1e-6 + 1e-3 * abs(t["p_hv_mw"])


def test_d4_substation_load_flow_and_measured_agreement(engineer: Api, sim: Api):
    run = engineer.pj("/loadflow/run", {"scope": "substation", "scope_id": "SS03"})
    assert run["data_class"] == "calculated"
    res = run["result"]
    _check_result(res)
    assert res["summary"]["n_buses"] > 40 and res["summary"]["n_lines"] >= 20
    # calculated vs measured: feeder-head power from the model vs the simulator's own RMS value (same instant ± a few seconds)
    head = next(l for l in res["line_results"] if l["asset_id"] == "CB-SS03-01")
    sim_p = sim.j("/telemetry/latest?asset_id=FDR-SS03-01")["items"][0]["values"]["p_kw"]
    assert abs(head["p_from_mw"] * 1000 - sim_p) <= 0.08 * sim_p, (head["p_from_mw"] * 1000, sim_p)
    assert res["source_contribution"] and abs(sum(s["share_pct"] for s in res["source_contribution"]) - 100) < 1.0


def test_d4_feeder_and_whole_network(engineer: Api):
    f = engineer.pj("/loadflow/run", {"scope": "feeder", "scope_id": "FDR-SS03-01"})
    _check_result(f["result"])
    t0 = time.time()
    n = engineer.pj("/loadflow/run", {"scope": "network"})
    dt = time.time() - t0
    _check_result(n["result"])
    assert n["result"]["summary"]["n_buses"] >= 400 and n["result"]["summary"]["n_de_energized_buses"] == 0
    assert dt < 30, f"whole-network load flow took {dt:.1f}s"


def test_d4_time_series(engineer: Api):
    to = datetime.now(timezone.utc) - timedelta(hours=1)
    frm = to - timedelta(hours=5)
    ts = engineer.pj("/loadflow/timeseries", {"scope": "feeder", "scope_id": "FDR-SS03-01", "from": frm.isoformat(), "to": to.isoformat(),
                                               "step_min": 60, "mode": "measured"})
    n = len(ts["timestamps"])
    assert n >= 5, ts["timestamps"]
    assert all(ts["converged"]) and len(ts["converged"]) == n and not any(ts["errors"])
    s = ts["series"]
    for k in ("load_mw", "generation_mw", "losses_mw", "min_vm_pu", "max_trafo_loading_pct"):
        assert len(s[k]) == n and all(v is not None for v in s[k]), k
    # power balance holds at EVERY step; losses are positive; voltages plausible
    for i in range(n):
        assert abs(s["generation_mw"][i] - s["load_mw"][i] - s["losses_mw"][i]) < 1e-3, i
        assert s["losses_mw"][i] > 0 and 0.85 < s["min_vm_pu"][i] <= 1.1
    # per-element arrays line up with the time axis; calculated vs measured block is present and labelled
    assert all(len(v) == n for v in list(ts["bus_vm_pu"].values())[:5])
    assert ts["measured"]["data_class"] != ts["data_class"] and ts["data_class"] == "calculated"
    # the daily load shape must show up in the calculated series (not a flat line)
    assert max(s["load_mw"]) > 1.05 * min(s["load_mw"])


def test_d4_normal_vs_overloaded_comparison_and_exports(engineer: Api, sim: Api, sim_guard):
    dt_id = "DT-0042"
    base = engineer.pj("/loadflow/run", {"scope": "feeder", "scope_id": "FDR-SS03-01", "save": True, "name": "e2e normal", "baseline": True})
    sc = sim.pj("/scenarios/start", {"code": "transformer_overload", "target_asset_id": dt_id, "severity": "high", "duration_s": 900,
                                      "params": {"target_loading_pct": 150, "ramp_s": 10}})
    study_ids = [base["study_id"]]
    try:
        def over():
            items = engineer.j(f"/telemetry/latest?asset_ids={dt_id}")["items"]
            return items and items[0]["values"].get("loading_pct", 0) > 100
        wait_until(over, timeout=90, interval=2, what="main telemetry shows the overload")
        ov = engineer.pj("/loadflow/run", {"scope": "feeder", "scope_id": "FDR-SS03-01", "save": True, "name": "e2e overloaded"})
        study_ids.append(ov["study_id"])
        _check_result(ov["result"])
        lb = {t["asset_id"]: t["loading_percent"] for t in base["result"]["trafo_results"]}
        lo = {t["asset_id"]: t["loading_percent"] for t in ov["result"]["trafo_results"]}
        assert lo[dt_id] > 100 > lb[dt_id], (lb[dt_id], lo[dt_id])
        assert ov["result"]["power_balance"]["load_mw"] > base["result"]["power_balance"]["load_mw"]
        cmp = engineer.pj("/loadflow/compare", {"study_ids": study_ids, "labels": ["normal", "overloaded"]})
        assert cmp, "compare must return a consolidated comparison"
        # exports of the overloaded study parse back
        sid = study_ids[1]
        csv_txt = engineer.get(f"/loadflow/studies/{sid}/export?format=csv").text
        assert len(list(csv.reader(io.StringIO(csv_txt)))) > 20
        x = engineer.get(f"/loadflow/studies/{sid}/export?format=xlsx")
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(x.content), data_only=True)
        assert len(wb.sheetnames) >= 2 and any(DT_in_sheet(ws, dt_id) for ws in wb.worksheets), wb.sheetnames
        p = engineer.get(f"/loadflow/studies/{sid}/export?format=pdf")
        from pypdf import PdfReader
        txt = " ".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(p.content)).pages)
        assert "load" in txt.lower() and dt_id in txt, "PDF must contain the study content"
    finally:
        sim.post("/scenarios/stop", {"scenario_id": sc["scenario_id"]})
        for sid in study_ids:
            engineer.delete(f"/loadflow/studies/{sid}")


def DT_in_sheet(ws, token: str) -> bool:
    for row in ws.iter_rows(values_only=True):
        if any(isinstance(c, str) and token in c for c in row):
            return True
    return False
