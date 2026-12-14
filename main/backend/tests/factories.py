"""TEST-ONLY factory for a small but electrically realistic network. Production data comes from the simulator through the
Integration Hub; this exists so the platform core can be tested in isolation.

                                                  ┌── SW-TIE-001 (normally open) ──┐
 GS-01 ─► BUS-SS01-33 ─► PTR-SS01-1 ─► BUS-SS01-A ─┬─► CB-SS01-01 ─► FDR-SS01-01 ─► DT-0001 ─► MTR-000001
  33 kV        33 kV      33/11 kV      11 kV      │                    └────────► DT-0002 ─► MTR-000002
                                                    └─► CB-SS01-02 ─► FDR-SS01-02 ─► DT-0003 ─► MTR-000003
                                                                                └──► DT-0004 ─► MTR-000004
"""
from __future__ import annotations

from typing import Any

TOP_UNITS = [
    {"unit_id": "DISCOM-01", "name": "Demo DISCOM", "level": "discom", "parent_unit_id": None},
    {"unit_id": "R1", "name": "Region 1", "level": "region", "parent_unit_id": "DISCOM-01"},
    {"unit_id": "Z1", "name": "Zone 1", "level": "zone", "parent_unit_id": "R1"},
    {"unit_id": "Z2", "name": "Zone 2", "level": "zone", "parent_unit_id": "R1"},
    {"unit_id": "Z1-C1", "name": "Circle 1", "level": "circle", "parent_unit_id": "Z1"},
    {"unit_id": "Z1-C1-D1", "name": "Division 1", "level": "division", "parent_unit_id": "Z1-C1"},
    {"unit_id": "Z1-C1-D1-S1", "name": "Subdivision 1", "level": "subdivision", "parent_unit_id": "Z1-C1-D1"},
    {"unit_id": "Z2-C1", "name": "Circle 3", "level": "circle", "parent_unit_id": "Z2"},
    {"unit_id": "Z2-C1-D1", "name": "Division 5", "level": "division", "parent_unit_id": "Z2-C1"},
    {"unit_id": "Z2-C1-D1-S1", "name": "Subdivision 9", "level": "subdivision", "parent_unit_id": "Z2-C1-D1"},
]


def _a(asset_id, asset_type, name, **kw) -> dict[str, Any]:
    return {"asset_id": asset_id, "asset_type": asset_type, "name": name, **kw}


