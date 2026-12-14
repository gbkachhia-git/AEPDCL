"""Key figures of reports 1-4 and 6 recomputed INDEPENDENTLY from the fixture arrays (reference code lives in conftest.trap / below)."""
from __future__ import annotations

import pytest

from tests.reports.conftest import WIN, kpi_map, rows_by, table, trap

I0, I1 = WIN
TOL = 6e-4  # KPI values are rounded to 3 decimals


def seg(net, aid, col="p"):
    return net.S[aid][col].to_numpy()


def energy(net, aid, col="p", **kw):
    return trap(net.ts, seg(net, aid, col), I0, I1, **kw)


def exposure_hours(net, aid, col, pred):
    """Interval-weighted hours: sample i counts for ts[i+1]-ts[i]; the last window sample weighs 0."""
    arr = seg(net, aid, col)
    return sum((net.ts[i + 1] - net.ts[i]).total_seconds() / 3600.0 for i in range(I0, I1) if pred(arr[i]))


# ================================================================================================ 1. grid performance
def test_grid_performance_figures(preview, net):
    k = kpi_map(preview("grid_performance"))
    assert (k["Substations in scope"], k["Feeders in scope"], k["Distribution transformers in scope"], k["Smart meters in scope"], k["DER installations in scope"]) == (2, 3, 6, 12, 3)
    e_sub = energy(net, "SS01") + energy(net, "SS02")
    assert k["Energy imported at substations"] == pytest.approx(e_sub / 1000, abs=TOL)
    tot = [seg(net, "SS01")[i] + seg(net, "SS02")[i] for i in range(I0, I1 + 1)]  # one sample per 15-min bucket for both substations
    peak, avg = max(tot), sum(tot) / len(tot)
    assert k["Peak demand"] == pytest.approx(peak / 1000, abs=TOL)
    assert k["Average demand"] == pytest.approx(avg / 1000, abs=TOL)
    assert k["Load factor"] == pytest.approx(100 * avg / peak, abs=TOL)
    assert k["Peak demand time"] == net.ts[I0 + tot.index(peak)].strftime("%Y-%m-%d %H:%M")
    e_dt = sum(energy(net, d) for d in net.dt_def)
    assert k["Energy delivered at distribution transformers"] == pytest.approx(e_dt / 1000, abs=TOL)
    e_gen = energy(net, "SOL-01") + energy(net, "SOL-02")
    dis, chg = energy(net, "BESS-01", sign="pos"), energy(net, "BESS-01", sign="neg")
    assert k["DER generation (solar/wind/other)"] == pytest.approx(e_gen / 1000, abs=TOL)
    assert k["BESS net discharge"] == pytest.approx((dis - chg) / 1000, abs=TOL)
    supply = e_sub + e_gen + dis - chg
    assert k["Substation-to-DT energy gap"] == pytest.approx(100 * (supply - e_dt) / supply, abs=TOL)
    kvah = energy(net, "SS01", "s") + energy(net, "SS02", "s")
    assert k["Average power factor"] == pytest.approx(e_sub / kvah, abs=1e-4)
    v = [x for ss in ("SS01", "SS02") for x in seg(net, ss, "v")[I0:I1 + 1]]
    assert k["Minimum / maximum voltage"] == f"{min(v):.4f} / {max(v):.4f}"
    f = list(net.S["SS01"]["freq_hz"].to_numpy()[I0:I1 + 1]) + list(net.S["SS02"]["freq_hz"].to_numpy()[I0:I1 + 1])
    assert k["Average frequency"] == pytest.approx(sum(f) / len(f), abs=1e-4)
    assert k["Alerts raised"] == 6 and k["Critical alerts"] == 1  # raised at k = 45, 65, 70, 85, 90, 92; the k=5 alert is outside the window
    assert k["Outages overlapping the window"] == 2 and k["Customers interrupted"] == 6


def test_grid_performance_substation_table_and_alert_split(preview, net):
    p = preview("grid_performance")
    rows = rows_by(table(p, "Substation summary"), "substation_id")
    assert rows["SS01"]["energy_mwh"] == pytest.approx(energy(net, "SS01") / 1000, abs=1e-3)
    assert rows["SS02"]["peak_mw"] == pytest.approx(max(seg(net, "SS02")[I0:I1 + 1]) / 1000, abs=1e-3)
    assert (rows["SS01"]["feeders"], rows["SS01"]["dts"], rows["SS02"]["feeders"], rows["SS02"]["dts"]) == (2, 4, 1, 2)
    assert (rows["SS01"]["alerts"], rows["SS02"]["alerts"]) == (5, 1)  # SS01: under/over/overload/forecast/anomaly; SS02: DT-0005 overload
    sev = rows_by(table(p, "Alerts by severity"), "severity")
    assert sev["critical"]["count"] == 1 and sev["high"]["count"] == 2 and sev["medium"]["count"] == 2 and sev["low"]["count"] == 1


