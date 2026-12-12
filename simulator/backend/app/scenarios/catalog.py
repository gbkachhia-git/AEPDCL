"""Scenario catalogue: names, target types, parameter schemas and severity presets (docs/04 §5 'Scenarios')."""
from __future__ import annotations

SEVERITIES = ["low", "medium", "high", "critical"]


def _p(key, label, type_="number", default=None, min_=None, max_=None, unit=None, options=None, from_severity=False, help_=None):
    d = {"key": key, "label": label, "type": type_, "default": default, "from_severity": from_severity}
    if min_ is not None:
        d["min"] = min_
    if max_ is not None:
        d["max"] = max_
    if unit:
        d["unit"] = unit
    if options:
        d["options"] = options
    if help_:
        d["help"] = help_
    return d


RAMP = _p("ramp_s", "Ramp time", "number", 20, 0, 3600, "s (wall)", help_="Effect ramps in linearly over this time")

CATALOG: list[dict] = [
    dict(code="normal", name="Normal Grid Operation", description="Clears all active scenarios and faults and restores the baseline operating state.",
         target_types=[], requires_target=False, default_duration_s=None, params=[], presets={}),
    dict(code="transformer_overload", name="Transformer Overloading",
         description="Drives a distribution (or power) transformer above its rating; winding/oil temperature rises with I² (thermal response accelerated for demos).",
         target_types=["distribution_transformer", "power_transformer"], requires_target=True, default_duration_s=900,
         params=[_p("target_loading_pct", "Target loading", default=115, min_=50, max_=250, unit="%", from_severity=True), RAMP,
                 _p("thermal_speedup", "Thermal acceleration", default=40, min_=1, max_=500, unit="x", help_="Multiplies thermal-model time so temperature visibly rises during a demo")],
         presets={"low": {"target_loading_pct": 105}, "medium": {"target_loading_pct": 115}, "high": {"target_loading_pct": 130}, "critical": {"target_loading_pct": 150}}),
    dict(code="feeder_overload", name="Feeder Overloading", description="Scales the demand on all DTs of a feeder until feeder current exceeds its rated ampacity.",
         target_types=["feeder"], requires_target=True, default_duration_s=900,
         params=[_p("target_loading_pct", "Target feeder loading", default=110, min_=50, max_=220, unit="%", from_severity=True), RAMP],
         presets={"low": {"target_loading_pct": 95}, "medium": {"target_loading_pct": 105}, "high": {"target_loading_pct": 120}, "critical": {"target_loading_pct": 140}}),
    dict(code="low_voltage", name="Low Voltage", description="Substation: upstream 33 kV sag with OLTC blocked. Feeder: degraded conductor (higher R) so tail-end voltage collapses.",
         target_types=["substation", "feeder"], requires_target=True, default_duration_s=900,
         params=[_p("voltage_pu", "Bus voltage (substation target)", default=0.92, min_=0.7, max_=0.99, unit="pu", from_severity=True),
                 _p("r_multiplier", "Conductor R multiplier (feeder target)", default=3.0, min_=1, max_=10, unit="x", from_severity=True), RAMP],
         presets={"low": {"voltage_pu": 0.95, "r_multiplier": 2.0}, "medium": {"voltage_pu": 0.92, "r_multiplier": 3.0},
                  "high": {"voltage_pu": 0.89, "r_multiplier": 4.5}, "critical": {"voltage_pu": 0.85, "r_multiplier": 6.5}}),
    dict(code="high_voltage", name="High Voltage", description="Upstream 33 kV rise with OLTC blocked (cannot buck the voltage).",
         target_types=["substation"], requires_target=True, default_duration_s=900,
         params=[_p("voltage_pu", "Bus voltage", default=1.08, min_=1.01, max_=1.2, unit="pu", from_severity=True), RAMP],
         presets={"low": {"voltage_pu": 1.05}, "medium": {"voltage_pu": 1.08}, "high": {"voltage_pu": 1.11}, "critical": {"voltage_pu": 1.15}}),
    dict(code="feeder_outage", name="Feeder Outage", description="Permanent fault on a feeder section: the head breaker trips and all downstream DTs/meters lose supply. Restore via switching (isolate + tie).",
         target_types=["feeder"], requires_target=True, default_duration_s=None,
         params=[_p("fault_segment", "Fault segment (0 = head section, empty = random mid-feeder)", default=None, min_=0, max_=20),
                 _p("auto_reclose_on_stop", "Auto-reclose breaker when scenario stops", "boolean", True)],
         presets={}),
    dict(code="transformer_failure", name="Transformer Failure", description="Overheating followed by a trip (or instant trip) of a transformer; its consumers lose supply.",
         target_types=["distribution_transformer", "power_transformer"], requires_target=True, default_duration_s=None,
         params=[_p("mode", "Failure mode", "select", "overheat_then_trip", options=["overheat_then_trip", "instant_trip"]),
                 _p("ramp_s", "Overheat ramp before trip", default=45, min_=0, max_=3600, unit="s (wall)")], presets={}),
    dict(code="communication_failure", name="Communication Failure",
         description="Target assets (and their downstream telemetry points) stop publishing; the main application must detect staleness.",
         target_types=["substation", "feeder", "distribution_transformer", "smart_meter"], requires_target=False, default_duration_s=600,
         params=[_p("percent_meters", "If no target: percent of meters affected", default=15, min_=1, max_=100, unit="%", from_severity=True)],
         presets={"low": {"percent_meters": 5}, "medium": {"percent_meters": 15}, "high": {"percent_meters": 35}, "critical": {"percent_meters": 70}}),
    dict(code="high_technical_losses", name="High Technical Losses", description="Degraded conductors/joints on a feeder (R multiplier) plus extra transformer losses and harmonics.",
         target_types=["feeder"], requires_target=True, default_duration_s=1200,
         params=[_p("r_multiplier", "Conductor R multiplier", default=3.0, min_=1, max_=12, unit="x", from_severity=True),
                 _p("dt_loss_multiplier", "DT loss multiplier", default=2.0, min_=1, max_=6, unit="x", from_severity=True), RAMP],
         presets={"low": {"r_multiplier": 2.0, "dt_loss_multiplier": 1.5}, "medium": {"r_multiplier": 3.0, "dt_loss_multiplier": 2.0},
                  "high": {"r_multiplier": 4.5, "dt_loss_multiplier": 3.0}, "critical": {"r_multiplier": 7.0, "dt_loss_multiplier": 4.5}}),
    dict(code="abnormal_power_factor", name="Abnormal Power Factor", description="Forces a poor (lagging, or leading from capacitor over-compensation) power factor on the target's loads.",
         target_types=["feeder", "distribution_transformer", "substation"], requires_target=True, default_duration_s=900,
         params=[_p("power_factor", "Power factor", default=0.75, min_=0.3, max_=0.95, from_severity=True),
                 _p("mode", "Mode", "select", "lagging", options=["lagging", "leading"]), RAMP],
         presets={"low": {"power_factor": 0.84}, "medium": {"power_factor": 0.75}, "high": {"power_factor": 0.65}, "critical": {"power_factor": 0.5}}),
    dict(code="solar_fluctuation", name="Solar Generation Fluctuation", description="Fast cloud transients on solar PV (one plant or all): output swings, causing voltage/flow fluctuations.",
         target_types=["solar_pv"], requires_target=False, default_duration_s=900,
         params=[_p("depth", "Cloud depth", default=0.6, min_=0.1, max_=0.98, from_severity=True), _p("period_s", "Fluctuation period", default=90, min_=10, max_=900, unit="s (wall)"), RAMP],
         presets={"low": {"depth": 0.4}, "medium": {"depth": 0.6}, "high": {"depth": 0.8}, "critical": {"depth": 0.95}}),
    dict(code="sudden_load_increase", name="Sudden Load Increase", description="Step increase of demand at the target (substation, feeder or DT).",
         target_types=["substation", "feeder", "distribution_transformer"], requires_target=True, default_duration_s=600,
         params=[_p("increase_pct", "Load increase", default=40, min_=1, max_=300, unit="%", from_severity=True), _p("ramp_s", "Ramp time", default=5, min_=0, max_=600, unit="s (wall)")],
         presets={"low": {"increase_pct": 15}, "medium": {"increase_pct": 30}, "high": {"increase_pct": 55}, "critical": {"increase_pct": 90}}),
    dict(code="frequency_deviation", name="Frequency Deviation", description="System frequency pushed away from 50 Hz (under- or over-frequency event).",
         target_types=[], requires_target=False, default_duration_s=300,
         params=[_p("delta_hz", "Deviation magnitude", default=0.6, min_=0.05, max_=3.0, unit="Hz", from_severity=True),
                 _p("direction", "Direction", "select", "under", options=["under", "over"]), RAMP],
         presets={"low": {"delta_hz": 0.3}, "medium": {"delta_hz": 0.6}, "high": {"delta_hz": 1.0}, "critical": {"delta_hz": 1.6}}),
    dict(code="multi_event", name="Multiple Simultaneous Grid Events", description="Launches several unrelated incidents at random targets at once (overload, low voltage, comm failure, load surge, solar swing).",
         target_types=[], requires_target=False, default_duration_s=900,
         params=[_p("count", "Number of simultaneous events", default=3, min_=2, max_=6, from_severity=True)],
         presets={"low": {"count": 2}, "medium": {"count": 3}, "high": {"count": 4}, "critical": {"count": 5}}),
]

BY_CODE = {c["code"]: c for c in CATALOG}


def catalog_public() -> list[dict]:
    out = []
    for c in CATALOG:
        out.append({
            "code": c["code"], "name": c["name"], "description": c["description"], "target_types": c["target_types"],
            "requires_target": c["requires_target"], "default_duration_s": c["default_duration_s"], "severity_levels": SEVERITIES,
            "params": c["params"], "severity_presets": c["presets"],
        })
    return out


def resolve_params(code: str, severity: str, user_params: dict | None) -> dict:
    c = BY_CODE[code]
    params = {p["key"]: p["default"] for p in c["params"]}
    params.update(c["presets"].get(severity, {}))
    for k, v in (user_params or {}).items():
        if v is not None and v != "":
            params[k] = v
    return params
