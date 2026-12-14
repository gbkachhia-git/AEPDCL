"""Dashboard KPI tests — every figure is recomputed INDEPENDENTLY from the fixture's numpy/pandas arrays and compared to the API."""
from __future__ import annotations

import math
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text

from dash_oracle import KPI, TH, live_df, reg_at, vee_energy, window  # noqa: E402


# ------------------------------------------------------------------------------------------------ infrastructure
def test_infrastructure_counts_come_from_the_registry(net, api):
    d = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
    types = pd.Series([t for a, t, *_ in net.adef])
    assert KPI(d, "substations")["value"] == int((types == "substation").sum()) == 2
    assert KPI(d, "feeders")["value"] == 3
    assert KPI(d, "distribution_transformers")["value"] == 6
    assert KPI(d, "smart_meters")["value"] == 12
    assert KPI(d, "consumers")["value"] == 12  # the inactive consumer is not "connected"
    der = KPI(d, "der_installations")
    assert der["value"] == 3 and der["detail"]["breakdown"] == {"solar_pv": 2, "bess": 1}
    assert der["detail"]["installed_mw"] == pytest.approx((1000 + 600 + 500) / 1000)  # BESS uses attrs.rated_kw (500), solar rated_kva
    assert KPI(d, "network_capacity_mva")["value"] == pytest.approx((10000 + 5000 + 8000) / 1000)
    assert KPI(d, "distribution_transformers")["detail"]["capacity_mva"] == pytest.approx((500 + 200 + 315 + 100 + 630 + 400) / 1000, abs=0.05)
    assert d["assets_by_type"]["smart_meter"] == 12


# ------------------------------------------------------------------------------------------------ live electrical
def test_live_electrical_statistics(net, api):
    d = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
    L = live_df(net)
    sub = L[L.asset_type == "substation"]
    P, Q = sub.p_kw.sum(), sub.q_kvar.sum()
    assert KPI(d, "active_power_mw")["value"] == pytest.approx(P / 1000, abs=0.006)
    assert KPI(d, "reactive_power_mvar")["value"] == pytest.approx(Q / 1000, abs=0.006)
    assert KPI(d, "avg_voltage_pu")["value"] == pytest.approx(sub.v_pu.mean(), abs=6e-5)
    assert KPI(d, "avg_frequency_hz")["value"] == pytest.approx(sub.freq_hz.mean(), abs=6e-4)
    assert KPI(d, "avg_power_factor")["value"] == pytest.approx(abs(P) / math.hypot(P, Q), abs=6e-4)
    gen = L[L.asset_id.isin(["SOL-01", "SOL-02"])].p_kw.sum() + max(float(L[L.asset_id == "BESS-01"].p_kw.iloc[0]), 0.0)
    assert KPI(d, "generation_mw")["value"] == pytest.approx(gen / 1000, abs=0.006)
    ptr = L[L.asset_type == "power_transformer"]
    head = (ptr.rated - ptr.s_kva).clip(lower=0).sum()
    cap = KPI(d, "available_capacity_mva")
    assert cap["value"] == pytest.approx(head / 1000, abs=0.06)
    assert cap["detail"]["rated_mva"] == pytest.approx(23.0, abs=0.05)
    assert d["stale"] is False
    assert all(k["data_class"] in ("measured", "calculated") for k in d["kpis"].values())
    assert KPI(d, "network_losses_pct")["data_class"] == "calculated"


