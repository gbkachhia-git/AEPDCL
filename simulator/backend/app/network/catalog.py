"""Equipment catalogue, default network configuration and helper constants."""
from __future__ import annotations

import copy

DT_SIZES_KVA = [100, 160, 200, 315, 400, 500, 630, 1000]
PTR_SIZES_KVA = [5000, 8000, 10000, 12500, 16000, 20000]

# name, R ohm/km, X ohm/km, ampacity A  (11 kV overhead ACSR / UG XLPE; representative values)
CONDUCTORS = [
    ("ACSR Rabbit 50mm2", 0.5426, 0.390, 210.0),
    ("ACSR Dog 100mm2", 0.2733, 0.365, 300.0),
    ("ACSR Wolf 150mm2", 0.1828, 0.345, 390.0),
    ("ACSR Panther 200mm2", 0.1389, 0.335, 470.0),
    ("XLPE Al 3x300mm2 UG", 0.1000, 0.095, 520.0),
]

DT_V_PRIMARY_KV = 11.0
DT_V_NOLOAD_SEC_KV = 0.420  # no-load LV; nominal (pu base) is 0.415 kV
DT_V_NOMINAL_LV_KV = 0.415
GRID_KV = 33.0
BUS_KV = 11.0

CATEGORY_LOAD_KW = {  # bulk service-connection clusters (docs/04 §8)
    "residential": (20.0, 80.0),
    "commercial": (25.0, 120.0),
    "industrial": (80.0, 400.0),
    "agricultural": (15.0, 60.0),
}
TARIFFS = {
    "residential": "LT-I Domestic",
    "commercial": "LT-II Commercial",
    "industrial": "LT-III Industrial",
    "agricultural": "LT-IV Agricultural",
}
CATEGORY_NAME = {
    "residential": "Residential Society",
    "commercial": "Shop Block",
    "industrial": "Industrial Unit",
    "agricultural": "Pump Cluster",
}

LOCALITY_NAMES = [
    "Navrangpura", "Satellite", "Maninagar", "Naroda", "Bopal", "Chandkheda", "Vastral", "Gota", "Sanand", "Narol",
    "Thaltej", "Ghatlodia", "Odhav", "Vatva", "Sarkhej", "Ranip", "Bapunagar", "Shilaj", "Kalol", "Dholka",
]

DEFAULT_NETWORK_CONFIG: dict = {
    "zones": 2,
    "circles": 4,
    "divisions": 8,
    "subdivisions_per_division": 2,
    "substations": 10,
    "power_transformers_per_substation": 3,
    "feeders": 50,
    "distribution_transformers": 200,
    "meters": 2000,
    "consumers": 2000,
    "solar": 10,
    "bess": 2,
    "category_mix": {"residential": 0.55, "commercial": 0.20, "industrial": 0.15, "agricultural": 0.10},
    "capacitor_bank_substation_fraction": 0.5,
    "tie_fraction": 0.5,
    "tie_max_km": 5.0,
    "centre_lat": 23.0225,
    "centre_lon": 72.5714,
    "radius_km": 25.0,
    "seed": 20261111,
}

DEFAULT_SIM_CONFIG: dict = {
    "tick_s": 5.0,
    "meter_interval_s": 60.0,
    "speed": 1.0,
    "timezone": "Asia/Kolkata",
    "noise_level": 1.0,
    "start_time": None,
    # SCADA-style alarm thresholds (simulator side)
    "alarm_loading_warn_pct": 90.0,
    "alarm_loading_major_pct": 100.0,
    "alarm_loading_critical_pct": 120.0,
    "alarm_v_low_pu": 0.94,
    "alarm_v_low_critical_pu": 0.90,
    "alarm_v_high_pu": 1.06,
    "alarm_v_high_critical_pu": 1.10,
    "alarm_dt_v_low_pu": 0.90,
    "alarm_dt_v_high_pu": 1.10,
    "alarm_freq_low_hz": 49.5,
    "alarm_freq_high_hz": 50.5,
    "alarm_freq_critical_low_hz": 49.0,
    "alarm_freq_critical_high_hz": 51.0,
    "alarm_pf_min": 0.85,
    "alarm_dt_temp_warn_c": 85.0,
    "alarm_dt_temp_major_c": 95.0,
    "alarm_ptr_temp_warn_c": 90.0,
    "alarm_ptr_temp_major_c": 100.0,
    "alarm_loss_warn_pct": 12.0,
    "oltc_target_pu": 1.0,
    "oltc_deadband_pu": 0.0125,
    "oltc_ldc_pu": 0.01,
    "oltc_delay_s": 30.0,
    "grid_voltage_variation_pu": 0.012,
    "persist_interval_min": 15,
    "special_days": {},
    "history_incidents_per_week": 2.0,
}


def default_network_config() -> dict:
    return copy.deepcopy(DEFAULT_NETWORK_CONFIG)


def default_sim_config() -> dict:
    return copy.deepcopy(DEFAULT_SIM_CONFIG)


def split_counts(total: int, parts: int) -> list[int]:
    """Distribute `total` over `parts` as evenly as possible (remainder to the first parts)."""
    if parts <= 0:
        return []
    base, rem = divmod(int(total), int(parts))
    return [base + (1 if i < rem else 0) for i in range(parts)]


def dt_electrical(size_kva: float) -> dict:
    """Typical 11/0.433 kV distribution transformer parameters."""
    z = 4.5 if size_kva <= 200 else (4.75 if size_kva <= 500 else (5.0 if size_kva <= 630 else 5.5))
    pcu = size_kva * (0.0140 if size_kva <= 200 else (0.0120 if size_kva <= 500 else 0.0105))
    pfe = size_kva * 0.0022
    return dict(z_pct=z, pcu_kw=round(pcu, 3), pfe_kw=round(pfe, 3), i0_pct=1.6)


def ptr_electrical(size_kva: float) -> dict:
    z = 7.15 if size_kva <= 8000 else (8.35 if size_kva <= 12500 else 9.5)
    return dict(z_pct=z, pcu_kw=round(size_kva * 0.0055, 2), pfe_kw=round(size_kva * 0.0010, 2),
                i0_pct=0.25, tap_step_pct=1.25, tap_min=-8, tap_max=8, tap_nominal=0)
