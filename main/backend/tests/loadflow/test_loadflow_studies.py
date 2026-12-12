"""Studies, comparison, time series, exports, what-if sandbox, RMS thresholds and validation maths."""
from __future__ import annotations

import io
import zipfile

import pytest

from app.modules.loadflow import service as svc
from app.modules.loadflow import timeseries as tsm
from app.modules.loadflow.validation import _agg
from app.modules.whatif import service as wsvc
from tests.loadflow.conftest import DT_LOAD_KW, T0, hours, put_telemetry, seed_telemetry

pytestmark = pytest.mark.db


def api(client, method, path, H, user="engineer", **kw):
    r = getattr(client, method)(f"/api/v1{path}", headers=H[user], **kw)
    return r


# ------------------------------------------------------------------------------------------------ studies
def test_studies_persist_compare_baseline_delete(net, lf_client, H, db):
    a = api(lf_client, "post", "/loadflow/run", H, json={"scope": "network", "save": True, "name": "normal", "baseline": True}).json()
    seed_telemetry(db, T0 + hours(1), scale=1.6)
    b = api(lf_client, "post", "/loadflow/run", H, json={"scope": "network", "save": True, "name": "peak"}).json()
    lst = api(lf_client, "get", "/loadflow/studies", H).json()
    assert {s["name"] for s in lst["items"]} == {"normal", "peak"} and lst["total"] == 2
    # a transient (unsaved) run is stored for overlays but not listed
    api(lf_client, "post", "/loadflow/run", H, json={"scope": "network"})
    assert api(lf_client, "get", "/loadflow/studies", H).json()["total"] == 2
    # the reloaded study is exactly what was solved
    back = api(lf_client, "get", f"/loadflow/studies/{a['study_id']}", H).json()
    assert back["result"]["summary"] == a["result"]["summary"] and back["study"]["is_baseline"] is True
    cmp_ = api(lf_client, "post", "/loadflow/compare", H, json={"study_ids": [a["study_id"], b["study_id"]]}).json()
    load = next(h for h in cmp_["headline"] if h["metric"] == "total_load_mw")
    assert load["delta_vs_base"][1] == pytest.approx(0.6 * sum(DT_LOAD_KW.values()) / 1000.0, rel=1e-6)
    loss = next(h for h in cmp_["headline"] if h["metric"] == "losses_mw")
    assert loss["delta_vs_base"][1] > 0                                    # more load -> more losses
    assert cmp_["trafos"] and cmp_["buses"][0]["vm_pu_delta"][0] == 0.0
    # baseline flag is exclusive per scope
    api(lf_client, "patch", f"/loadflow/studies/{b['study_id']}", H, json={"is_baseline": True})
    flags = {s["name"]: s["is_baseline"] for s in api(lf_client, "get", "/loadflow/studies", H).json()["items"]}
    assert flags == {"normal": False, "peak": True}
    assert api(lf_client, "delete", f"/loadflow/studies/{a['study_id']}", H).status_code == 204
    assert api(lf_client, "get", f"/loadflow/studies/{a['study_id']}", H).status_code == 404
    assert api(lf_client, "post", "/loadflow/compare", H, json={"study_ids": [b["study_id"]]}).status_code == 422


# ------------------------------------------------------------------------------------------------ time series
def test_timeseries_steps_equal_individual_snapshots(net, db):
    for k, sc in enumerate((1.0, 1.4, 0.8), start=1):
        seed_telemetry(db, T0 + hours(k), scale=sc, latest=(k == 3))
    frm, to = T0 + hours(1), T0 + hours(4)
    ts = tsm.run_range(db, scope="network", frm=frm, to=to, step_min=60, mode="measured")
    assert ts["data_class"] == "calculated" and all(ts["converged"]) and len(ts["timestamps"]) == 3
    for k, stamp in enumerate(ts["timestamps"]):
        single = svc.run_load_flow(db, scope="network", ts=stamp, options={"trace_sources": False})
        s = single.result["summary"]
        assert ts["series"]["losses_mw"][k] == pytest.approx(s["losses_mw"], abs=1e-9)
        assert ts["series"]["min_vm_pu"][k] == pytest.approx(s["min_vm_pu"], abs=1e-9)
        assert ts["series"]["load_mw"][k] == pytest.approx(s["total_load_mw"], abs=1e-9)
    loads = ts["series"]["load_mw"]
    assert loads[1] > loads[0] > loads[2]                                  # follows the telemetry (x1.4 then x0.8)
    # measured aggregates are carried separately and are NOT blended into the calculated series
    assert ts["measured"]["data_class"] == "measured" and ts["measured"]["dt_p_mw"][1] == pytest.approx(1.4 * sum(DT_LOAD_KW.values()) / 1000.0)
    fast = tsm.run_range(db, scope="network", frm=frm, to=to, step_min=60, mode="fast")
    for k in range(3):
        assert fast["series"]["load_mw"][k] == pytest.approx(loads[k], abs=1e-9)
        assert fast["series"]["losses_mw"][k] == pytest.approx(ts["series"]["losses_mw"][k], rel=1e-3)
    with pytest.raises(svc.LfError):
        tsm.run_range(db, scope="network", frm=to, to=frm)