def test_grid_performance_scope_filters_partition_the_network(preview, net):
    whole = kpi_map(preview("grid_performance"))["Energy imported at substations"]
    s1 = kpi_map(preview("grid_performance", scope_type="substation", scope_id="SS01"))
    s2 = kpi_map(preview("grid_performance", scope_type="substation", scope_id="SS02"))
    assert s1["Energy imported at substations"] == pytest.approx(energy(net, "SS01") / 1000, abs=TOL)
    assert s1["Energy imported at substations"] + s2["Energy imported at substations"] == pytest.approx(whole, abs=2 * TOL)
    assert (s1["Feeders in scope"], s1["Distribution transformers in scope"], s2["Feeders in scope"]) == (2, 4, 1)
    z1 = kpi_map(preview("grid_performance", scope_type="zone", scope_id="Z1"))
    assert z1["Energy imported at substations"] == s1["Energy imported at substations"]
    # Region level (DISCOM > Region > Zone ...): the region holds both zones, so it equals the whole network; a zone is a strict part
    r1 = kpi_map(preview("grid_performance", scope_type="region", scope_id="R1"))
    assert r1["Energy imported at substations"] == pytest.approx(whole, abs=TOL)
    assert r1["Energy imported at substations"] > z1["Energy imported at substations"]
    bad = preview("grid_performance", scope_type="region", scope_id="Z1", expect=404)   # a zone id is not a region
    assert bad.status_code == 404


def test_grid_performance_narrower_window_changes_figures(client, net):
    a, b = net.ts[I0], net.ts[I0 + 30]
    body = {"report_id": "grid_performance", "params": {"range": "custom", "from": a.isoformat(), "to": b.isoformat(), "scope_type": "network"}}
    k = kpi_map(client.post("/api/v1/reports/preview", json=body, headers=net.headers["sysadmin"]).json())
    e = trap(net.ts, seg(net, "SS01"), I0, I0 + 30) + trap(net.ts, seg(net, "SS02"), I0, I0 + 30)
    assert k["Energy imported at substations"] == pytest.approx(e / 1000, abs=TOL)
    assert k["Energy imported at substations"] < kpi_map(client.post("/api/v1/reports/preview", json={**body, "params": {**body["params"], "to": net.ts[I1].isoformat()}}, headers=net.headers["sysadmin"]).json())["Energy imported at substations"]


# ================================================================================================ 2. substation performance
def test_substation_performance_figures(preview, net):
    p = preview("substation_performance")
    rows = rows_by(table(p, "Substation performance"), "substation_id")
    for ss in ("SS01", "SS02"):
        pk = max(seg(net, ss)[I0:I1 + 1])
        assert rows[ss]["peak_mw"] == pytest.approx(pk / 1000, abs=1e-3)
        assert rows[ss]["energy_mwh"] == pytest.approx(energy(net, ss) / 1000, abs=1e-2)
        assert rows[ss]["pf"] == pytest.approx(energy(net, ss) / energy(net, ss, "s"), abs=1e-4)
        assert rows[ss]["v_min"] == pytest.approx(min(seg(net, ss, "v")[I0:I1 + 1]), abs=1e-4)
    assert rows["SS01"]["ptrs"] == 2 and rows["SS01"]["ptr_mva"] == pytest.approx(15.0) and rows["SS02"]["ptrs"] == 1
    ptr_peak = max(max(seg(net, p_, "loading")[I0:I1 + 1]) for p_ in ("PTR-SS01-1", "PTR-SS01-2"))
    assert rows["SS01"]["ptr_peak_loading"] == pytest.approx(ptr_peak, abs=0.06)
    over = sum(1 for f in ("FDR-SS01-01", "FDR-SS01-02") if max(seg(net, f, "loading")[I0:I1 + 1]) > 100)
    assert rows["SS01"]["feeders_over"] == over
    ptr = rows_by(table(p, "Power transformers"), "asset_id")
    assert ptr["PTR-SS01-1"]["h80"] == pytest.approx(exposure_hours(net, "PTR-SS01-1", "loading", lambda x: x > 80), abs=6e-3)
    assert ptr["PTR-SS02-1"]["temp_max"] == pytest.approx(max(seg(net, "PTR-SS02-1", "temp")[I0:I1 + 1]), abs=0.06)
    assert kpi_map(p)["Substations reported"] == 2


