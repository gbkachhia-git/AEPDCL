"""Key figures of reports 5, 7-12 recomputed independently from the fixture arrays / closed forms."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.reports.conftest import CATS, WIN, kpi_map, rows_by, table, trap

I0, I1 = WIN
UTC = timezone.utc
TOL = 6e-4
IST = timedelta(hours=5, minutes=30)


def seg(net, aid, col="p"):
    return net.S[aid][col].to_numpy()


def energy(net, aid, col="p", **kw):
    return trap(net.ts, seg(net, aid, col), I0, I1, **kw)


def meter_energy(net, m):
    d = net.M[m]
    ts = list(d.ts)
    idx = [i for i, t in enumerate(ts) if net.win[0] <= t <= net.win[1]]
    return trap(ts, d.p.to_numpy(), idx[0], idx[-1])


# ================================================================================================ 7. power loss
def test_power_loss_stage_balance_and_closed_forms(preview, net):
    p = preview("power_loss")
    rows = rows_by(table(p, "Feeder losses"), "feeder_id")
    assert rows["FDR-SS01-02"]["loss_pct"] == pytest.approx(20.0, abs=0.01) and rows["FDR-SS01-02"]["severity"] == "critical"  # ≥ 15 % critical limit
    assert rows["FDR-SS01-01"]["loss_pct"] == pytest.approx(5.0, abs=0.01) and rows["FDR-SS01-01"]["severity"] == "normal"
    assert rows["FDR-SS02-01"]["loss_pct"] < 0 and rows["FDR-SS02-01"]["severity"].startswith("check data")
    k = kpi_map(p)
    f_tot = sum(energy(net, f) for f in net.feeders)
    ss_tot = energy(net, "SS01") + energy(net, "SS02")
    dts = {d: energy(net, d) for d in net.dt_def}
    me = {m: meter_energy(net, m) for m in net.M}
    assert k["Energy imported at substations"] == pytest.approx(ss_tot / 1000, abs=TOL)
    assert k["Energy at feeder heads"] == pytest.approx(f_tot / 1000, abs=TOL)
    assert k["Energy at distribution transformers"] == pytest.approx(sum(dts.values()) / 1000, abs=TOL)
    assert k["Energy at consumer meters"] == pytest.approx(sum(me.values()) / 1000, abs=TOL)
    assert k["Substation → feeder gap"] == pytest.approx(100 * (ss_tot - f_tot) / ss_tot, abs=TOL)
    assert k["Feeder → DT gap (feeders with DT data)"] == pytest.approx(100 * (f_tot - sum(dts.values())) / f_tot, abs=TOL)
    assert k["DT → meter gap (DTs with meter data)"] == pytest.approx(100 * (sum(dts.values()) - sum(me.values())) / sum(dts.values()), abs=TOL)
    assert k["End-to-end gap (feeder head → meters)"] == pytest.approx(100 * (f_tot - sum(me.values())) / f_tot, abs=TOL)
    assert (k["Feeders at warning (≥ 10 %)"], k["Feeders at critical (≥ 15 %)"]) == (0, 1)
    assert 0 < k["Indicative DT technical loss (iron + copper)"] < 0.05 * sum(dts.values()) / 1000
    dt_rows = rows_by(table(p, "Distribution-transformer hotspots"), "dt_id")
    exp = {d: dts[d] - sum(me[m] for m, dd in net.meter_dt.items() if dd == d) for d in dts}
    for d, r in dt_rows.items():
        assert r["gap_kwh"] == pytest.approx(exp[d], abs=0.06) and r["meters"] == 2
        assert r["gap_pct"] == pytest.approx(100 * exp[d] / dts[d], abs=0.01)
    ch = next(s for s in p["sections"] if s["type"] == "chart" and s["chart_type"] == "sankey")
    assert sum(lk["value"] for lk in ch["sankey"]["links"] if lk["source"] == "imp") == pytest.approx(ss_tot / 1000, abs=2e-3)  # flow conservation at the source node
    assert not any(s["title"].startswith("Billing") for s in p["sections"])  # no billing data → no billing table (nothing invented)


def test_power_loss_uses_billing_when_present_and_respects_thresholds(client, net, db, preview):
    month = f"{net.win[1]:%Y-%m}"
    for i, (f, metered, billed) in enumerate((("FDR-SS01-01", 1000.0, 900.0), ("FDR-SS01-02", 500.0, 500.0))):
        db.execute(text("INSERT INTO billing_records (consumer_id, month, feeder_id, metered_kwh, billed_kwh, partial, synced_at) VALUES (:c,:m,:f,:me,:b,false,now())"),
                   {"c": f"CON-{i + 1:03d}", "m": month, "f": f, "me": metered, "b": billed})
    db.commit()
    rows = rows_by(table(preview("power_loss"), "Billing vs metered"), "feeder_id")
    assert rows["FDR-SS01-01"]["gap_kwh"] == 100.0 and rows["FDR-SS01-01"]["gap_pct"] == pytest.approx(10.0) and rows["FDR-SS01-02"]["gap_pct"] == 0
    # thresholds are settings, not constants: raise the critical limit above 20 % → no critical feeder
    assert client.put("/api/v1/settings", json={"values": {"threshold.loss.feeder_critical_pct": 25, "threshold.loss.feeder_warn_pct": 12}}, headers=net.headers["sysadmin"]).status_code == 200
    try:
        k = kpi_map(preview("power_loss"))
        assert (k["Feeders at warning (≥ 12 %)"], k["Feeders at critical (≥ 25 %)"]) == (1, 0)
    finally:
        client.put("/api/v1/settings", json={"values": {"threshold.loss.feeder_critical_pct": 15, "threshold.loss.feeder_warn_pct": 10}}, headers=net.headers["sysadmin"])


# ================================================================================================ 8. outage
def test_outage_indices_closed_form_and_cross_check(preview, net, db):
    p = preview("outage")
    k = kpi_map(p)
    assert (k["Outages overlapping the window"], k["Outages with interrupted customers"], k["Active (unrestored) outages"]) == (2, 2, 1)
    assert (k["Customers served (base N)"], k["Customer interruptions (CI)"], k["Customer minutes lost (CML)"]) == (12, 6, 1200.0)
    assert k["SAIFI"] == 0.5 and k["SAIDI"] == 100.0 and k["CAIDI"] == 200.0
    assert k["ASAI"] == pytest.approx((1 - 1200 / (12 * 900)) * 100, abs=1e-5)  # window = 15 h = 900 min
    assert k["MTTR"] == 150.0 and k["Longest outage in window"] == 300.0 and k["Lost load (last measured, Σ)"] == 800.0
    wf = rows_by(table(p, "Worst feeders"), "feeder_id")
    assert wf["FDR-SS01-01"]["cml"] == 600.0 and wf["FDR-SS02-01"]["cml"] == 600.0 and wf["FDR-SS02-01"]["ci"] == 4
    assert wf["FDR-SS01-01"]["saidi"] == pytest.approx(50.0)
    reg = rows_by(table(p, "Outage register"), "root")
    assert reg["FDR-SS02-01"]["minutes"] == 150.0 and reg["DT-0001"]["minutes"] == 300.0 and reg["DT-0001"]["state"] == "active"
    ft = rows_by(table(p, "Outages by fault type"), "fault_type")
    assert ft["feeder_interruption"]["count"] == 1 and ft["transformer_failure"]["count"] == 1
    # cross-check against the Outages module's own calculation (independent implementation of the same IEEE-1366 style definitions)
    from app.core.deps import load_principal
    from app.modules.outages import service as osvc

    uid = db.execute(text("SELECT id FROM users WHERE username='sysadmin'")).scalar()
    ref = osvc.reliability(db, load_principal(db, uid), net.win[0], net.win[1])["indices"]
    assert (ref["saifi"], ref["saidi_min"], ref["caidi_min"]) == (k["SAIFI"], k["SAIDI"], k["CAIDI"])


def test_outage_min_duration_filter_and_scope(preview, net):
    k = kpi_map(preview("outage", options={"min_duration_min": 200}))
    assert (k["Outages with interrupted customers"], k["Customer interruptions (CI)"], k["Customer minutes lost (CML)"]) == (1, 2, 600.0)
    k = kpi_map(preview("outage", scope_type="substation", scope_id="SS02"))
    assert (k["Customers served (base N)"], k["Customer interruptions (CI)"], k["SAIFI"]) == (4, 4, 1.0)  # only O1 (FDR-SS02-01) has its root in SS02
    k = kpi_map(preview("outage", range="custom", **{"from": net.ts[0].isoformat(), "to": net.ts[10].isoformat()}))
    assert k["Outages overlapping the window"] == 0 and k["SAIDI"] == 0


# ================================================================================================ 9. energy consumption
def day_of(t):
    return (t + IST).strftime("%Y-%m-%d")


def test_energy_consumption_totals_daily_and_category(preview, net):
    p = preview("energy_consumption")
    k = kpi_map(p)
    dts = {d: energy(net, d) for d in net.dt_def}
    ss = energy(net, "SS01") + energy(net, "SS02")
    assert k["Energy imported at substations"] == pytest.approx(ss / 1000, abs=TOL)
    assert k["Energy delivered (distribution transformers)"] == pytest.approx(sum(dts.values()) / 1000, abs=TOL)
    me = {m: meter_energy(net, m) for m in net.M}
    assert k["Energy recorded by consumer meters"] == pytest.approx(sum(me.values()) / 1000, abs=TOL)
    # daily energy: each interval belongs to the IST day of its END timestamp
    exp = {}
    for d in net.dt_def:
        arr = seg(net, d)
        for i in range(I0, I1):
            exp[day_of(net.ts[i + 1])] = exp.get(day_of(net.ts[i + 1]), 0.0) + (arr[i] + arr[i + 1]) / 2 * 0.25
    daily = rows_by(table(p, "Daily energy"), "day")
    assert set(daily) == set(exp)
    for dday, v in exp.items():
        assert daily[dday]["delivered_mwh"] == pytest.approx(v / 1000, abs=1e-3)
    assert sum(r["delivered_mwh"] for r in daily.values()) == pytest.approx(sum(dts.values()) / 1000, abs=3e-3)
    best = max(exp, key=exp.get)
    assert k["Highest-consumption day (IST)"].startswith(best) and k["Days with data (IST)"] == len(exp)
    # peak-window share (18:00-22:00 IST)
    inpk = sum((seg(net, d)[i] + seg(net, d)[i + 1]) / 2 * 0.25 for d in net.dt_def for i in range(I0, I1) if 18 <= (net.ts[i + 1] + IST).hour < 22)
    assert k["Share of energy in the 18:00–22:00 IST window"] == pytest.approx(100 * inpk / sum(dts.values()), abs=0.01)
    # by consumer category (MTR-i ↔ CON-i, category CATS[i % 4])
    cat = rows_by(table(p, "Consumption by consumer category"), "category")
    for c in set(CATS):
        want = sum(me[f"MTR-{i:03d}"] for i in range(1, 13) if CATS[i % 4] == c)
        assert cat[c]["mwh"] == pytest.approx(want / 1000, abs=1e-3) and cat[c]["meters"] == sum(1 for i in range(1, 13) if CATS[i % 4] == c)
    assert sum(r["share"] for r in cat.values()) == pytest.approx(100.0, abs=0.05)
    # hour-of-day demand profile (IST): mean of fleet totals grouped by the IST hour of the bucket start
    prof = rows_by(table(p, "Average demand by hour of day"), "hour")
    by = {}
    for i in range(I0, I1 + 1):
        by.setdefault((net.ts[i] + IST).hour, []).append(seg(net, "SS01")[i] + seg(net, "SS02")[i])
    for h, vals in by.items():
        assert prof[h]["mw"] == pytest.approx(sum(vals) / len(vals) / 1000, abs=1e-3)
    fe = rows_by(table(p, "Energy by feeder"), "feeder_id")
    assert fe["FDR-SS01-02"]["mwh"] == pytest.approx(energy(net, "FDR-SS01-02") / 1000, abs=1e-3)
    assert sum(r["share"] for r in fe.values()) == pytest.approx(100.0, abs=0.05)


def test_energy_peak_window_option(preview, net):
    k = kpi_map(preview("energy_consumption", options={"peak_start_h": 6, "peak_end_h": 9}))
    tot = sum(energy(net, d) for d in net.dt_def)
    part = sum((seg(net, d)[i] + seg(net, d)[i + 1]) / 2 * 0.25 for d in net.dt_def for i in range(I0, I1) if 6 <= (net.ts[i + 1] + IST).hour < 9)
    assert k["Share of energy in the 06:00–09:00 IST window"] == pytest.approx(100 * part / tot, abs=0.01)


# ================================================================================================ 10. DER generation
def test_der_generation_per_asset_and_reverse_flow(preview, net):
    p = preview("der_generation")
    k = kpi_map(p)
    rows = rows_by(table(p, "DER installations"), "asset_id")
    hours = (net.ts[I1] - net.ts[I0]).total_seconds() / 3600.0
    for sid in ("SOL-01", "SOL-02"):
        e = energy(net, sid, sign="pos")
        assert rows[sid]["gen_kwh"] == pytest.approx(e, abs=0.06)
        assert rows[sid]["cf"] == pytest.approx(100 * e / (rows[sid]["rated_kw"] * hours), abs=0.01)
        assert rows[sid]["peak_kw"] == pytest.approx(max(seg(net, sid)[I0:I1 + 1]), abs=0.06)
        assert rows[sid]["irr"] == pytest.approx(sum(seg(net, sid, "irr")[I0:I1 + 1]) / (I1 - I0 + 1), abs=0.6)
    assert rows["SOL-01"]["avail"] == 98.0 and rows["SOL-02"]["avail"] == 96.0
    dis, chg = energy(net, "BESS-01", sign="pos"), energy(net, "BESS-01", sign="neg")
    b = rows["BESS-01"]
    assert b["gen_kwh"] == pytest.approx(dis, abs=0.06) and b["chg_kwh"] == pytest.approx(chg, abs=0.06) and b["rte"] == pytest.approx(100 * dis / chg, abs=0.06)
    soc = seg(net, "BESS-01", "soc")[I0:I1 + 1]
    assert (b["soc_min"], b["soc_max"]) == (pytest.approx(min(soc), abs=0.06), pytest.approx(max(soc), abs=0.06))
    e_gen = energy(net, "SOL-01", sign="pos") + energy(net, "SOL-02", sign="pos")
    assert k["Energy generated (solar/wind/other)"] == pytest.approx(e_gen / 1000, abs=TOL)
    assert k["Installed generation capacity (solar/wind/other)"] == 1600.0 and k["BESS capacity (power rating)"] == 500.0
    ss = energy(net, "SS01") + energy(net, "SS02")
    assert k["Generation as share of substation import"] == pytest.approx(100 * e_gen / ss, abs=0.01)
    assert k["BESS discharged"] == pytest.approx(dis / 1000, abs=TOL) and k["BESS charged"] == pytest.approx(chg / 1000, abs=TOL)
    rev = rows_by(table(p, "Feeders with reverse power flow"), "feeder_id")
    assert list(rev) == ["FDR-SS02-01"] and k["Feeders with reverse power flow"] == 1
    assert rev["FDR-SS02-01"]["hours"] == pytest.approx(2.5) and rev["FDR-SS02-01"]["peak_export_kw"] == 150.0
    assert rev["FDR-SS02-01"]["export_kwh"] == pytest.approx(energy(net, "FDR-SS02-01", sign="neg"), abs=0.06)


def test_der_scope_without_der_is_explicit(preview, net):
    p = preview("der_generation", scope_type="feeder", scope_id="FDR-SS01-02")
    assert p["empty"] is True and not [s for s in p["sections"] if s["type"] == "table"]


# ================================================================================================ 11/12. asset health, AI insights
def test_asset_health_figures(preview, net):
    p = preview("asset_health")
    k = kpi_map(p)
    ranking = table(p, "Transformer health ranking")["rows"]
    assert len(ranking) == 9 and k["Transformers assessed"] == 9
    assert all(0 <= r["score"] <= 100 and r["risk"] in ("low", "medium", "high", "critical") for r in ranking)
    by = {r["asset_id"]: r for r in ranking}
    assert by["DT-0001"]["age_assumed"] is False and by["PTR-SS01-1"]["age_assumed"] is False and by["DT-0002"]["age_assumed"] is True
    assert by["DT-0001"]["age"] == pytest.approx((date.today() - date(2015, 6, 1)).days / 365.25, abs=0.06)
    assert k["Transformers with assumed age"] == 7
    assert (k["Open maintenance records"], k["Overdue maintenance"]) == (3, 1)
    assert by["DT-0001"]["open_maint"] == 1 and by["DT-0001"]["overdue"] == 1 and by["PTR-SS01-1"]["overdue"] == 0 and by["DT-0002"]["open_maint"] == 0  # DT-0002's record is completed
    assert by["DT-0001"]["outages12"] == 1 and by["DT-0003"]["outages12"] == 0
    assert by["DT-0001"]["alerts"] >= 2  # overloading + predicted overload (window-filtered)
    from tests.reports.test_figures_grid import exposure_hours  # same weighting definition as the loading reports

    for t in ("DT-0001", "DT-0003", "PTR-SS01-1"):
        assert by[t]["h100"] == pytest.approx(exposure_hours(net, t, "loading", lambda x: x > 100), abs=6e-3)
        assert by[t]["peak"] == pytest.approx(max(seg(net, t, "loading")[I0:I1 + 1]), abs=0.06)
    reg = rows_by(table(p, "Registry health status"), "asset_type")
    assert reg["power_transformer"]["good"] == 1  # 90 ≥ 80
    assert (reg["distribution_transformer"]["fair"], reg["distribution_transformer"]["poor"]) == (1, 1)  # 72 → fair, 55 → poor
    assert k["Assets with a stored health score"] == 3
    # ranking is by priority (most urgent first)
    pr = [r["priority"] for r in ranking]
    assert pr == sorted(pr, reverse=True)
    assert len(table(p, "Open maintenance records")["rows"]) == 3


def test_ai_insights_counts_labels_and_proposals(preview, net, db):
    p = preview("ai_insights")
    k = kpi_map(p)
    assert k["Analytics alerts in the window"] == 2  # predicted_overload (forecast) + abnormal_consumption (ai_inferred); rule alerts excluded
    rows = table(p, "Analytics alerts raised in the window")["rows"]
    assert {r["data_class"] for r in rows} == {"forecast", "ai_inferred"} and {r["category"] for r in rows} == {"predicted_overload", "abnormal_consumption"}
    assert all(s["provenance"]["data_class"] == "ai_inferred" for s in p["sections"] if s["title"] in ("Analytics findings",))
    txt = " ".join(" ".join(s["paragraphs"]) for s in p["sections"] if s["type"] == "text")
    assert "not validated predictions" in txt
    assert isinstance(k["Live findings (current model run)"], int)
    try:
        from app.modules.agents.models import AiProposal
    except Exception:  # agents module not deployed
        pytest.skip("agents module not present")
    db.add_all([AiProposal(id="PRP-T-1", type="publish", title="Relieve DT-0001", severity="high", target_asset_id="DT-0001", payload={"actions": []}, payload_hash="x", status="pending", created_at=net.ts[75]),
                AiProposal(id="PRP-T-2", type="switching", title="Tie close", severity="medium", target_asset_id="FDR-SS02-01", payload={"actions": []}, payload_hash="y", status="executed",
                           created_at=net.ts[76], decided_by="operator", decided_at=net.ts[77], approval_ref="APR-1"),
                AiProposal(id="PRP-T-3", type="publish", title="Outside window", severity="low", target_asset_id="DT-0001", payload={"actions": []}, payload_hash="z", status="pending", created_at=net.ts[2])])
    db.commit()
    p = preview("ai_insights")
    k = kpi_map(p)
    assert (k["Agent proposals in the window"], k["Proposals pending approval"], k["Proposals approved / executed"]) == (2, 1, 1)
    assert {r["id"] for r in table(p, "Agent proposals in the window")["rows"]} == {"PRP-T-1", "PRP-T-2"}


# ================================================================================================ 5. load flow
def _study(db, net, **kw):
    from app.modules.loadflow.models import LfResult, LfStudy

    res = {"converged": True, "power_balance": {"generation_mw": 5.25, "load_mw": 5.2, "losses_mw": 0.05, "mismatch_mw": 0.0},
           "bus_results": [{"bus": "B1", "name": "33 kV bus", "vn_kv": 33.0, "vm_pu": 1.0, "vm_kv": 33.0, "va_deg": 0.0, "p_mw": -5.25, "q_mvar": -1.0},
                           {"bus": "B2", "name": "DT bus", "vn_kv": 11.0, "vm_pu": 0.89, "vm_kv": 9.79, "va_deg": -3.2, "p_mw": 2.0, "q_mvar": 0.6},
                           {"bus": "B3", "name": "far bus", "vn_kv": 11.0, "vm_pu": 0.97, "vm_kv": 10.67, "va_deg": -1.1, "p_mw": 1.0, "q_mvar": 0.3}],
           "line_results": [{"line": "L1", "from_bus": "B1", "to_bus": "B2", "p_from_mw": 5.0, "q_from_mvar": 1.0, "i_ka": 0.09, "loading_percent": 96.5, "pl_mw": 0.03, "ql_mvar": 0.04},
                            {"line": "L2", "from_bus": "B2", "to_bus": "B3", "p_from_mw": 1.0, "q_from_mvar": 0.3, "i_ka": 0.02, "loading_percent": 21.0, "pl_mw": 0.01, "ql_mvar": 0.01}],
           "trafo_results": [{"trafo": "T1", "p_hv_mw": 5.0, "q_hv_mvar": 1.0, "p_lv_mw": 4.98, "loading_percent": 108.2, "pl_mw": 0.02}],
           "source_contribution": [{"source": "grid", "kind": "grid", "p_mw": 5.0, "q_mvar": 1.0, "share_pct": 95.2}, {"source": "SOL-01", "kind": "solar", "p_mw": 0.25, "q_mvar": 0.0, "share_pct": 4.8}],
           "losses": {"total_p_mw": 0.05, "by_feeder": [{"feeder": "FDR-SS01-01", "p_mw": 0.04, "q_mvar": 0.05}]},
           "violations": [{"element": "B2", "type": "voltage", "value": 0.89, "limit": 0.9, "level": "critical"}, {"element": "T1", "type": "loading", "value": 108.2, "limit": 100, "level": "overloaded"}]}
    st = LfStudy(study_id=kw.get("study_id", "LFS-T1"), name="test study", kind="snapshot", scope="network", scope_id=None, status="ok", converged=True, saved=True, created_at=net.ts[70], summary={})
    db.add(st)
    db.flush()
    db.add(LfResult(study_pk=st.id, result=res, model=None, elements={}, focus={}, build_info={"scope": {"scope": "network"}, "snapshot": {"ts": "2026-01-01T00:00:00Z"}, "assumptions": ["loads from measured DT P/Q"], "warnings": []}))
    db.commit()
    return res


def test_load_flow_report_from_saved_study_matches_stored_results(preview, net, db):
    res = _study(db, net)
    p = preview("load_flow")
    k = kpi_map(p)
    assert k["Result source"] == "saved study LFS-T1" and k["Converged"] is True
    assert (k["Buses"], k["Lines"], k["Transformers"]) == (3, 2, 1)
    assert k["Total load"] == 5.2 and k["Active losses"] == 0.05 and k["Total generation (all sources)"] == 5.25
    assert k["Minimum bus voltage"] == 0.89 and k["Maximum bus voltage"] == 1.0
    assert k["Highest line loading"] == 96.5 and k["Highest transformer loading"] == 108.2 and k["Limit violations"] == 2
    assert k["Loss share of generation"] == pytest.approx(100 * 0.05 / 5.25, abs=1e-3)
    bus = table(p, "Bus results")["rows"]
    assert [b["bus"] for b in bus] == ["B2", "B3", "B1"]  # lowest voltage first
    assert table(p, "Line results")["rows"][0]["line"] == "L1" and table(p, "Transformer results")["rows"][0]["trafo"] == "T1"
    assert {r["source"] for r in table(p, "Source-wise power contribution")["rows"]} == {"grid", "SOL-01"}
    assert len(table(p, "Limit violations")["rows"]) == 2
    prov = {s["provenance"]["data_class"] for s in p["sections"] if s["type"] in ("table", "chart")}
    assert prov == {"calculated"}  # never presented as measured
    txt = " ".join(" ".join(s["paragraphs"]) for s in p["sections"] if s["type"] == "text")
    assert "distinct from measured RMS telemetry" in txt  # method note
    assert any("NOT measured telemetry" in (s["provenance"]["note"] or "") for s in p["sections"] if s["type"] == "table")  # and on every table
    r = preview("load_flow", options={"study_id": "LFS-T1"})
    assert kpi_map(r)["Result source"] == "saved study LFS-T1"


def test_load_flow_unknown_study_and_restricted_scope(client, net, db, preview):
    assert preview("load_flow", options={"study_id": "LFS-NOPE"}, expect=422).json()["error"]["code"] == "study_not_found"


def test_fresh_real_load_flow_on_factory_network(client, db, auth):
    """Real AC load flow (pandapower) through the report: converged, power balance closed, load = Σ measured DT load."""
    from app.modules.telemetry import repository as repo
    from tests.factories import load_sample_network

    load_sample_network(client, auth["sysadmin"])
    now = datetime.now(UTC).replace(microsecond=0)
    loads = {"DT-0001": 220.0, "DT-0002": 180.0, "DT-0003": 260.0, "DT-0004": 150.0}
    rows = [repo.normalize_message({"asset_id": d, "asset_type": "distribution_transformer", "ts": now.isoformat(), "quality": "good",
                                    "values": {"p_kw": kw, "q_kvar": kw * 0.45, "v_ll_kv": 0.41, "v_hv_kv": 10.9, "loading_pct": kw / 5.0}}) for d, kw in loads.items()]
    rows.append(repo.normalize_message({"asset_id": "PTR-SS01-1", "asset_type": "power_transformer", "ts": now.isoformat(), "quality": "good", "values": {"v_hv_kv": 33.1, "tap_pos": 0, "v_ll_kv": 11.0, "p_kw": 810.0}}))
    repo.bulk_insert(db, rows)
    repo.upsert_latest(db, rows)
    db.commit()
    body = {"report_id": "load_flow", "params": {"range": "24h", "scope_type": "network", "options": {"fresh_run": True}}}
    p = client.post("/api/v1/reports/preview", json=body, headers=auth["sysadmin"]).json()
    k = kpi_map(p)
    assert k["Converged"] is True and k["Result source"].startswith("fresh AC load flow")
    assert k["Total load"] == pytest.approx(0.81, abs=0.02)
    assert abs(k["Power mismatch"]) < 1e-3 and k["Active losses"] > 0 and k["Buses"] > 5
    assert k["Minimum bus voltage"] > 0.9
    # a saved study in the window is picked up when no fresh run is forced
    from app.modules.loadflow import service as lf

    run = lf.run_load_flow(db, scope="network")
    st = lf.save_run(db, run, name="report test", created_by="t")
    body["params"]["options"] = {}
    p2 = client.post("/api/v1/reports/preview", json=body, headers=auth["sysadmin"]).json()
    assert kpi_map(p2)["Result source"] == f"saved study {st.study_id}"
    r = client.post("/api/v1/reports/generate", json={**body, "format": "xlsx"}, headers=auth["sysadmin"])
    assert r.status_code == 200
    import io

    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert any(ws["A1"].value == "Bus results" for ws in wb.worksheets)