def sample_network(org: str = "Z1-C1-D1-S1") -> dict[str, Any]:
    base = {"org_unit": org, "substation_id": "SS01", "source_system": "test"}
    ll = lambda i: (23.02 + i * 0.004, 72.57 + i * 0.004)  # noqa: E731
    assets = [
        _a("SS01", "substation", "Substation 01", org_unit=org, voltage_kv=33, lat=23.02, lon=72.57, rated_kva=20000, source_system="test"),
        _a("GS-01", "grid_source", "33 kV Grid Source", voltage_kv=33, lat=23.021, lon=72.571, **base),
        _a("BUS-SS01-33", "busbar", "33 kV Bus", voltage_kv=33, **base),
        _a("PTR-SS01-1", "power_transformer", "PTR 1", voltage_kv=33, rated_kva=10000, attrs={"hv_kv": 33, "lv_kv": 11}, lat=23.0205, lon=72.5705, **base),
        _a("BUS-SS01-A", "busbar", "11 kV Bus A", voltage_kv=11, **base),
        _a("CB-SS01-01", "circuit_breaker", "CB Feeder 1", voltage_kv=11, switch_state="closed", **base),
        _a("CB-SS01-02", "circuit_breaker", "CB Feeder 2", voltage_kv=11, switch_state="closed", **base),
        _a("FDR-SS01-01", "feeder", "Feeder 01", voltage_kv=11, rated_a=300, feeder_id="FDR-SS01-01",
           geojson={"type": "LineString", "coordinates": [[72.57, 23.02], [72.58, 23.03], [72.59, 23.035]]},
           lat=23.02, lon=72.57, **{k: v for k, v in base.items()}),
        _a("FDR-SS01-02", "feeder", "Feeder 02", voltage_kv=11, rated_a=300, feeder_id="FDR-SS01-02",
           geojson={"type": "LineString", "coordinates": [[72.57, 23.02], [72.56, 23.01], [72.55, 23.005]]},
           lat=23.02, lon=72.57, **base),
        _a("SW-TIE-001", "switch", "Tie Switch 1", voltage_kv=11, switch_state="open", attrs={"normally_open": True}, lat=23.034, lon=72.59, **base),
    ]
    dts = [("DT-0001", "FDR-SS01-01", 1), ("DT-0002", "FDR-SS01-01", 2), ("DT-0003", "FDR-SS01-02", 3), ("DT-0004", "FDR-SS01-02", 4)]
    for dt, fdr, i in dts:
        lat, lon = ll(i)
        assets.append(_a(dt, "distribution_transformer", f"DT {i}", voltage_kv=11, rated_kva=500, phases=3, attrs={"hv_kv": 11, "lv_kv": 0.433},
                         lat=lat, lon=lon, **{**base, "feeder_id": fdr, "parent_asset_id": fdr}))
        assets.append(_a(f"MTR-{i:06d}", "smart_meter", f"Meter {i}", voltage_kv=0.433, phases=3, lat=lat, lon=lon,
                         **{**base, "feeder_id": fdr, "parent_asset_id": dt}))
    # fix feeders' own containers: feeder.feeder_id intentionally set above
    conns = [
        {"from_asset_id": "GS-01", "to_asset_id": "BUS-SS01-33", "connection_type": "feeds"},
        {"from_asset_id": "BUS-SS01-33", "to_asset_id": "PTR-SS01-1", "connection_type": "feeds"},
        {"from_asset_id": "PTR-SS01-1", "to_asset_id": "BUS-SS01-A", "connection_type": "feeds"},
        {"from_asset_id": "BUS-SS01-A", "to_asset_id": "CB-SS01-01", "connection_type": "busbar"},
        {"from_asset_id": "BUS-SS01-A", "to_asset_id": "CB-SS01-02", "connection_type": "busbar"},
        {"from_asset_id": "CB-SS01-01", "to_asset_id": "FDR-SS01-01", "connection_type": "switch"},
        {"from_asset_id": "CB-SS01-02", "to_asset_id": "FDR-SS01-02", "connection_type": "switch"},
        {"from_asset_id": "FDR-SS01-01", "to_asset_id": "DT-0001", "connection_type": "feeds", "length_km": 0.8, "conductor_type": "ACSR Dog", "r_ohm_per_km": 0.27, "x_ohm_per_km": 0.38},
        {"from_asset_id": "FDR-SS01-01", "to_asset_id": "DT-0002", "connection_type": "feeds", "length_km": 1.2},
        {"from_asset_id": "FDR-SS01-02", "to_asset_id": "DT-0003", "connection_type": "feeds", "length_km": 0.6},
        {"from_asset_id": "FDR-SS01-02", "to_asset_id": "DT-0004", "connection_type": "feeds", "length_km": 0.9},
        {"from_asset_id": "FDR-SS01-01", "to_asset_id": "SW-TIE-001", "connection_type": "tie", "normally_open": True},
        {"from_asset_id": "SW-TIE-001", "to_asset_id": "FDR-SS01-02", "connection_type": "tie", "normally_open": True},
    ]
    for dt, _, i in dts:
        conns.append({"from_asset_id": dt, "to_asset_id": f"MTR-{i:06d}", "connection_type": "lt"})
    consumers = [{"consumer_id": f"CON-{i:06d}", "name": f"Consumer {i}", "category": ["residential", "commercial", "industrial", "agricultural"][i % 4],
                  "connected_load_kw": 25.0 * i, "dt_id": dt, "feeder_id": fdr, "substation_id": "SS01", "meter_id": f"MTR-{i:06d}", "lat": ll(i)[0], "lon": ll(i)[1]}
                 for dt, fdr, i in dts]
    return {"source_system": "test", "org_units": TOP_UNITS, "assets": assets, "connections": conns, "consumers": consumers}


def load_sample_network(client, headers: dict, org: str = "Z1-C1-D1-S1") -> dict:
    """POST the sample network through the public bulk-upsert API."""
    r = client.post("/api/v1/assets/bulk-upsert", json=sample_network(org), headers=headers)
    assert r.status_code == 200, r.text
    return r.json()