# ================================================================================================ 3. feeder performance
def test_feeder_performance_figures(preview, net):
    p = preview("feeder_performance")
    rows = rows_by(table(p, "Feeder performance"), "feeder_id")
    assert set(rows) == {"FDR-SS01-01", "FDR-SS01-02", "FDR-SS02-01"}
    for f in rows:
        assert rows[f]["energy_mwh"] == pytest.approx(energy(net, f) / 1000, abs=1e-3)
        assert rows[f]["peak_kw"] == pytest.approx(max(seg(net, f)[I0:I1 + 1]), abs=0.06)
        assert rows[f]["load_peak"] == pytest.approx(max(seg(net, f, "loading")[I0:I1 + 1]), abs=0.06)
        assert rows[f]["h100"] == pytest.approx(exposure_hours(net, f, "loading", lambda x: x > 100), abs=6e-3)
        assert rows[f]["h80"] == pytest.approx(exposure_hours(net, f, "loading", lambda x: x > 80), abs=6e-3)
        assert rows[f]["dts"] == 2
    # closed-form losses: feeder input = Σ DT ÷ (1 − loss)
    assert rows["FDR-SS01-02"]["loss_pct"] == pytest.approx(20.0, abs=0.01)
    assert rows["FDR-SS01-01"]["loss_pct"] == pytest.approx(5.0, abs=0.01)
    kin = energy(net, "FDR-SS02-01")
    kout = sum(energy(net, d) for d in net.fd_dts["FDR-SS02-01"])
    assert rows["FDR-SS02-01"]["loss_pct"] == pytest.approx(100 * (kin - kout) / kin, abs=0.01)  # reverse-flow patch breaks the closed form here
    # voltage quality / outages
    assert rows["FDR-SS01-02"]["v_hours"] == pytest.approx(3.75, abs=1e-6)
    assert rows["FDR-SS01-01"]["v_hours"] == 0
    assert rows["FDR-SS02-01"]["v_hours"] == 0  # de-energised samples are an outage, not a violation
    assert rows["FDR-SS02-01"]["outages"] == 1 and rows["FDR-SS02-01"]["outage_min"] == pytest.approx(150.0)
    assert rows["FDR-SS01-01"]["outages"] == 1 and rows["FDR-SS01-01"]["outage_min"] == pytest.approx(300.0)  # O2 (DT-0001) clipped to window end
    assert rows["FDR-SS01-02"]["outages"] == 0 and rows["FDR-SS01-02"]["alerts"] == 2  # undervoltage (feeder) + overvoltage (DT-0004 on this feeder)
    k = kpi_map(p)
    assert k["Feeders above 100 % at peak"] == sum(1 for f in rows if max(seg(net, f, "loading")[I0:I1 + 1]) > 100)
    assert rows["FDR-SS02-01"]["loss_pct"] < 0  # export during reverse flow makes DT energy exceed feeder input → flagged as a data issue, not a loss
    assert k["Feeder loss warning / critical"] == "0 / 1"  # only FDR-SS01-02 (20 % ≥ 15 %)
    assert k["Outage minutes (feeder level)"] == pytest.approx(450.0)
    assert k["Total feeder input energy"] == pytest.approx(sum(energy(net, f) for f in rows) / 1000, abs=2e-3)


def test_feeder_scope_and_top_n_option(preview, net):
    p = preview("feeder_performance", scope_type="feeder", scope_id="FDR-SS01-02", options={"top_n": 5})
    rows = table(p, "Feeder performance")["rows"]
    assert [r["feeder_id"] for r in rows] == ["FDR-SS01-02"]
    p = preview("feeder_performance", options={"top_n": 2})
    ch = next(s for s in p["sections"] if s["type"] == "chart" and s["title"].startswith("Peak loading"))
    assert len(ch["series"][0]["x"]) == 2


