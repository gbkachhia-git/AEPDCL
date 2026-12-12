"""ANALYTICS HTTP API: RBAC, strict JSON, pagination/filters, exports parsed back, org scoping, caching/persistence, settings."""
from __future__ import annotations

import io
import json

import pytest

from tests.analytics.test_forecast import seasonal, world  # noqa: F401  (fixture re-use)

B = "/api/v1/analytics"
LOSS_URLS = ["/losses/summary", "/losses/ranking?level=feeder", "/losses/hotspots", "/losses/node/FDR-A", "/losses/sankey", "/losses/trend", "/losses/screens",
             "/losses/load-factor", "/losses/regions", "/losses/geo?level=feeder", "/energy/summary", "/energy/periods", "/energy/categories", "/energy/der"]


def strict(resp):
    """Parse refusing NaN/Infinity (invalid JSON that browsers cannot parse)."""
    def bad(c):
        raise ValueError("non-finite JSON constant " + c)
    return json.loads(resp.text, parse_constant=bad)


def test_requires_authentication(client):
    for u in ("/losses/summary", "/energy/summary", "/forecast", "/overloads", "/anomalies", "/health", "/status"):
        assert client.get(B + u).status_code == 401


def test_all_endpoints_ok_and_strict_json(client, auth, db, mini):
    mini(solar=True, ratios={"MTR-1": 0.88})
    for u in LOSS_URLS:
        r = client.get(B + u, headers=auth["discomadmin"])
        assert r.status_code == 200, (u, r.text[:300])
        strict(r)


def test_rbac_read_roles_and_manage_permission(client, auth, db, mini, monkeypatch):
    import app.modules.analytics.hooks as hooks
    monkeypatch.setattr(hooks, "refresh_all", lambda: {})          # the endpoint only starts the worker; keep it from touching the DB during teardown
    mini()
    for who in ("viewer", "analyst", "operator", "engineer", "assetmgr"):
        assert client.get(B + "/losses/summary", headers=auth[who]).status_code == 200, who
    assert client.post(B + "/refresh", headers=auth["viewer"]).status_code == 403
    assert client.post(B + "/refresh", headers=auth["discomadmin"]).status_code == 202


def test_summary_matches_engine_and_discloses_method(client, auth, db, mini):
    p = mini(ratios={"MTR-1": 0.9})
    s = strict(client.get(B + "/losses/summary", headers=auth["discomadmin"]))
    k = s["kpis"]
    billed = sum(v * 24 * (0.9 if m == "MTR-1" else 1.0) for m, v in {"MTR-1": 100, "MTR-2": 50, "MTR-3": 80, "MTR-4": 60}.items())
    assert k["input_kwh"] == pytest.approx(p["p_sub"] * 24, rel=1e-9) and k["billed_kwh"] == pytest.approx(billed, rel=1e-9)
    assert k["total_loss_pct"] == pytest.approx((1 - billed / (p["p_sub"] * 24)) * 100, rel=1e-9)
    assert s["data_class"] == "calculated" and "pro-rated" in s["billing"]["basis"] and "100% collection" in s["atc_basis"]
    assert set(s["validation"]) >= {"ptr_stage", "line_stage", "dt_stage"} and s["window"]["coverage_pct"] == 100.0
    assert "zone" in s["regions"] and s["thresholds_pct"]["feeder"]["critical"] == 15


def test_ranking_paging_filter_sort_and_search(client, auth, db, mini):
    mini(ratios={"MTR-4": 0.7})
    h = auth["discomadmin"]
    r = strict(client.get(B + "/losses/ranking?level=dt&page_size=2&sort=-loss_pct", headers=h))
    assert r["total"] == 3 and len(r["items"]) == 2 and r["items"][0]["id"] == "DT-B1"
    assert r["items"][0]["cumulative_loss_pct"] >= r["items"][1]["cumulative_loss_pct"]
    p2 = strict(client.get(B + "/losses/ranking?level=dt&page_size=2&page=2", headers=h))
    assert len(p2["items"]) == 1
    sev = strict(client.get(B + "/losses/ranking?level=feeder&severity=critical", headers=h))
    assert [i["id"] for i in sev["items"]] == ["FDR-B"] and sev["facets"]["critical"] == 1
    q = strict(client.get(B + "/losses/ranking?level=dt&q=a1", headers=h))
    assert [i["id"] for i in q["items"]] == ["DT-A1"]
    assert client.get(B + "/losses/ranking?level=nonsense", headers=h).status_code == 422
    assert client.get(B + "/losses/node/NOPE", headers=h).status_code == 404
    assert client.get(B + "/losses/sankey?scope=zone:NOPE", headers=h).status_code == 404


def test_exports_are_real_files_with_the_same_numbers(client, auth, db, mini):
    mini(ratios={"MTR-4": 0.7})
    h = auth["discomadmin"]
    api = strict(client.get(B + "/losses/ranking?level=feeder&page_size=50", headers=h))["items"]
    c = client.get(B + "/losses/export?level=feeder&format=csv", headers=h)
    assert c.status_code == 200 and "text/csv" in c.headers["content-type"]
    lines = c.content.decode("utf-8-sig").strip().splitlines()
    assert lines[0].startswith("ID,Name") and len(lines) == 1 + len(api)
    assert lines[1].split(",")[0] == api[0]["id"]
    x = client.get(B + "/losses/export?level=feeder&format=xlsx", headers=h)
    assert x.status_code == 200 and x.content[:2] == b"PK"
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(x.content))
    cells = [[c.value for c in row] for ws in wb.worksheets for row in ws.iter_rows()]       # table sits on its own sheet (first is a contents sheet)
    hdr = next(r for r in cells if "Total loss %" in r)
    row_b = next(r for r in cells if "FDR-B" in r)
    assert row_b[hdr.index("Total loss %")] == pytest.approx(api[0]["cumulative_loss_pct"], rel=1e-9)
    e = client.get(B + "/energy/export?format=csv", headers=h)
    assert e.status_code == 200 and "Grid import" in e.content.decode("utf-8-sig").splitlines()[0]
    from sqlalchemy import text
    assert db.execute(text("SELECT count(*) FROM audit_log WHERE action = 'analytics.export'")).scalar() >= 3          # exports are audited