# ------------------------------------------------------------------------------------------------ range figures
def test_energy_peak_and_losses_over_an_aligned_range(net, api):
    f, t, ft, tt = window(net)
    d = api(f"/api/v1/dashboard/summary?range=custom&from={f}&to={t}", net.headers["viewer"])
    e = KPI(d, "energy_mwh")["detail"]
    S = net.S
    imp = sum(reg_at(S[s], tt) - reg_at(S[s], ft) for s in ("SS01", "SS02"))
    sol = sum(reg_at(S[s], tt) - reg_at(S[s], ft) for s in ("SOL-01", "SOL-02"))
    bdis = reg_at(S["BESS-01"], tt) - reg_at(S["BESS-01"], ft)
    bchg = reg_at(S["BESS-01"], tt, "creg") - reg_at(S["BESS-01"], ft, "creg")
    assert e["grid_import_mwh"] == pytest.approx(imp / 1000, abs=0.006)
    assert e["solar_mwh"] == pytest.approx(sol / 1000, abs=0.006)
    assert e["bess_discharged_mwh"] == pytest.approx(bdis / 1000, abs=0.006)
    assert e["bess_charged_mwh"] == pytest.approx(bchg / 1000, abs=0.006)
    assert KPI(d, "energy_mwh")["value"] == pytest.approx((imp + sol + bdis - bchg) / 1000, abs=0.06)
    # ---- peak / average demand = Σ over substations per bucket
    both = pd.DataFrame({"ts": S["SS01"].ts, "p": S["SS01"].p + S["SS02"].p})
    both = both[(both.ts >= ft.to_pydatetime()) & (both.ts <= tt.to_pydatetime())]
    pk = KPI(d, "peak_demand_mw")
    assert pk["value"] == pytest.approx(both.p.max() / 1000, abs=0.006)
    assert pd.Timestamp(pk["as_of"]) == pd.Timestamp(both.loc[both.p.idxmax(), "ts"])
    assert pk["detail"]["avg_mw"] == pytest.approx(both.p.mean() / 1000, abs=0.006)
    assert pk["detail"]["load_factor"] == pytest.approx(both.p.mean() / both.p.max(), abs=0.0006)
    # ---- losses: (import + DER + BESS discharge) − (meters + BESS charge), meters validated interval by interval (VEE)
    m_tot, m_n, m_est = 0.0, 0, 0
    for mid, df in net.M.items():
        x, n, est = vee_energy(df, ft, tt, 1.0)
        m_tot, m_n, m_est = m_tot + x, m_n + n, m_est + est
    inp = imp + sol + bdis
    loss_pct = 100 * (inp - (m_tot + bchg)) / inp
    ls = KPI(d, "network_losses_pct")
    assert ls["value"] == pytest.approx(loss_pct, abs=0.02)
    assert ls["detail"]["loss_mwh"] == pytest.approx((inp - m_tot - bchg) / 1000, abs=0.006)
    assert ls["detail"]["reason"] is None
    # the injected register jump must be REJECTED: the naive register delta would be 5 000 kWh too high for that meter
    naive_jump = reg_at(net.M[net.jump_meter].rename(columns={"reg": "reg"}), tt) - reg_at(net.M[net.jump_meter], ft)
    clean, _, est = vee_energy(net.M[net.jump_meter], ft, tt, 1.0)
    assert est == 1 and naive_jump - clean == pytest.approx(net.jump_kwh, abs=1.0)
    assert ls["detail"]["meters_estimated_pct"] == pytest.approx(100 * m_est / m_n, abs=0.1) and m_est >= 1
    assert 0 < ls["value"] < 15  # plausible technical-loss magnitude, not the 100 %+ a raw-register balance would give


def test_loss_balance_uses_a_common_window_when_meters_lag_the_range_end(net, api):
    """Meters report hourly; the range ends 45 min after their last reading ⇒ input and output are both truncated at that reading."""
    f, _, ft, _ = window(net)
    end_iso = net.END.isoformat().replace("+00:00", "Z")
    d = api(f"/api/v1/dashboard/summary?range=custom&from={f}&to={end_iso}", net.headers["viewer"])
    t_last = pd.Timestamp(net.hours[-1])
    S = net.S
    imp = sum(reg_at(S[s], t_last) - reg_at(S[s], ft) for s in ("SS01", "SS02"))
    sol = sum(reg_at(S[s], t_last) - reg_at(S[s], ft) for s in ("SOL-01", "SOL-02"))
    bdis, bchg = (reg_at(S["BESS-01"], t_last) - reg_at(S["BESS-01"], ft)), (reg_at(S["BESS-01"], t_last, "creg") - reg_at(S["BESS-01"], ft, "creg"))
    m_tot = sum(vee_energy(df, ft, t_last, 1.0)[0] for df in net.M.values())
    inp = imp + sol + bdis
    ls = KPI(d, "network_losses_pct")
    assert ls["value"] == pytest.approx(100 * (inp - m_tot - bchg) / inp, abs=0.02)
    # while the ENERGY KPI covers the full range up to the newest sample
    imp_full = sum(reg_at(S[s], pd.Timestamp(net.END)) - reg_at(S[s], ft) for s in ("SS01", "SS02"))
    assert KPI(d, "energy_mwh")["detail"]["grid_import_mwh"] == pytest.approx(imp_full / 1000, abs=0.006)


