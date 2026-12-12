"""Short-circuit (IEC 60909), open-phase detection and fault-location validation."""
import math
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import pytest  # noqa: E402

from app.engines.faults import (  # noqa: E402
    estimate_fault_location, fault_duty_violations, open_phase_indicator, short_circuit, source_impedance,
)
from app.engines.network_model import from_feeder_chain  # noqa: E402


def _row(res, bus):
    return next(b for b in res["buses"] if b["bus"] == bus)


def test_ext_grid_bus_fault_equals_short_circuit_power_over_sqrt3_un():
    m = from_feeder_chain(n_dt=3)
    res = short_circuit(m, ("3ph",))
    ik = _row(res, "B33")["ikss_ka"]["3ph"]
    assert ik == pytest.approx(600.0 / (math.sqrt(3) * 33.0), rel=1e-4)  # 10.497 kA
    assert _row(res, "B33")["skss_mva"]["3ph"] == pytest.approx(600.0, rel=1e-4)


def test_11kv_bus_fault_matches_hand_calculation_iec60909():
    """I''k = c Un / (sqrt3 |Z_grid + K_T Z_T|)  referred to 11 kV (c=1.1 for MV)."""
    m = from_feeder_chain(n_dt=3)
    c, un_hv, un_lv = 1.1, 33.0, 11.0
    sk, rx = 600.0, 0.1
    z_g_abs = c * un_hv ** 2 / sk * (un_lv / un_hv) ** 2  # grid impedance referred to 11 kV
    x_g = z_g_abs / math.sqrt(1 + rx ** 2)
    zg = complex(rx * x_g, x_g)
    vk, vkr, sn = 8.0 / 100, 0.7 / 100, 10.0
    x_t_rel = math.sqrt(vk ** 2 - vkr ** 2)
    kt = 0.95 * c / (1 + 0.6 * x_t_rel)  # IEC 60909 impedance correction factor for network transformers
    zt = complex(vkr, x_t_rel) * un_lv ** 2 / sn * kt
    expected_ka = c * un_lv / (math.sqrt(3) * abs(zg + zt))
    got = _row(short_circuit(m, ("3ph",)), "B11")["ikss_ka"]["3ph"]
    assert got == pytest.approx(expected_ka, rel=0.01)


def test_fault_current_falls_along_feeder_and_unsymmetrical_relations():
    m = from_feeder_chain(n_dt=4)
    res = short_circuit(m, ("3ph", "2ph", "1ph"))
    taps = [_row(res, f"T{k}")["ikss_ka"]["3ph"] for k in range(1, 5)]
    assert taps == sorted(taps, reverse=True)
    b11 = _row(res, "B11")["ikss_ka"]
    assert b11["2ph"] / b11["3ph"] == pytest.approx(math.sqrt(3) / 2, rel=0.01)  # I2 = (sqrt3/2) I3 far from generators
    assert all(_row(res, f"T{k}")["ikss_ka"]["1ph"] is not None for k in range(1, 5))
    assert res["data_class"] == "calculated" and res["standard"].startswith("IEC 60909")
    # min case is below max case
    mn = short_circuit(m, ("3ph",), case="min")
    assert _row(mn, "B11")["ikss_ka"]["3ph"] < _row(res, "B11")["ikss_ka"]["3ph"]


def test_fault_duty_check_flags_buses_over_breaker_rating():
    m = from_feeder_chain(n_dt=2)
    res = short_circuit(m, ("3ph",))
    assert fault_duty_violations(res) == []  # 33 kV: 10.5 kA < 25 kA
    v = fault_duty_violations(res, {33.0: 8.0})
    assert [x["bus"] for x in v] == ["B33"] and v[0]["utilisation_pct"] > 100


def test_missing_short_circuit_level_is_defaulted_with_warning():
    m = from_feeder_chain(n_dt=1)
    m.ext_grids[0].s_sc_max_mva = None
    res = short_circuit(m, ("3ph",))
    assert any("assumed 1000 MVA" in w for w in res["warnings"])
    assert _row(res, "B33")["ikss_ka"]["3ph"] == pytest.approx(1000 / (math.sqrt(3) * 33), rel=1e-3)
    with pytest.raises(ValueError):
        m.ext_grids[0].s_sc_min_mva = None
        short_circuit(m, ("3ph",), case="min")


@pytest.mark.parametrize("fault_bus,k", [("T1", 1), ("T3", 3), ("T4", 4)])
def test_fault_location_recovers_the_faulted_bus(fault_bus, k):
    """Round trip: pandapower IEC fault current at bus Tk -> impedance method -> distance ~ true distance."""
    m = from_feeder_chain(n_dt=4, segment_km=1.5)
    res = short_circuit(m, ("3ph", "2ph", "1ph"))
    true_km = 1.5 * k
    for ft, kw in (("3ph", {}), ("2ph", {}),):
        ik = _row(res, fault_bus)["ikss_ka"][ft]
        # head current for a fault at Tk equals I''k at Tk (same loop); c=1.1 used by the calculation
        est = estimate_fault_location(m, "B11", ik, ft, voltage_factor=1.1)
        assert est["status"] == "ok"
        c0 = est["candidates"][0]
        assert c0["distance_from_head_km"] == pytest.approx(true_km, rel=0.03, abs=0.05)
        assert c0["nearest_bus"] == fault_bus


def test_fault_location_mid_section_and_edge_cases():
    m = from_feeder_chain(n_dt=3, segment_km=2.0)
    zs = source_impedance(m, "B11")
    ln = m.lines[1]  # L2: between T1 and T2
    z1 = complex(m.lines[0].r_ohm_per_km, m.lines[0].x_ohm_per_km) * m.lines[0].length_km
    z_half = complex(ln.r_ohm_per_km, ln.x_ohm_per_km) * ln.length_km * 0.5
    i_ka = 1.1 * 11.0 / (math.sqrt(3) * abs(zs + z1 + z_half))
    est = estimate_fault_location(m, "B11", i_ka, "3ph", voltage_factor=1.1)
    c = est["candidates"][0]
    assert c["line"] == "L2" and c["fraction_in_section"] == pytest.approx(0.5, abs=0.01)
    assert c["distance_from_head_km"] == pytest.approx(2.0 + 1.0, abs=0.05)
    # absurdly small current -> beyond the end of the feeder; absurdly large -> at source
    assert estimate_fault_location(m, "B11", 0.001, "3ph")["status"] == "beyond_feeder_end"
    assert estimate_fault_location(m, "B11", 500.0, "3ph")["status"] == "at_or_behind_source"
    with pytest.raises(ValueError):
        estimate_fault_location(m, "B11", -1.0)


def test_open_phase_indicator():
    r = open_phase_indicator(100, 0.5, 98, 6350, 6700, 6340)
    assert r["detected"] and r["phase"] == "Y" and r["confidence"] > 0.6 and r["reasons"]
    assert not open_phase_indicator(100, 98, 102)["detected"]
    assert not open_phase_indicator(2, 0, 2)["detected"]  # below load threshold: de-energised/idle, not an open phase
    assert open_phase_indicator(0, 120, 118)["phase"] == "R"