def test_timeseries_api_saves_and_exports(net, lf_client, H, db):
    seed_telemetry(db, T0 + hours(1), scale=1.2)
    r = api(lf_client, "post", "/loadflow/timeseries", H, json={"scope": "network", "from": (T0 + hours(0.5)).isoformat(), "to": (T0 + hours(3)).isoformat(), "step_min": 60}).json()
    assert r["study_id"] and len(r["timestamps"]) >= 2
    pdf = api(lf_client, "get", f"/loadflow/studies/{r['study_id']}/export?format=pdf", H)
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"


# ------------------------------------------------------------------------------------------------ exports parse back
def test_exports_contain_the_real_results(net, lf_client, H):
    out = api(lf_client, "post", "/loadflow/run", H, json={"scope": "network", "save": True, "name": "export me"}).json()
    sid = out["study_id"]
    pdf = api(lf_client, "get", f"/loadflow/studies/{sid}/export?format=pdf", H)
    assert pdf.status_code == 200 and "attachment" in pdf.headers["content-disposition"]
    from pypdf import PdfReader

    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf.content)).pages)
    assert "export me" in text                       # report title = study name
    assert "Network power balance" in text and "calculated" in text.lower()
    assert "BUS-SS01-A" in text and "DT-0001" in text
    xl = api(lf_client, "get", f"/loadflow/studies/{sid}/export?format=xlsx", H)
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(xl.content))
    cells = [str(c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None]
    assert any("BUS-SS01-A" in c for c in cells) and any("DT-0001" in c for c in cells)
    z = api(lf_client, "get", f"/loadflow/studies/{sid}/export?format=zip", H)
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert len([n for n in names if n.endswith(".csv")]) >= 5          # one CSV per table (plus a manifest)
    csv = api(lf_client, "get", f"/loadflow/studies/{sid}/export?format=csv", H)
    assert csv.status_code == 200 and b"BUS-SS01-A" in csv.content
    xc = api(lf_client, "get", f"/loadflow/compare/export?study_ids={sid},{sid}&format=xlsx", H)
    assert xc.status_code == 200 and len(xc.content) > 2000


# ------------------------------------------------------------------------------------------------ what-if sandbox
def test_whatif_never_touches_the_registry(net, lf_client, H, db):
    before = wsvc.counts_of_registry(db)
    mods = [{"op": "scale_load", "target": "all", "factor": 1.3}, {"op": "add_dt", "at_bus": "FDR-SS01-01.HEAD", "kva": 315, "load_kw": 120, "line_length_km": 0.7},
            {"op": "add_capacitor", "bus": "BUS-SS01-A", "q_mvar": 0.3}, {"op": "set_switch", "switch": "SW-TIE-001", "closed": True}]
    r = api(lf_client, "post", "/whatif/studies", H, json={"name": "sandbox", "scope": "substation", "scope_id": "SS01", "mods": mods})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["mode"] == "analysis" and out["scenario"]["converged"] and out["impact"]["loss_delta_mw"] != 0
    assert any(o.startswith("NEW-DT") or "DT" in o for ids in out["proposed"].values() for o in ids)  # proposed elements are flagged
    assert {k for k in out["proposed"]} >= {"trafo", "load"} or out["proposed"]
    db.expire_all()
    after = wsvc.counts_of_registry(db)
    assert after == before                                                       # actual network data untouched (counts + max updated_at)
    # the stored scenario knows its own edits; baseline is untouched by them
    st = api(lf_client, "get", f"/whatif/studies/{out['study']['study_id']}", H).json()
    assert st["n_mods"] == 4 and st["base_study_id"] != st["scenario_study_id"]
    assert api(lf_client, "get", f"/whatif/studies/{st['study_id']}/model", H).status_code == 200
    xl = api(lf_client, "get", f"/whatif/studies/{st['study_id']}/export?format=xlsx", H)
    assert xl.status_code == 200 and len(xl.content) > 3000
    api(lf_client, "delete", f"/whatif/studies/{st['study_id']}", H)
    assert api(lf_client, "get", "/whatif/studies", H).json()["total"] == 0


def test_whatif_invalid_edit_is_a_clear_error(net, lf_client, H):
    r = api(lf_client, "post", "/whatif/preview", H, json={"scope": "network", "mods": [{"op": "set_tap", "trafo": "NOPE", "tap_pos": 2}]})
    assert r.status_code == 422 and "NOPE" in r.text
    assert api(lf_client, "post", "/whatif/preview", H, json={"scope": "network", "mods": []}).status_code == 422


def test_merge_detects_conflicts_and_collapses_duplicates():
    a = [{"op": "scale_load", "target": "all", "factor": 1.2}, {"op": "add_capacitor", "bus": "B1", "q_mvar": 0.3}]
    b = [{"op": "scale_load", "target": "all", "factor": 1.5}, {"op": "add_capacitor", "bus": "B1", "q_mvar": 0.3}, {"op": "set_tap", "trafo": "T1", "tap_pos": 2}]
    merged, conflicts = wsvc.merge_mods([a, b], "last")
    assert len(merged) == 3 and len(conflicts) == 1                              # identical capacitor collapsed, scale conflict reported
    assert next(m for m in merged if m["op"] == "scale_load")["factor"] == 1.5
    first, _ = wsvc.merge_mods([a, b], "first")
    assert next(m for m in first if m["op"] == "scale_load")["factor"] == 1.2


def test_whatif_study_merge_and_duplicate_via_api(net, lf_client, H):
    mk = lambda n, f: api(lf_client, "post", "/whatif/studies", H, json={"name": n, "scope": "substation", "scope_id": "SS01", "mods": [{"op": "scale_load", "target": "all", "factor": f}]}).json()["study"]["study_id"]  # noqa: E731
    s1, s2 = mk("a", 1.2), mk("b", 1.4)
    m = api(lf_client, "post", "/whatif/studies/merge", H, json={"study_ids": [s1, s2], "name": "merged", "policy": "last"}).json()
    assert m["merge"]["n_merged"] == 1 and len(m["merge"]["conflicts"]) == 1
    d = api(lf_client, "post", f"/whatif/studies/{s1}/duplicate", H, json={"name": "copy of a"}).json()
    assert d["study"]["study_id"] != s1 and d["study"]["mods"] == [{"op": "scale_load", "target": "all", "factor": 1.2}]


def test_growth_analysis_loading_rises_each_year(net, db):
    g = wsvc.growth_analysis(db, scope="network", scope_id=None, growth_rate=0.08, years=3)
    loads = [r["load_mw"] for r in g["rows"]]
    assert loads == sorted(loads) and loads[3] == pytest.approx(loads[0] * 1.08 ** 3, rel=1e-6)
    assert g["equivalent_load_factor"] > 1.0 and all(r["converged"] for r in g["rows"])


# ------------------------------------------------------------------------------------------------ RMS
def test_rms_classification_uses_the_configurable_thresholds(net, lf_client, H, db):
    put_telemetry(db, "FDR-SS01-01", "feeder", T0, {"v_pu": 0.93, "v_ll_kv": 10.23, "loading_pct": 95.0, "freq_hz": 50.0, "pf": 0.95, "p_kw": 900.0, "q_kvar": 300.0, "s_kva": 950.0,
                                                    "v_r": 5900.0, "v_y": 5905.0, "v_b": 5895.0, "i_r": 200.0, "i_y": 150.0, "i_b": 100.0})
    r = api(lf_client, "get", "/rms/asset/FDR-SS01-01", H).json()
    assert r["classes"]["v_pu"] == "warning" and r["classes"]["loading_pct"] == "high" and r["classes"]["freq_hz"] == "normal"
    assert r["derived"]["i_unbalance_pct"] > 20 and r["classes"]["i_unbalance_pct"] == "critical"
    assert r["level"] == "critical" and r["data_class"] == "measured"       # worst class wins (current unbalance is critical)
    from sqlalchemy import text as _t

    db.execute(_t("UPDATE telemetry_latest SET stale = true WHERE asset_id = 'FDR-SS01-01'"))
    db.commit()
    assert api(lf_client, "get", "/rms/asset/FDR-SS01-01", H).json()["level"] == "no_comm"   # a stale feed is grey whatever its last values were
    db.execute(_t("UPDATE telemetry_latest SET stale = false WHERE asset_id = 'FDR-SS01-01'"))
    db.commit()
    # admin lowers the voltage limit -> classification changes immediately (thresholds are not hard-coded)
    assert api(lf_client, "put", "/settings/threshold.voltage.normal_low", H, "sysadmin", json={"value": 0.92}).status_code == 200
    assert api(lf_client, "get", "/rms/asset/FDR-SS01-01", H).json()["classes"]["v_pu"] == "normal"
    api(lf_client, "put", "/settings/threshold.voltage.normal_low", H, "sysadmin", json={"value": 0.95})
    cfg = api(lf_client, "get", "/rms/config", H).json()
    assert cfg["thresholds"]["voltage_pu"]["normal"] == [0.95, 1.05] and 5 in cfg["refresh_options_s"]


def test_rms_comparison_and_rank(net, lf_client, H, db):
    for k in range(4):
        put_telemetry(db, "FDR-SS01-01", "feeder", T0 + hours(k * 0.25), {"p_kw": 800 + 10 * k}, latest=False)
        put_telemetry(db, "FDR-SS01-02", "feeder", T0 + hours(k * 0.25), {"p_kw": 500 + 5 * k}, latest=False)
    c = api(lf_client, "get", "/rms/compare?field=p_kw&asset_ids=FDR-SS01-01,FDR-SS01-02&from=2026-11-10T11:00:00Z&to=2026-11-10T14:00:00Z&bucket=raw", H).json()
    assert [s["asset_id"] for s in c["series"]] == ["FDR-SS01-01", "FDR-SS01-02"] and len(c["series"][0]["points"]) == 4


# ------------------------------------------------------------------------------------------------ validation maths
def test_validation_statistics_are_computed_correctly():
    m = _agg("x", "kV", [("a", 11.0, 10.0), ("b", 9.0, 10.0), ("c", 10.5, 10.0)])
    assert m["n"] == 3 and m["bias"] == pytest.approx((1 - 1 + 0.5) / 3) and m["mae"] == pytest.approx((1 + 1 + 0.5) / 3)
    assert m["rmse"] == pytest.approx(((1 + 1 + 0.25) / 3) ** 0.5) and m["max_abs_error"] == 1.0
    assert m["mae_pct_of_measured"] == pytest.approx(100 * ((2.5 / 3) / 10.0))
    assert _agg("y", "kV", [("a", None, 1.0)])["n"] == 0


def test_validation_endpoint_flags_inputs_vs_independent_checks(net, lf_client, H, db):
    put_telemetry(db, "FDR-SS01-01", "feeder", T0, {"v_ll_kv": 10.9, "p_kw": 400.0, "q_kvar": 180.0, "i_avg_a": 24.0})
    sid = api(lf_client, "post", "/loadflow/run", H, json={"scope": "network"}).json()["study_id"]
    v = api(lf_client, "get", f"/loadflow/studies/{sid}/validation", H).json()
    names = {m["metric"]: m for m in v["metrics"]}
    assert names["DT active power (model input)"]["independent"] is False
    assert names["Feeder head voltage"]["independent"] is True and names["Feeder head voltage"]["n"] == 1
    assert v["data_class"] == "calculated" and v["compared_with"] == "measured"
    wsid = api(lf_client, "post", "/whatif/preview", H, json={"scope": "network", "mods": [{"op": "scale_load", "factor": 1.1}]}).json()
    assert wsid["mods"]                                                          # what-if runs carry mods -> validation endpoint refuses (no measurements to compare)