def test_geo_is_valid_geojson_with_severity_colours(client, auth, db, mini):
    mini(ratios={"MTR-4": 0.7})
    g = strict(client.get(B + "/losses/geo?level=dt", headers=auth["discomadmin"]))
    assert g["type"] == "FeatureCollection" and len(g["features"]) == 3
    f = next(x for x in g["features"] if x["properties"]["asset_id"] == "DT-B1")
    assert f["geometry"]["type"] == "Point" and f["properties"]["severity"] in ("warning", "critical") and f["properties"]["color"].startswith("#")


def test_org_scope_restricts_every_analysis(db, mini):
    from app.core.principal import Principal
    from app.models.assets import Asset, OrgUnit
    from app.modules.analytics.network import clear_cache, load_net
    mini()
    z2 = OrgUnit(unit_id="Z2", name="Zone 2", level="zone")
    db.add(z2); db.flush()
    db.add(Asset(asset_id="SS-U", asset_type="substation", name="SS-U", org_unit_id=z2.id, attrs={"zone": "Z2"}))
    db.commit()
    clear_cache()
    z1 = db.query(OrgUnit).filter_by(unit_id="Z1").one()
    mk = lambda uid: Principal(id=99, username="scoped", full_name=None, email=None, roles=(), permissions=frozenset({"dashboard:read"}), scope_unit_id=uid)
    assert sorted(load_net(db, mk(z1.id), use_cache=False).substations) == ["SS-T"]
    assert sorted(load_net(db, mk(z2.id), use_cache=False).substations) == ["SS-U"]
    assert sorted(load_net(db, None, use_cache=False).substations) == ["SS-T", "SS-U"]


def test_results_are_cached_and_persisted(client, auth, db, world):
    from sqlalchemy import text
    world("DT-F1", "distribution_transformer", seasonal(5 * 24, base=40.0, amp=0.2, weekend=1.0), loading_pct=lambda t, v: v, temp_c=60.0)
    h = auth["discomadmin"]
    a = strict(client.get(B + "/health?kind=distribution", headers=h))
    assert a["cache"]["cached"] is False and a["n_assessed"] == 1 and "details" not in a
    b = strict(client.get(B + "/health?kind=distribution", headers=h))
    assert b["cache"]["cached"] is True
    row = db.execute(text("SELECT kind, status, n_items FROM analytics_results WHERE kind = 'health'")).first()
    assert row and row[1] == "ok"
    d = strict(client.get(B + "/health/DT-F1", headers=h))
    assert d["assessment"]["remaining_life"]["indicative"] is True and d["caveat"]
    assert client.get(B + "/health/NOPE", headers=h).status_code == 404
    st = strict(client.get(B + "/status", headers=h))
    assert st["forecast_mode"].startswith("seasonal-profile projection") and st["forecast_engine_min_days"] == 14


def test_forecast_api_validation_and_labels(client, auth, db, world):
    world("SS-F", "substation", seasonal(5 * 24), p_kw=lambda t, v: v)
    h = auth["discomadmin"]
    r = strict(client.get(B + "/forecast?scope=network&horizon_h=24", headers=h))
    assert r["validated"] is False and r["data_class"] == "forecast" and r["unit"] == "kW" and len(r["points"]) == 24
    assert client.get(B + "/forecast?scope=network&metric=bogus", headers=h).status_code == 422
    assert client.get(B + "/forecast?scope=NOPE", headers=h).status_code == 422
    assert client.get(B + "/forecast?scope=network&horizon_h=500", headers=h).status_code == 422
    o = strict(client.get(B + "/overloads", headers=h))
    assert o["data_class"] == "forecast" and "items" in o and "closest_to_limit" in o


def test_new_settings_exist_with_defaults_and_validation(client, auth):
    keys = {s["key"]: s for s in client.get("/api/v1/settings", headers=auth["sysadmin"]).json()["items"]} if isinstance(client.get("/api/v1/settings", headers=auth["sysadmin"]).json(), dict) \
        else {s["key"]: s for s in client.get("/api/v1/settings", headers=auth["sysadmin"]).json()}
    for k in ("threshold.loss.dt_warn_pct", "threshold.loss.substation_critical_pct", "energy.tariff.grid_rs_per_kwh", "analytics.theft.billing_ratio_min", "analytics.forecast.history_days"):
        assert k in keys, k
    assert "ASSUMPTION" in keys["energy.tariff.grid_rs_per_kwh"]["description"]
    bad = client.put("/api/v1/settings", headers=auth["sysadmin"], json={"values": {"threshold.loss.dt_warn_pct": 20, "threshold.loss.dt_critical_pct": 5}})
    assert bad.status_code in (400, 422)                       # warn must stay below critical (ordering rule)