# ================================================================================================ 4. transformer loading
def test_transformer_loading_figures(preview, net):
    p = preview("transformer_loading")
    rows = rows_by(table(p, "Transformer loading"), "asset_id")
    assert len(rows) == 9  # 3 PTR + 6 DT
    for tid, r in rows.items():
        arr = seg(net, tid, "loading")
        assert r["peak"] == pytest.approx(max(arr[I0:I1 + 1]), abs=0.06)
        assert r["avg"] == pytest.approx(sum(arr[I0:I1 + 1]) / (I1 - I0 + 1), abs=0.06)
        for key, thr in (("h80", 80), ("h90", 90), ("h100", 100)):
            assert r[key] == pytest.approx(exposure_hours(net, tid, "loading", lambda x, t=thr: x > t), abs=6e-3), (tid, key)
        assert r["temp_max"] == pytest.approx(max(seg(net, tid, "temp")[I0:I1 + 1]), abs=0.06)
    assert rows["DT-0001"]["now"] == 112.0 and rows["DT-0001"]["now_class"] == "overloaded"
    assert rows["PTR-SS01-1"]["now_class"] == "overloaded" and rows["DT-0003"]["now_class"] != "overloaded"
    k = kpi_map(p)
    peaks = {t: max(seg(net, t, "loading")[I0:I1 + 1]) for t in rows}
    assert k["Transformers in scope"] == 9
    assert k["Overloaded at peak (> 100 %)"] == sum(1 for v in peaks.values() if v > 100)
    assert k["Overloaded right now"] == 2
    assert k["Total overload exposure"] == pytest.approx(sum(exposure_hours(net, t, "loading", lambda x: x > 100) for t in rows), abs=0.02)
    cls = rows_by({"rows": [{"c": c, "n": n} for c, n in zip(next(s for s in p["sections"] if s["type"] == "chart" and "class" in s["title"])["series"][0]["x"],
                                                              next(s for s in p["sections"] if s["type"] == "chart" and "class" in s["title"])["series"][0]["y"])]}, "c")
    assert sum(v["n"] for v in cls.values()) == 9


def test_transformer_kind_option_and_scope(preview, net):
    only_power = table(preview("transformer_loading", options={"kind": "power"}), "Transformer loading")["rows"]
    assert {r["asset_id"] for r in only_power} == {"PTR-SS01-1", "PTR-SS01-2", "PTR-SS02-1"}
    dist = table(preview("transformer_loading", options={"kind": "distribution"}, scope_type="substation", scope_id="SS02"), "Transformer loading")["rows"]
    assert {r["asset_id"] for r in dist} == {"DT-0005", "DT-0006"}


# ================================================================================================ 6. voltage violation
def test_voltage_violation_exact_exposure(preview, net):
    p = preview("voltage_violation")
    rows = rows_by(table(p, "Assets with voltage violations"), "asset_id")
    assert set(rows) == {"FDR-SS01-02", "DT-0004"}
    f = rows["FDR-SS01-02"]
    assert (f["under_warn"], f["under_crit"], f["over_warn"], f["over_crit"], f["total_h"]) == (2.5, 1.25, 0, 0, 3.75)
    assert f["v_min"] == 0.88 and f["v_min_ts"] == net.ts[70].strftime("%Y-%m-%d %H:%M") and f["pct_time"] == pytest.approx(25.0)  # 3.75 h of 15 h monitored
    d = rows["DT-0004"]
    assert (d["over_warn"], d["over_crit"], d["under_warn"], d["total_h"]) == (1.5, 0.5, 0, 2.0)
    assert d["v_max"] == 1.12 and d["v_max_ts"] == net.ts[96].strftime("%Y-%m-%d %H:%M")
    k = kpi_map(p)
    assert (k["Assets with at least one violation"], k["Assets with critical violations"], k["Undervoltage assets"], k["Overvoltage assets"]) == (2, 2, 1, 1)
    assert k["Total violation exposure"] == pytest.approx(5.75)
    assert k["Lowest voltage"] == 0.88 and k["Highest voltage"] == 1.12
    assert k["De-energised exposure (excluded)"] == pytest.approx(7.5)  # DT-0005, DT-0006, FDR-SS02-01 × 2.5 h — an outage, not a violation
    assert k["Voltage alerts raised"] == 2
    al = table(p, "Voltage alerts in the window")["rows"]
    assert {r["category"] for r in al} == {"undervoltage", "overvoltage"}


def test_voltage_thresholds_are_configurable(client, net, preview):
    """Moving the warning band changes the classification (no hard-coded limits)."""
    r = client.put("/api/v1/settings", json={"values": {"threshold.voltage.normal_low": 0.9, "threshold.voltage.warning_low": 0.85}}, headers=net.headers["sysadmin"])
    assert r.status_code == 200, r.text
    try:
        rows = rows_by(table(preview("voltage_violation"), "Assets with voltage violations"), "asset_id")
        f = rows["FDR-SS01-02"]  # 0.93 is now normal; 0.88 is warning (0.85–0.90)
        assert (f["under_warn"], f["under_crit"]) == (1.25, 0)
    finally:
        client.put("/api/v1/settings", json={"values": {"threshold.voltage.normal_low": 0.95, "threshold.voltage.warning_low": 0.9}}, headers=net.headers["sysadmin"])
