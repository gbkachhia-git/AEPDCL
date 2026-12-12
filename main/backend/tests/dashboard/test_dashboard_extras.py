"""Chart data, exports, asset-registry view and AI-insight tests (independent oracles; see conftest for the data model)."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone

import numpy as np
import openpyxl
import pandas as pd
import pypdf
import pytest
from sqlalchemy import text

from dash_oracle import KPI, TH, live_df, window

UTC = timezone.utc


# ------------------------------------------------------------------------------------------------ chart data
BUCKET_S = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "6h": 21600, "1d": 86400}


def test_timeseries_demand_and_generation_match_the_arrays(net, api):
    f, t, ft, tt = window(net)
    d = api(f"/api/v1/dashboard/timeseries?range=custom&from={f}&to={t}", net.headers["viewer"])
    bs = BUCKET_S[d["range"]["bucket"]]
    S = net.S

    def bucketed(aid: str) -> pd.Series:  # per-asset bucket MEAN, exactly the documented method
        df = S[aid][(S[aid].ts >= ft.to_pydatetime()) & (S[aid].ts <= tt.to_pydatetime())]
        key = (df.ts.astype("int64") // 10**9 // bs) * bs
        return df.groupby(key).p.mean()

    demand = bucketed("SS01") + bucketed("SS02")
    solar = bucketed("SOL-01") + bucketed("SOL-02")
    bess = bucketed("BESS-01")
    got = {int(pd.Timestamp(p["ts"]).timestamp()): p for p in d["demand_generation"]}
    assert set(got) == set(demand.index) and len(got) >= 20
    for k, dem in demand.items():
        p = got[k]
        assert p["demand_mw"] == pytest.approx(dem / 1000, abs=0.0006)
        assert p["solar_mw"] == pytest.approx(solar[k] / 1000, abs=0.0006)
        assert p["bess_mw"] == pytest.approx(bess[k] / 1000, abs=0.0006)
        assert p["generation_mw"] == pytest.approx((solar[k] + max(bess[k], 0)) / 1000, abs=0.0006)  # BESS counts only while discharging
        assert p["gross_mw"] == pytest.approx((dem + solar[k] + max(bess[k], 0)) / 1000, abs=0.0006)
    # energy-by-source = bucket-average power × bucket hours (indicative)
    assert d["notes"]["energy_by_source"].startswith("integrated")
    e0, p0 = d["energy_by_source"][0], d["demand_generation"][0]
    assert e0["grid_mwh"] == pytest.approx(p0["demand_mw"] * bs / 3600, rel=1e-6)


def test_distributions_count_the_live_state(net, api):
    d = api("/api/v1/dashboard/timeseries?range=24h", net.headers["viewer"])
    L = live_df(net)
    fresh = L[~L.stale]
    alive = fresh[~((fresh.supply_ok == False) | (fresh.v_pu < 0.2))]  # noqa: E712
    xf = alive[alive.asset_type.isin(["power_transformer", "distribution_transformer"]) & alive.loading_pct.notna()]
    bins = {b["label"]: b for b in d["loading_distribution"]["transformers"]["bins"]}
    assert d["loading_distribution"]["transformers"]["n"] == len(xf)
    assert sum(b["count"] for b in bins.values()) == len(xf)
    assert bins[">100"]["count"] == int((xf.loading_pct > TH["l_high"]).sum()) == 2 and bins[">100"]["class"] == "critical"
    assert bins["90–100"]["count"] == int(((xf.loading_pct >= TH["l_warn"]) & (xf.loading_pct <= TH["l_high"])).sum())
    dt = alive[alive.asset_type == "distribution_transformer"]
    vb = {b["label"]: b["count"] for b in d["voltage_distribution"]["distribution_transformers"]["bins"]}
    assert sum(vb.values()) == len(dt) and vb["<0.90"] == int((dt.v_pu < TH["v_wl"]).sum()) == 1
    assert vb["1.05–1.10"] == int(((dt.v_pu > TH["v_nh"]) & (dt.v_pu <= TH["v_wh"])).sum()) == 1


def test_alarms_over_time_buckets_by_severity(net, api, db):
    from app.modules.alerts.models import Alert

    t0 = net.END - timedelta(hours=2)
    for i, (sev, dt_) in enumerate([("critical", 0), ("critical", 5), ("high", 70), ("low", 80)]):
        db.add(Alert(dedupe_key=f"S{i}|x", category="overloading", severity=sev, title="a", asset_id="DT-0001", raised_at=t0 + timedelta(minutes=dt_)))
    db.commit()
    d = api("/api/v1/dashboard/timeseries?range=24h", net.headers["viewer"])["alarms_over_time"]
    assert d["available"] is True
    tot = {s: sum(int(p.get(s, 0)) for p in d["points"]) for s in ("critical", "high", "medium", "low")}
    assert tot == {"critical": 2, "high": 1, "medium": 0, "low": 1}


# ------------------------------------------------------------------------------------------------ exports
def test_exports_contain_the_real_figures_and_are_audited(net, client, api, db):
    f, t, *_ = window(net)
    summ = api(f"/api/v1/dashboard/summary?range=custom&from={f}&to={t}", net.headers["viewer"])
    mw = KPI(summ, "active_power_mw")["value"]
    pdf = client.get(f"/api/v1/dashboard/export?format=pdf&range=custom&from={f}&to={t}&view=engineering", headers=net.headers["viewer"])
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf" and pdf.content[:4] == b"%PDF"
    text_ = "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(io.BytesIO(pdf.content)).pages)
    for needle in ("Grid Operations Dashboard Snapshot", "Active power demand", "Network losses", "Overloaded transformers", "Engineering view", "synthetic", "Definitions", "DT-0001"):
        assert needle.lower() in text_.lower(), needle
    assert f"{mw:,.3f}".rstrip("0").rstrip(".") in text_  # the exact live figure of the screen appears in the report
    xl = client.get(f"/api/v1/dashboard/export?format=xlsx&range=custom&from={f}&to={t}&view=executive", headers=net.headers["viewer"])
    wb = openpyxl.load_workbook(io.BytesIO(xl.content))
    cells = [str(c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None]
    assert "Summary" in wb.sheetnames and any("Active power demand" in c for c in cells) and any("DT-0001" in c for c in cells)
    cv = client.get(f"/api/v1/dashboard/export?format=csv&range=custom&from={f}&to={t}", headers=net.headers["viewer"])
    assert cv.status_code == 200 and "Active power demand" in cv.text and "Peak demand" in cv.text
    n = db.execute(text("SELECT count(*) FROM audit_log WHERE action = 'dashboard.export'")).scalar()
    assert n == 3


# ------------------------------------------------------------------------------------------------ asset registry with live state
def test_asset_view_filters_match_the_expected_sets(net, api):
    H = net.headers["assetmgr"]
    L = live_df(net)

    def ids(q: str) -> set[str]:
        out, page = set(), 1
        while True:
            r = api(f"/api/v1/dashboard/assets?page_size=7&page={page}&{q}", H)
            out |= {a["asset_id"] for a in r["items"]}
            if len(out) >= r["total"] or not r["items"]:
                assert len(out) == r["total"]
                return out
            page += 1

    fresh = L[~L.stale]
    alive = fresh[~((fresh.supply_ok == False) | (fresh.v_pu < 0.2))]  # noqa: E712
    xf = alive[alive.asset_type.isin(["power_transformer", "distribution_transformer"])]
    assert ids("type=power_transformer,distribution_transformer&loading_gt=100") == set(xf[xf.loading_pct > 100].asset_id) == {"DT-0001", "PTR-SS01-1"}
    assert ids("loading_gt=90") == set(xf[xf.loading_pct > 90].asset_id)  # defaults to transformer types
    assert ids("voltage_lt=0.95") == {"DT-0002", "DT-0004", "MTR-001"}
    assert ids("voltage_gt=1.05") == {"DT-0003"}
    assert ids("de_energised=true") == {"FDR-SS02-01", "DT-0005", "DT-0006"}
    assert ids("comm=stale") == {"MTR-005", "MTR-006"}
    assert ids("comm=never") == {"MTR-012"}
    assert ids("type=smart_meter&comm=ok") == {f"MTR-{i:03d}" for i in range(1, 12)} - {"MTR-005", "MTR-006"}
    assert ids("health=good") == {"PTR-SS01-1", "PTR-SS01-2", "PTR-SS02-1"} and "SS01" in ids("health=unknown")
    assert ids("type=feeder&feeder_id=FDR-SS01-01") == {"FDR-SS01-01"}
    assert ids("q=solar&type=solar_pv") == {"SOL-01", "SOL-02"}
    assert ids("org_unit=Z2&type=distribution_transformer") == {"DT-0005", "DT-0006"}


def test_asset_view_rows_have_live_state_and_sorting(net, api):
    r = api("/api/v1/dashboard/assets?type=distribution_transformer&sort=-loading_pct", net.headers["viewer"])
    loads = [a["live"]["loading_pct"] for a in r["items"]]
    assert loads == sorted(loads, reverse=True) and r["items"][0]["asset_id"] == "DT-0001" and r["items"][0]["live"]["loading_class"] == "critical"
    a = {x["asset_id"]: x for x in r["items"]}
    assert a["DT-0005"]["live"]["de_energised"] is True and a["DT-0005"]["live"]["loading_class"] is None  # dead assets get no misleading class
    assert a["DT-0002"]["live"]["voltage_class"] == "warning" and a["DT-0002"]["comm"] == "ok" and "geojson" not in a["DT-0002"]
    m = api("/api/v1/dashboard/assets?type=smart_meter", net.headers["viewer"])["items"]
    comm = {x["asset_id"]: x["comm"] for x in m}
    assert comm["MTR-005"] == "stale" and comm["MTR-012"] == "never" and comm["MTR-001"] == "ok"


def test_asset_export_csv_matches_the_listing(net, client, api):
    q = "type=distribution_transformer&sort=asset_id"
    total = api(f"/api/v1/dashboard/assets?{q}", net.headers["assetmgr"])["total"]
    r = client.get(f"/api/v1/dashboard/assets/export?{q}", headers=net.headers["assetmgr"])
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert r.status_code == 200 and len(rows) == total == 6 and rows[0]["asset_id"] == "DT-0001" and float(rows[0]["loading_pct"]) == pytest.approx(112.0)


def test_asset_view_requires_assets_read_and_respects_scope(net, api, db):
    db.execute(text("UPDATE users SET scope_org_unit_id = :z WHERE username = 'assetmgr'"), {"z": net.units["Z2"].id})
    db.commit()
    from app.core.deps import clear_principal_cache, clear_scope_cache

    clear_principal_cache()
    clear_scope_cache()
    r = api("/api/v1/dashboard/assets?type=distribution_transformer", net.headers["assetmgr"])
    assert {a["asset_id"] for a in r["items"]} == {"DT-0005", "DT-0006"}


# ------------------------------------------------------------------------------------------------ AI insights
@pytest.fixture()
def history(net, db):
    """21 days of HOURLY telemetry for two extra DTs (DT-0099: strong evening peak; DT-0098: voltage sags with loading).
    The daily peak is placed 12 h away from 'now' so the data — and the assertions — do not depend on the time of day the test runs."""
    from app.models.assets import Asset
    from app.modules.telemetry import repository as repo

    rng = np.random.default_rng(7)
    hours = pd.date_range(end=net.END, periods=21 * 24, freq="1h", tz="UTC")
    local_h = np.asarray((hours.tz_convert("Asia/Kolkata").hour + 24) % 24)
    peak_h = (local_h[-1] + 12) % 24
    dist = np.minimum(np.abs(local_h - peak_h), 24 - np.abs(local_h - peak_h))
    daily = 0.45 + 0.45 * np.exp(-(dist**2) / 8.0)
    trend = np.linspace(0.92, 1.10, len(hours))
    spec = {"DT-0099": (500, 1.00, 0.0003), "DT-0098": (200, 0.78, 0.0011)}  # rated kVA, load scale, voltage sag per % loading
    rows = []
    for aid, (rated, scale, sag) in spec.items():
        db.add(Asset(asset_id=aid, asset_type="distribution_transformer", name=f"{aid} {rated} kVA", org_unit_id=net.units["Z1S"].id, substation_id="SS01",
                     feeder_id="FDR-SS01-01", parent_asset_id="FDR-SS01-01", voltage_kv=11.0, rated_kva=float(rated), status="in_service"))
        loading = np.clip(100 * scale * daily * trend + rng.normal(0, 1.2, len(hours)), 5, None)
        v = 1.0 - sag * loading + 0.0003 * loading.mean() + rng.normal(0, 0.0012, len(hours))
        for t_, l_, v_ in zip(hours, loading, v):
            vals = {"loading_pct": float(l_), "v_pu": float(v_), "s_kva": float(l_ / 100 * rated), "p_kw": float(0.9 * l_ / 100 * rated), "temp_c": float(45 + 0.35 * l_)}
            rows.append(repo.normalize_message({"asset_id": aid, "ts": t_.to_pydatetime(), "asset_type": "distribution_transformer", "values": vals}))
    db.commit()
    repo.bulk_insert(db, rows)
    return {"hours": hours, "spec": spec}


def _insights(db):
    from app.modules.dashboard import insights

    return insights.compute_all(db)


def test_forecast_regression_path_and_voltage_prediction(net, history, db):
    res = _insights(db)
    assert {k: v["status"] for k, v in res["producers"].items()} == {n: "ok" for n in res["producers"]}
    items = {i["id"]: i for i in res["items"]}
    assert "predicted_overload:DT-0099" in items, (res["producers"], sorted(items))
    po = items["predicted_overload:DT-0099"]
    assert po["data_class"] == "forecast" and po["severity"] in ("high", "critical") and "regression" in po["method"]
    ev = po["evidence"]
    assert ev["metrics"] and ev["history_days"] >= 14 and ev["peak_forecast_pct"] >= 90 and 0.0 <= po["confidence"] <= 1.0
    assert ev["p_exceed"] == po["confidence"] and po["recommendation"]["actions"]  # probability from out-of-sample residuals; actionable
    vp = items["voltage_prediction:DT-0098"]
    assert vp["data_class"] == "forecast" and vp["confidence"] >= 0.5 and vp["evidence"]["predicted_v_pu"] < TH["v_nl"] - 0.003
    assert vp["evidence"]["current_v_pu"] >= TH["v_nl"] and vp["evidence"]["r2"] == vp["confidence"]
    assert res["producers"]["predicted_overload"]["regression_forecasts"] >= 1


def test_short_history_uses_a_labelled_projection_without_a_confidence(net, db):
    """The fixture alone has ~1.4 days of data: the engine cannot be trained, so a seasonal projection is used and labelled as such."""
    res = _insights(db)
    po = [i for i in res["items"] if i["kind"] == "predicted_overload"]
    for i in po:
        assert "seasonal-profile projection" in i["method"] and i["confidence"] is None and i["data_class"] == "forecast"
        assert "no prediction interval" in " ".join(i["evidence"]["warnings"])
    assert res["producers"]["predicted_overload"]["regression_forecasts"] == 0


def test_health_producer_assesses_every_transformer_and_persists_scores(net, db):
    res = _insights(db)
    meta = res["producers"]["equipment_health"]
    assert meta["assessed"] == 9 and sum(meta["by_risk"].values()) == 9  # 3 PTR + 6 DT, none skipped
    n = db.execute(text("SELECT count(*) FROM assets WHERE asset_type IN ('power_transformer','distribution_transformer') AND health_score IS NOT NULL")).scalar()
    assert n == 9


def test_loss_hotspots_follow_the_hv_energy_chain(net, db):
    """FDR-SS01-02 loses 20 % between its head and its DTs (fixture), FDR-SS01-01 5 %, FDR-SS02-01 8 %: only the first exceeds the 10 % warning."""
    res = _insights(db)
    hs = {i["asset"]["asset_id"]: i for i in res["items"] if i["kind"] == "loss_hotspot"}
    f2 = hs["FDR-SS01-02"]
    assert f2["severity"] in ("medium", "high") and f2["evidence"]["loss_pct"] == pytest.approx(20.0, abs=1.5) and f2["data_class"] == "calculated"
    assert all(i["asset"]["asset_type"] != "distribution_transformer" for i in hs.values())  # DT→meter losses are deliberately not evaluated
    others = [i for k, i in hs.items() if k != "FDR-SS01-02"]
    assert all(i["severity"] == "info" for i in others)  # below threshold ⇒ listed as information only, never as an alarm


def test_one_failing_producer_does_not_break_the_rest(net, db, monkeypatch):
    from app.modules.dashboard import insights

    def boom(ctx):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(insights, "PRODUCERS", [("predicted_overload", boom), *[p for p in insights.PRODUCERS if p[0] != "predicted_overload"]])
    res = insights.compute_all(db)
    assert res["producers"]["predicted_overload"]["status"] == "error" and "exploded" in res["producers"]["predicted_overload"]["error"]
    assert res["producers"]["equipment_health"]["status"] == "ok" and res["producers"]["loss_hotspot"]["status"] == "ok"


def test_insights_api_background_compute_scope_and_recompute(net, history, client, api, db):
    from app.modules.dashboard import insights

    insights.reset()
    first = api("/api/v1/dashboard/insights", net.headers["viewer"])
    assert first["status"] in ("computing", "pending", "ready")
    import time as _t

    for _ in range(120):
        d = api("/api/v1/dashboard/insights", net.headers["viewer"])
        if d["status"] == "ready" and not d["refreshing"]:
            break
        _t.sleep(1)
    assert d["status"] == "ready" and d["items"] and d["disclaimer"] and d["count_by_kind"].get("predicted_overload")
    assert all("_org" not in i for i in d["items"])
    # org scope: Zone-2 user only sees insights about Zone-2 assets (or network-wide recommendations without an asset)
    db.execute(text("UPDATE users SET scope_org_unit_id = :z WHERE username = 'viewer'"), {"z": net.units["Z2"].id})
    db.commit()
    from app.core.deps import clear_principal_cache, clear_scope_cache

    clear_principal_cache()
    clear_scope_cache()
    z2 = api("/api/v1/dashboard/insights", net.headers["viewer"])
    z2_assets = {a[0] for a in net.adef if a[3] == "Z2S"}
    assert all((i["asset"] is None) or i["asset"]["asset_id"] in z2_assets for i in z2["items"])
    assert len(z2["items"]) < len(d["items"])