def test_partial_range_is_disclosed_on_every_range_figure(net, api):
    """A 30-day range over ~1.4 days of data: figures are shown for the available data, with the coverage stated (never silently extrapolated)."""
    d = api("/api/v1/dashboard/summary?range=30d", net.headers["viewer"])
    assert d["coverage"]["partial"] is True and d["coverage"]["covered_pct"] < 10
    for kid in ("energy_mwh", "peak_demand_mw", "network_losses_pct"):
        assert KPI(d, kid)["detail"]["coverage_pct"] == d["coverage"]["covered_pct"]
    e = KPI(d, "energy_mwh")["detail"]["grid_import_mwh"]
    full = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
    assert e > KPI(full, "energy_mwh")["detail"]["grid_import_mwh"]  # more data in the wider range, but still only what exists


def test_losses_are_withheld_when_meters_cover_less_time_than_the_substations(net, api, db):
    """Input and output must span the same period: with meter history truncated to the last 3 h (substations still 30 h) no loss % is reported."""
    db.execute(text("DELETE FROM telemetry WHERE asset_type = 'smart_meter' AND ts < :t"), {"t": net.END - timedelta(hours=3)})
    db.commit()
    d = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
    ls = KPI(d, "network_losses_pct")
    assert ls["value"] is None and "span only" in (ls["detail"]["reason"] or "")
    assert KPI(d, "energy_mwh")["value"] is not None  # the energy KPI itself does not depend on meters


# ------------------------------------------------------------------------------------------------ operational status
def test_operational_counts_and_lists(net, api):
    d = api("/api/v1/dashboard/summary?range=24h", net.headers["operator"])
    L = live_df(net)
    fresh = L[~L.stale]
    dead = fresh[(fresh.supply_ok == False) | (fresh.v_pu < 0.2)]  # noqa: E712
    live = fresh[~fresh.asset_id.isin(dead.asset_id)]
    xf = live[live.asset_type.isin(["power_transformer", "distribution_transformer"])]
    over = xf[xf.loading_pct > TH["l_high"]].sort_values("loading_pct", ascending=False)
    high = xf[(xf.loading_pct > TH["l_warn"]) & (xf.loading_pct <= TH["l_high"])]
    assert KPI(d, "overloaded_transformers")["value"] == len(over) == 2
    assert [r["asset_id"] for r in d["lists"]["overloaded_transformers"]] == list(over.asset_id)  # sorted worst first
    assert KPI(d, "high_loaded_transformers")["value"] == len(over) + len(high)
    assert KPI(d, "high_loaded_transformers")["detail"]["high"] == len(high) == 1
    vloc = live[live.asset_type.isin(["substation", "feeder", "distribution_transformer", "smart_meter"]) & live.v_pu.notna()]
    low = vloc[vloc.v_pu < TH["v_nl"]]
    hi = vloc[vloc.v_pu > TH["v_nh"]]
    lv = KPI(d, "low_voltage_locations")
    assert lv["value"] == len(low) == 3
    assert lv["detail"]["critical"] == int((low.v_pu < TH["v_wl"]).sum()) == 1 and lv["detail"]["warning"] == 2
    assert [r["asset_id"] for r in d["lists"]["low_voltage"]] == list(low.sort_values("v_pu").asset_id)
    hv = KPI(d, "high_voltage_locations")
    assert hv["value"] == len(hi) == 1 and hv["detail"]["warning"] == 1
    # communication: stale (MTR-005) + comm_ok=false (MTR-006); MTR-012 never reported
    cf = KPI(d, "communication_failures")
    assert cf["value"] == 2 and cf["detail"]["never_reported"] == 1
    assert {r["asset_id"] for r in d["lists"]["comm_failures"]} == {"MTR-005", "MTR-006"}
    # derived outage: FDR-SS02-01 de-energised; its DTs are covered by the feeder; consumers on that feeder = 4 (MTR-009..012)
    assert KPI(d, "faulty_feeders")["value"] == 1 and d["lists"]["faulty_feeders"][0]["asset_id"] == "FDR-SS02-01"
    out = KPI(d, "active_outages")
    assert out["value"] == 1 and out["detail"]["affected_consumers"] == 4 and out["detail"]["isolated_dts"] == 0
    # stale values must not leak into loading/voltage statistics
    assert "MTR-005" not in {r["asset_id"] for r in d["lists"]["low_voltage"] + d["lists"]["high_voltage"]}
    # maintenance
    mt = KPI(d, "pending_maintenance")
    assert mt["value"] == 3 and mt["detail"]["overdue"] == 1 and mt["detail"]["due_7d"] == 1  # completed record excluded


