"""Domain vocabulary for the deterministic planner: entities, metrics, units, synonyms."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Entity:
    key: str
    types: tuple[str, ...]  # assets.asset_type values
    label: str  # plural label
    words: tuple[str, ...]  # phrases (longest first matching is done by the parser)


ENTITIES: dict[str, Entity] = {
    "substation": Entity("substation", ("substation",), "substations", ("substations", "substation", "sub-stations", "sub-station", "sub stations", "sub station")),
    "feeder": Entity("feeder", ("feeder",), "feeders", ("11kv feeders", "11 kv feeders", "11kv feeder", "11 kv feeder", "feeders", "feeder")),
    "distribution_transformer": Entity("distribution_transformer", ("distribution_transformer",), "distribution transformers",
                                       ("distribution transformers", "distribution transformer", "dts", "dt", "dtrs", "dtr")),
    "power_transformer": Entity("power_transformer", ("power_transformer",), "power transformers",
                                ("power transformers", "power transformer", "ptrs", "ptr", "33/11 kv transformers")),
    "transformer": Entity("transformer", ("distribution_transformer", "power_transformer"), "transformers", ("transformers", "transformer")),
    "smart_meter": Entity("smart_meter", ("smart_meter",), "smart meters", ("smart meters", "smart meter", "meters", "meter", "ami meters")),
    "solar_pv": Entity("solar_pv", ("solar_pv",), "solar installations", ("solar installations", "solar installation", "solar plants", "solar plant", "solar pv", "solar", "pv plants")),
    "bess": Entity("bess", ("bess",), "battery storage systems", ("battery storage", "batteries", "battery", "bess")),
    "consumer": Entity("consumer", (), "consumers", ("consumers", "consumer", "customers", "customer")),
    "alert": Entity("alert", (), "alerts", ("alerts", "alert", "alarms", "alarm")),
    "outage": Entity("outage", (), "outages", ("outages", "outage", "interruptions", "interruption", "power cuts")),
    "network": Entity("network", (), "network", ("network", "grid", "system", "total")),
}
ENTITY_LABEL = {k: v.label for k, v in ENTITIES.items()}
# longest phrase first so "distribution transformer" beats "transformer"
ENTITY_PHRASES: list[tuple[str, str]] = sorted(
    [(w, e.key) for e in ENTITIES.values() for w in e.words if e.key != "network"], key=lambda x: -len(x[0])
)


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    unit: str
    words: tuple[str, ...]
    col: str  # telemetry / telemetry_latest column
    roll_avg: str | None = None
    roll_max: str | None = None
    roll_min: str | None = None
    decimals: int = 2
    cumulative: bool = False


METRICS: dict[str, Metric] = {
    "loading_pct": Metric("loading_pct", "Loading", "%", ("loading", "loaded", "overloaded", "overloading", "overload", "utilisation", "utilization", "capacity used", "capacity"),
                          "loading_pct", "avg_loading_pct", "max_loading_pct", None, 1),
    "v_ll_kv": Metric("v_ll_kv", "Voltage", "kV", ("voltage", "voltages", "volts"), "v_ll_kv", None, None, None, 3),
    "v_pu": Metric("v_pu", "Voltage", "pu", ("per unit", "p.u.", "pu"), "v_pu", "avg_v_pu", "max_v_pu", "min_v_pu", 3),
    "v_r": Metric("v_r", "Phase voltage", "V", ("phase voltage",), "v_r", None, None, None, 1),
    "p_kw": Metric("p_kw", "Active power", "kW", ("load profile", "demand", "load", "active power", "power", "kw", "generation", "generating"),
                   "p_kw", "avg_p_kw", "max_p_kw", "min_p_kw", 1),
    "q_kvar": Metric("q_kvar", "Reactive power", "kVAr", ("reactive power", "kvar", "kvars"), "q_kvar", "avg_q_kvar", None, None, 1),
    "pf": Metric("pf", "Power factor", "", ("power factor", "pf"), "pf", "avg_pf", None, None, 3),
    "energy_kwh": Metric("energy_kwh", "Energy", "kWh", ("energy consumption", "energy", "consumption", "consumed", "kwh", "usage", "units"),
                         "energy_kwh", None, None, None, 0, True),
    "temp_c": Metric("temp_c", "Oil temperature", "°C", ("oil temperature", "temperature", "temp"), "temp_c", "avg_temp_c", "max_temp_c", None, 1),
    "i_avg_a": Metric("i_avg_a", "Current", "A", ("current", "amps", "amperes", "ampere"), "i_avg_a", "avg_i_avg_a", "max_i_avg_a", None, 1),
    "freq_hz": Metric("freq_hz", "Frequency", "Hz", ("frequency", "hz"), "freq_hz", "avg_freq_hz", None, None, 3),
    "soc_pct": Metric("soc_pct", "State of charge", "%", ("state of charge", "soc"), "soc_pct", None, None, None, 1),
    "irradiance_wm2": Metric("irradiance_wm2", "Irradiance", "W/m²", ("irradiance",), "irradiance_wm2", None, None, None, 0),
    "health_score": Metric("health_score", "Health score", "", ("health score", "health"), "health_score", None, None, None, 0),
}
# phrases checked longest-first
METRIC_PHRASES: list[tuple[str, str]] = sorted([(w, m.key) for m in METRICS.values() for w in m.words], key=lambda x: -len(x[0]))

# which metric a bare word implies for an entity (voltage of an HT asset is kV, of a DT is pu)
HT_ENTITIES = {"feeder", "substation", "power_transformer"}


def voltage_metric_for(entity: str, unit: str | None) -> str:
    if unit:
        u = unit.lower()
        if u == "kv":
            return "v_ll_kv"
        if u in ("pu", "p.u."):
            return "v_pu"
        if u in ("v", "volt", "volts"):
            return "v_r"
    return "v_ll_kv" if entity in HT_ENTITIES else "v_pu"


def default_metric(entity: str) -> str:
    return {"solar_pv": "p_kw", "bess": "p_kw", "smart_meter": "p_kw", "substation": "loading_pct", "power_transformer": "loading_pct"}.get(entity, "loading_pct")


_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20}
_NUM_RE = "|".join(_NUM)


def find_top_n(text: str) -> tuple[int | None, str | None]:
    """('top 10', 'bottom five', 'highest 5') -> (10, 'desc') ..."""
    t = text.lower()
    m = re.search(rf"\b(top|bottom|highest|lowest|worst|best|first|largest|smallest)\s+(\d+|{_NUM_RE})\b", t)
    if m:
        n = int(m.group(2)) if m.group(2).isdigit() else _NUM[m.group(2)]
        word = m.group(1)
        return n, ("asc" if word in ("bottom", "lowest", "best", "smallest") else "desc")
    m = re.search(rf"\b(\d+|{_NUM_RE})\s+(?:most|highest|lowest|worst|top|largest)\b", t)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _NUM[m.group(1)]
        return n, None
    if re.search(r"\b(highest|largest|worst|maximum|max|most)\b", t):
        return None, "desc"
    if re.search(r"\b(lowest|smallest|least|minimum|min|best)\b", t):
        return None, "asc"
    return None, None