def test_thresholds_are_configurable_not_hard_coded(net, api, client):
    """Changing threshold.loading.high_max in /settings changes the overloaded count (rule: all thresholds configurable)."""
    d0 = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
    assert KPI(d0, "overloaded_transformers")["value"] == 2
    r = client.put("/api/v1/settings", json={"values": {"threshold.loading.high_max": 110.0}}, headers=net.headers["sysadmin"])
    assert r.status_code == 200, r.text
    try:
        d1 = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
        assert KPI(d1, "overloaded_transformers")["value"] == 1  # only DT-0001 (112 %) now exceeds 110 %
        assert KPI(d1, "overloaded_transformers")["detail"]["limit_pct"] == 110.0
    finally:
        client.put("/api/v1/settings", json={"values": {"threshold.loading.high_max": 100.0}}, headers=net.headers["sysadmin"])


def test_stale_telemetry_falls_back_to_last_known_and_is_flagged(net, api, db):
    db.execute(text("UPDATE telemetry_latest SET last_seen_at = now() - interval '2 hours'"))
    db.commit()
    d = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
    assert d["stale"] is True
    assert KPI(d, "active_power_mw")["stale"] is True and KPI(d, "active_power_mw")["value"] is not None
    assert KPI(d, "communication_failures")["value"] >= 20  # everything is silent


# ------------------------------------------------------------------------------------------------ guarded optional modules
def test_alarm_and_outage_modules_are_reflected_and_scope_filtered(net, api, db):
    from app.modules.alerts.models import Alert
    from app.modules.outages.models import Outage

    z1, z2 = net.units["Z1S"].id, net.units["Z2S"].id
    rows = [("critical", "open", True, z1), ("high", "acknowledged", True, z1), ("medium", "open", True, z2), ("low", "resolved", False, z1), ("critical", "open", False, z1)]
    for i, (sev, st, act, org) in enumerate(rows):
        db.add(Alert(dedupe_key=f"A{i}|overloading", category="overloading", severity=sev, title=f"alert {i}", asset_id="DT-0001", state=st, condition_active=act, org_unit_id=org))
    db.add(Outage(root_asset_id="FDR-SS01-02", root_asset_type="feeder", state="active", customers_affected=7, org_unit_id=z1))
    db.add(Outage(root_asset_id="DT-0005", root_asset_type="distribution_transformer", state="partially_restored", customers_affected=2, org_unit_id=z2))
    db.add(Outage(root_asset_id="DT-0001", root_asset_type="distribution_transformer", state="restored", customers_affected=9, org_unit_id=z1))
    db.commit()
    d = api("/api/v1/dashboard/summary?range=24h", net.headers["operator"])
    al = KPI(d, "active_alarms")
    assert al["value"] == 3 and al["detail"]["by_severity"] == {"critical": 1, "high": 1, "medium": 1}  # resolved + cleared excluded
    out = KPI(d, "active_outages")
    assert out["value"] == 2 and out["detail"]["affected_consumers"] == 9  # records (2 active) beat the telemetry view (1); Σ customers 7+2
    # org scope: a user limited to Zone 1 sees only Zone-1 alerts / outages
    db.execute(text("UPDATE users SET scope_org_unit_id = :z WHERE username = 'viewer'"), {"z": net.units["Z1"].id})
    db.commit()
    from app.core.deps import clear_principal_cache, clear_scope_cache

    clear_principal_cache()
    clear_scope_cache()
    d2 = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
    assert KPI(d2, "active_alarms")["value"] == 2 and KPI(d2, "active_alarms")["detail"]["by_severity"] == {"critical": 1, "high": 1}
    assert KPI(d2, "active_outages")["value"] == 1


# ------------------------------------------------------------------------------------------------ roles, scope, security
@pytest.mark.parametrize("user,view", [("operator", "operational"), ("viewer", "executive"), ("discomadmin", "executive"), ("engineer", "engineering"),
                                       ("assetmgr", "engineering"), ("analyst", "engineering"), ("gisengineer", "engineering"), ("sysadmin", "executive")])
def test_default_view_follows_the_role(net, api, user, view):
    assert api("/api/v1/dashboard/summary?range=1h", net.headers[user])["default_view"] == view


def test_region_scope_covers_both_zones_zone_scope_only_one(net, api, db):
    """DISCOM > Region R1 > Zone Z1 / Z2: a user scoped to the region sees the whole fixture network, a zone user only their part."""
    from app.core.deps import clear_principal_cache, clear_scope_cache

    def kpis_for(unit: str) -> dict:
        db.execute(text("UPDATE users SET scope_org_unit_id = :z WHERE username = 'viewer'"), {"z": net.units[unit].id})
        db.commit()
        clear_principal_cache()
        clear_scope_cache()
        d = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
        return {k: KPI(d, k)["value"] for k in ("substations", "feeders", "distribution_transformers")}

    whole = kpis_for("R1")
    assert whole["substations"] == 2 and whole["feeders"] == 3 and whole["distribution_transformers"] == 6   # SS01 (2 feeders, 4 DTs) + SS02 (1, 2)
    z1 = kpis_for("Z1")
    assert z1 == {"substations": 1, "feeders": 2, "distribution_transformers": 4}


def test_org_scope_restricts_every_figure(net, api, db):
    db.execute(text("UPDATE users SET scope_org_unit_id = :z WHERE username = 'viewer'"), {"z": net.units["Z1"].id})
    db.commit()
    from app.core.deps import clear_principal_cache, clear_scope_cache

    clear_principal_cache()
    clear_scope_cache()
    d = api("/api/v1/dashboard/summary?range=24h", net.headers["viewer"])
    L = live_df(net)
    z1 = L[L.org == "Z1S"]
    assert KPI(d, "substations")["value"] == 1 and KPI(d, "feeders")["value"] == 2 and KPI(d, "distribution_transformers")["value"] == 4
    assert KPI(d, "consumers")["value"] == 8  # SS01 consumers (MTR-001..008)
    assert KPI(d, "active_power_mw")["value"] == pytest.approx(z1[z1.asset_type == "substation"].p_kw.sum() / 1000, abs=0.006)
    assert KPI(d, "network_capacity_mva")["value"] == pytest.approx(15.0)
    assert KPI(d, "faulty_feeders")["value"] == 0  # the dead feeder is in Zone 2
    assert KPI(d, "overloaded_transformers")["value"] == 2  # DT-0001 and PTR-SS01-1 are both Zone 1


def test_security(net, client, api):
    assert client.get("/api/v1/dashboard/summary").status_code == 401
    assert client.get("/api/v1/dashboard/assets").status_code == 401
    r = client.get("/api/v1/dashboard/summary?range=nope", headers=net.headers["viewer"])
    assert r.status_code == 422
    assert client.get("/api/v1/dashboard/summary?range=custom", headers=net.headers["viewer"]).status_code == 422
    assert client.get("/api/v1/dashboard/export?format=exe", headers=net.headers["viewer"]).status_code == 422


# ------------------------------------------------------------------------------------------------ drill-down consistency
def test_every_drilldown_returns_the_same_count_as_its_card(net, api):
    """Clicking a card must show exactly the assets counted on it."""
    d = api("/api/v1/dashboard/summary?range=24h", net.headers["operator"])
    checked = 0
    for kid, k in d["kpis"].items():
        dd = k["drilldown"]
        if not dd or dd["route"] != "/assets" or "tab" in dd["query"]:
            continue
        q = dict(dd["query"])
        res = api("/api/v1/dashboard/assets?page_size=1&" + "&".join(f"{a}={b}" for a, b in q.items()), net.headers["operator"])
        if kid in ("substations", "feeders", "distribution_transformers", "smart_meters", "network_capacity_mva", "available_capacity_mva"):
            expect = {"substations": 2, "feeders": 3, "distribution_transformers": 6, "smart_meters": 12, "network_capacity_mva": 3, "available_capacity_mva": 3}[kid]
        elif kid == "der_installations":
            expect = k["value"]
        elif kid == "generation_mw":
            expect = 3
        elif kid in ("overloaded_transformers", "faulty_feeders", "low_voltage_locations", "high_voltage_locations"):
            expect = k["value"]
        elif kid == "high_loaded_transformers":
            expect = k["value"]
        elif kid == "communication_failures":
            expect = k["value"]
        else:
            continue
        assert res["total"] == expect, f"{kid}: card says {expect}, drill-down {q} lists {res['total']}"
        checked += 1
    assert checked >= 10
