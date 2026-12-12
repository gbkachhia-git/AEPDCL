"""Alert catalogue: categories, severities, default rules (data, editable in the DB), mitigation text, deep links.

Thresholds are NOT hard-coded here: a level either names an `app_settings` key (`setting`, resolved live) or carries an
explicit `value` that an administrator can edit in `alert_rules` (e.g. the 120 % "critical overload" step, which has no
platform-wide setting).  The defaults below are only the seed for a fresh database.
"""
from __future__ import annotations

from typing import Any

SEVERITIES = ("low", "medium", "high", "critical")
SEV_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
OPEN_STATES = ("open", "acknowledged", "assigned")  # "live" lifecycle states
ALL_STATES = ("open", "acknowledged", "assigned", "resolved", "closed")
SOURCES = ("rule", "analytics", "scada", "manual")


def rank(sev: str | None) -> int:
    return SEV_RANK.get((sev or "").lower(), 0)


# category -> label, trend field shown in the detail drawer, kind used when auto-publishing to external systems,
# RFP delivery method, mitigation options (plain-language, actionable)
CATEGORIES: dict[str, dict[str, Any]] = {
    "overvoltage": {"label": "Overvoltage", "trend": "v_pu", "publish_kind": "voltage_violation", "delivery": "Pop-up with visualization",
                    "mitigation": ["Check/lower the OLTC tap on the supplying power transformer", "Switch out capacitor banks on the feeder during light load",
                                   "Review DER (solar) export on this feeder", "Run a load-flow / what-if study to size the correction"]},
    "undervoltage": {"label": "Undervoltage", "trend": "v_pu", "publish_kind": "voltage_violation", "delivery": "Pop-up with visualization",
                     "mitigation": ["Raise the OLTC tap on the supplying power transformer", "Switch in a capacitor bank near the tail end",
                                    "Transfer part of the load to an adjacent feeder via a tie switch", "Run a load-flow / what-if study to size the correction"]},
    "overloading": {"label": "Overloading", "trend": "loading_pct", "publish_kind": "alert", "delivery": "Dashboard + load-flow analysis",
                    "mitigation": ["Shift load to an adjacent feeder/transformer through a normally-open tie", "Check for illegal/unauthorised connections on the asset",
                                   "Schedule transformer augmentation if loading persists above 90 %", "Run a what-if study for load transfer"]},
    "transformer_temperature": {"label": "Transformer temperature", "trend": "temp_c", "publish_kind": "asset_health", "delivery": "Dashboard + roster",
                                "mitigation": ["Reduce loading on the transformer", "Inspect cooling (oil level, radiators, fans)", "Schedule oil/DGA test"]},
    "transformer_failure": {"label": "Transformer failure", "trend": "v_pu", "publish_kind": "fault_detection", "delivery": "Pop-up, GIS/SLD",
                            "mitigation": ["Dispatch a crew to inspect/replace the transformer", "Isolate the transformer and restore consumers through LT/HT alternate supply if available",
                                           "Verify HT fuse / protection operation"]},
    "feeder_outage": {"label": "Feeder outage", "trend": "v_pu", "publish_kind": "fault_detection", "delivery": "Pop-up, GIS/SLD",
                      "mitigation": ["Identify the faulted section and isolate it", "Restore healthy downstream sections through a normally-open tie to an adjacent feeder (check its spare capacity)",
                                     "Dispatch a patrol crew to the faulted section", "Notify affected consumers via OMS"]},
    "supply_loss": {"label": "Supply loss at transformer", "trend": "v_pu", "publish_kind": "fault_detection", "delivery": "Pop-up, GIS/SLD",
                    "mitigation": ["Check the upstream HT fuse / switch of the transformer", "Dispatch a crew; confirm whether the feeder is healthy"]},
    "communication_failure": {"label": "Communication failure", "trend": "v_pu", "publish_kind": "alert", "delivery": "Dashboard",
                              "mitigation": ["Check RTU/modem power and the communication link", "Verify the telemetry gateway/broker is reachable",
                                             "Treat displayed values as stale until communication is restored"]},
    "frequency_deviation": {"label": "Frequency deviation", "trend": "freq_hz", "publish_kind": "alert", "delivery": "Pop-up",
                            "mitigation": ["Coordinate with the state load dispatch centre", "Review under-frequency load-shedding readiness", "Check for loss of generation/DER trip"]},
    "power_factor": {"label": "Power-factor violation", "trend": "pf", "publish_kind": "alert", "delivery": "Dashboard",
                     "mitigation": ["Commission/switch in capacitor banks near the load", "Identify large inductive consumers and enforce PF compensation"]},
    "abnormal_losses": {"label": "Abnormal power losses", "trend": "loading_pct", "publish_kind": "power_loss", "delivery": "Dashboard + report",
                        "mitigation": ["Audit DT-wise energy balance for the feeder", "Check for theft/bypassed meters at the highest-loss transformers",
                                       "Inspect loose joints and undersized conductors on the trunk", "Check metering/CT errors"]},
    "abnormal_consumption": {"label": "Abnormal energy consumption", "trend": "p_kw", "publish_kind": "alert", "delivery": "Dashboard + trend",
                             "mitigation": ["Compare against the seasonal profile and recent switching", "Check for unmetered/illegal load or a feeder reconfiguration"]},
    "equipment_health": {"label": "Equipment health warning", "trend": "temp_c", "publish_kind": "asset_health", "delivery": "Dashboard + roster",
                         "mitigation": ["Prioritise in the maintenance roster", "Review loading history and thermal stress drivers", "Plan inspection / testing"]},
    "predictive_maintenance": {"label": "Predictive maintenance", "trend": "loading_pct", "publish_kind": "asset_health", "delivery": "Dashboard + roster",
                               "mitigation": ["Schedule preventive maintenance before the projected stress window", "Consider load relief or replacement planning"]},
    "predicted_overload": {"label": "Predicted overload", "trend": "loading_pct", "publish_kind": "overload_prediction", "delivery": "Dashboard + forecast",
                           "mitigation": ["Pre-emptively transfer load before the forecast peak", "Schedule demand response / load shedding plan", "Run a what-if study for the forecast peak"]},
    "load_imbalance": {"label": "Load imbalance", "trend": "i_unbalance_pct", "publish_kind": "alert", "delivery": "Dashboard + load-flow",
                       "mitigation": ["Re-balance single-phase connections across phases R/Y/B", "Inspect neutral connection and LT feeders"]},
    "der_upstream_flow": {"label": "High upstream DER power flow", "trend": "p_kw", "publish_kind": "alert", "delivery": "Pop-up + financial dashboard",
                          "mitigation": ["Curtail or re-time DER export on the feeder", "Dispatch BESS to absorb surplus generation", "Review reverse-flow protection settings"]},
    "load_trend": {"label": "Load trend anomaly", "trend": "loading_pct", "publish_kind": "alert", "delivery": "Dashboard + trend",
                   "mitigation": ["Investigate the root cause of the abnormal load change", "Check recent switching or consumer additions"]},
    "generation_trend": {"label": "Generation trend anomaly", "trend": "p_kw", "publish_kind": "alert", "delivery": "Dashboard + forecast",
                         "mitigation": ["Inspect the inverter / string status", "Check soiling, shading or curtailment", "Confirm irradiance sensor health"]},
    "voltage_trend": {"label": "Voltage trend anomaly", "trend": "v_pu", "publish_kind": "voltage_violation", "delivery": "Dashboard + trend",
                      "mitigation": ["Check the OLTC tap-changer operation and AVR settings", "Review gradual load growth or DER impact on this feeder"]},
    "scada_alarm": {"label": "SCADA alarm", "trend": "v_pu", "publish_kind": "alert", "delivery": "Pop-up",
                    "mitigation": ["Validate the alarm against telemetry", "Follow the standard operating procedure for the alarm type"]},
}

# alarm / event type used by the simulator's SCADA ↔ our category
SCADA_TYPE_TO_CATEGORY = {
    "overload": "overloading", "overvoltage": "overvoltage", "undervoltage": "undervoltage", "frequency_deviation": "frequency_deviation",
    "power_factor": "power_factor", "comm_failure": "communication_failure", "feeder_outage": "feeder_outage",
    "transformer_failure": "transformer_failure", "abnormal_losses": "abnormal_losses", "high_temperature": "transformer_temperature",
}
SCADA_SEVERITY = {"critical": "critical", "major": "high", "warning": "medium", "minor": "low", "info": "low"}


def category_label(code: str) -> str:
    return CATEGORIES.get(code, {}).get("label", code.replace("_", " ").title())


def build_links(asset_id: str, feeder_id: str | None = None, substation_id: str | None = None, asset_type: str | None = None) -> dict[str, str]:
    q = f"?asset={asset_id}"
    links = {"asset": f"/assets/{asset_id}", "gis": f"/gis{q}", "sld": f"/sld{q}", "loadflow": f"/loadflow{q}", "rms": f"/rms{q}"}
    if feeder_id:
        links["feeder"] = f"/assets/{feeder_id}"
    if substation_id:
        links["substation"] = f"/assets/{substation_id}"
    return links


def fmt(v: Any, unit: str | None = None) -> str:
    if v is None:
        return "n/a"
    s = f"{v:.3f}".rstrip("0").rstrip(".") if isinstance(v, float) and abs(v) < 10 else (f"{v:.1f}" if isinstance(v, float) else str(v))
    return f"{s} {unit}".strip() if unit else s


def describe(category: str, asset_name: str, asset_id: str, value: Any, threshold: Any, unit: str | None, extra: str | None = None) -> tuple[str, str]:
    label = category_label(category)
    title = f"{label}: {asset_name or asset_id}"
    msg = f"{label} on {asset_name or asset_id} ({asset_id})"
    if value is not None:
        msg += f" — measured {fmt(value, unit)}"
        if threshold is not None:
            msg += f", limit {fmt(threshold, unit)}"
    if extra:
        msg += f". {extra}"
    return title, msg


_ALL_HT = ["substation", "feeder", "power_transformer", "distribution_transformer"]

# Default rule set. `levels` are evaluated worst-first; first match decides the severity.
DEFAULT_RULES: list[dict[str, Any]] = [
    dict(code="VOLT_UNDER", name="Undervoltage", category="undervoltage", kind="threshold", metric="v_pu", unit="pu", applies_to=_ALL_HT,
         levels=[{"severity": "high", "op": "lt", "setting": "threshold.voltage.warning_low"}, {"severity": "medium", "op": "lt", "setting": "threshold.voltage.normal_low"}],
         guards={"value_min": 0.2}, for_samples=2, clear_samples=2, clear_margin=0.005,
         description="Voltage below the normal band (a value below 0.2 pu is treated as an outage, not an undervoltage)."),
    dict(code="VOLT_OVER", name="Overvoltage", category="overvoltage", kind="threshold", metric="v_pu", unit="pu", applies_to=_ALL_HT,
         levels=[{"severity": "high", "op": "gt", "setting": "threshold.voltage.warning_high"}, {"severity": "medium", "op": "gt", "setting": "threshold.voltage.normal_high"}],
         for_samples=2, clear_samples=2, clear_margin=0.005, description="Voltage above the normal band."),
    dict(code="LOAD_OVER", name="Overloading", category="overloading", kind="threshold", metric="loading_pct", unit="%",
         applies_to=["substation", "feeder", "power_transformer", "distribution_transformer"],
         levels=[{"severity": "critical", "op": "gt", "value": 120.0}, {"severity": "high", "op": "gt", "setting": "threshold.loading.high_max"},
                 {"severity": "medium", "op": "ge", "setting": "threshold.loading.warning_max"}, {"severity": "low", "op": "ge", "setting": "threshold.loading.normal_max"}],
         for_samples=2, clear_samples=3, clear_margin=2.0, description="Loading above the configured bands (80/90/100 % by default; >120 % = critical)."),
    dict(code="TEMP_HIGH", name="Transformer temperature", category="transformer_temperature", kind="threshold", metric="temp_c", unit="°C",
         applies_to=["power_transformer", "distribution_transformer"],
         levels=[{"severity": "high", "op": "ge", "setting": "threshold.temp.dt_critical_c"}, {"severity": "medium", "op": "ge", "setting": "threshold.temp.dt_warn_c"}],
         for_samples=3, clear_samples=3, clear_margin=2.0, description="Oil temperature above warning / critical limits."),
    dict(code="FREQ_HIGH", name="Frequency high", category="frequency_deviation", kind="threshold", metric="freq_hz", unit="Hz", applies_to=["substation"],
         levels=[{"severity": "high", "op": "gt", "setting": "threshold.frequency.critical_high"}, {"severity": "medium", "op": "gt", "setting": "threshold.frequency.high"}],
         guards={"value_min": 40}, for_samples=2, clear_samples=2, clear_margin=0.05, description="System frequency above the normal band."),
    dict(code="FREQ_LOW", name="Frequency low", category="frequency_deviation", kind="threshold", metric="freq_hz", unit="Hz", applies_to=["substation"],
         levels=[{"severity": "high", "op": "lt", "setting": "threshold.frequency.critical_low"}, {"severity": "medium", "op": "lt", "setting": "threshold.frequency.low"}],
         guards={"value_min": 40}, for_samples=2, clear_samples=2, clear_margin=0.05, description="System frequency below the normal band."),
    dict(code="PF_LOW", name="Power-factor violation", category="power_factor", kind="threshold", metric="pf", unit="", applies_to=["feeder", "substation", "power_transformer"],
         levels=[{"severity": "medium", "op": "lt", "value": 0.80}, {"severity": "low", "op": "lt", "setting": "threshold.pf.min"}],
         guards={"min_abs_p_kw": 100.0, "value_min": 0.05}, for_samples=3, clear_samples=3, clear_margin=0.01,
         description="Power factor below the minimum (only evaluated while the asset carries ≥ 100 kW)."),
    dict(code="IMBALANCE", name="Phase load imbalance", category="load_imbalance", kind="threshold", metric="i_unbalance_pct", unit="%", applies_to=["distribution_transformer", "feeder"],
         levels=[{"severity": "high", "op": "ge", "value": 20.0}, {"severity": "medium", "op": "ge", "value": 10.0}],
         for_samples=3, clear_samples=3, clear_margin=1.0, description="Phase current unbalance (max deviation from the mean, %). Derived from i_r/i_y/i_b when not supplied."),
    dict(code="REVERSE_FLOW", name="High upstream DER power flow", category="der_upstream_flow", kind="threshold", metric="p_kw", unit="kW",
         applies_to=["feeder", "distribution_transformer"], levels=[{"severity": "high", "op": "lt", "value": -50.0}],
         for_samples=3, clear_samples=3, clear_margin=10.0, params={"export_rate_per_kwh": 3.0, "currency": "INR"},
         description="Net power flowing upstream (DER generation exceeds local demand). Financial impact is an estimate using `params.export_rate_per_kwh`."),
    dict(code="FEEDER_OUTAGE", name="Feeder outage", category="feeder_outage", kind="supply", metric="v_pu", unit="pu", applies_to=["feeder"],
         levels=[{"severity": "critical", "op": "lt", "value": 0.2}], for_samples=2, clear_samples=2,
         params={"dead_v_pu": 0.2, "restore_v_pu": 0.8}, description="Feeder de-energised: supply_ok=false or voltage below `dead_v_pu`."),
    dict(code="DT_SUPPLY", name="Transformer supply loss / failure", category="supply_loss", kind="supply", metric="v_pu", unit="pu", applies_to=["distribution_transformer"],
         levels=[{"severity": "high", "op": "lt", "value": 0.2}], for_samples=2, clear_samples=2,
         params={"dead_v_pu": 0.2, "restore_v_pu": 0.8, "hv_alive_fraction": 0.8, "failure_severity": "critical"},
         description="DT secondary dead. If its feeder is out the consequence is attached to the feeder-outage alert (no separate alert); if the HV side is alive the "
                     "category is 'transformer_failure' (critical), otherwise 'supply_loss'."),
    dict(code="COMM_FAIL", name="Communication failure", category="communication_failure", kind="stale", metric=None, applies_to=["substation", "feeder", "power_transformer", "distribution_transformer", "solar_pv", "bess"],
         levels=[], params={"interval_s": 30, "severity": {"substation": "high", "feeder": "high", "power_transformer": "high", "distribution_transformer": "medium", "solar_pv": "medium", "bess": "medium"},
                            "system_fraction": 0.6, "meter_dt_fraction": 0.5, "min_assets": 5},
         description="No telemetry for `telemetry.stale_after_s`. If ≥ `system_fraction` of assets are silent at once ONE feed-level alert is raised instead of per-asset alerts."),
    dict(code="PRED_OVERLOAD", name="Predicted overload", category="predicted_overload", kind="analytics", metric="loading_pct", unit="%",
         applies_to=["feeder", "power_transformer", "distribution_transformer"], levels=[], for_samples=1, clear_samples=1,
         params={"interval_s": 900, "horizon_h": 24, "limit_fraction": 1.0, "risk_probability": 0.2, "min_loading_pct": 55.0, "max_assets": 30, "history_days": 21, "min_forecast_days": 14, "min_profile_days": 3},
         description="Forecast (ridge/GBR on calendar+lag features, ≥14 days of history) — falls back to a labelled seasonal-profile projection when history is shorter."),
    dict(code="ANOM_CONSUMPTION", name="Abnormal consumption", category="abnormal_consumption", kind="analytics", metric="p_kw", unit="kW", applies_to=["feeder", "power_transformer"],
         levels=[], params={"interval_s": 600, "window_days": 7, "recent_hours": 6, "min_severity": "major", "max_assets": 60},
         description="Seasonal-baseline (MAD) anomaly detection on hourly demand."),
    dict(code="LOAD_TREND", name="Load trend anomaly", category="load_trend", kind="analytics", metric="loading_pct", unit="%", applies_to=["feeder", "power_transformer"],
         levels=[], params={"interval_s": 600, "window_days": 7, "recent_hours": 6, "max_assets": 60},
         description="Drift (CUSUM) / rate-of-change anomalies on hourly loading."),
    dict(code="VOLT_TREND", name="Voltage trend anomaly", category="voltage_trend", kind="analytics", metric="v_pu", unit="pu", applies_to=["feeder", "substation"],
         levels=[], params={"interval_s": 600, "window_days": 7, "recent_hours": 6, "max_assets": 60},
         description="Persistent voltage drift / anomalies on hourly voltage."),
    dict(code="LOSS_ABNORMAL", name="Abnormal losses", category="abnormal_losses", kind="analytics", metric="loss_pct", unit="%", applies_to=["feeder"],
         levels=[{"severity": "high", "op": "ge", "setting": "threshold.loss.feeder_critical_pct"}, {"severity": "medium", "op": "ge", "setting": "threshold.loss.feeder_warn_pct"}],
         params={"interval_s": 900, "window_h": 24, "min_input_kwh": 500.0, "max_assets": 60},
         description="Feeder input energy vs Σ downstream DT energy over the window (energy balance engine)."),
    dict(code="HEALTH_INDEX", name="Equipment health index", category="equipment_health", kind="analytics", metric="health_score", unit="", applies_to=["power_transformer", "distribution_transformer"],
         levels=[], params={"interval_s": 86400, "window_days": 7, "max_assets": 250, "ambient_c": 30.0, "min_risk": "high"},
         description="Transformer health index (thermal ageing, loading stress, temperature, age). Heuristic weights — not calibrated on failure data."),
    dict(code="GEN_TREND", name="Generation trend anomaly", category="generation_trend", kind="analytics", metric="p_kw", unit="kW", applies_to=["solar_pv"],
         levels=[], params={"interval_s": 300, "min_irradiance_wm2": 250.0, "min_ratio": 0.5, "rated_ref_wm2": 1000.0},
         description="Solar output far below the irradiance-implied expectation (P ≈ P_rated · G/1000)."),
]

# settings owned by this module (seeded into app_settings when missing — editable in /admin/config)
ALERT_SETTINGS: list[dict[str, Any]] = [
    dict(key="alerts.reminder_min_severity", value="medium", value_type="select", constraints={"options": list(SEVERITIES)}, description="Lowest severity that gets unacknowledged-alert reminders"),
    dict(key="alerts.escalate_min_severity", value="high", value_type="select", constraints={"options": list(SEVERITIES)}, description="Lowest severity escalated to management when unacknowledged (RFP: Critical/High)"),
    dict(key="alerts.max_reminders", value=3, value_type="integer", constraints={"min": 0, "max": 50}, description="Maximum reminders per alert"),
    dict(key="alerts.notify_min_severity", value="high", value_type="select", constraints={"options": list(SEVERITIES)}, description="Lowest severity that generates a delivery record for responders when raised"),
    dict(key="alerts.escalation_roles", value="discom_admin,management_viewer", value_type="string", constraints=None, description="Roles notified on escalation (comma separated)"),
    dict(key="alerts.auto_publish_enabled", value=True, value_type="bool", constraints=None, description="Publish new alerts to external systems (SCADA/OMS) through the integration hub"),
    dict(key="alerts.auto_publish_min_severity", value="high", value_type="select", constraints={"options": list(SEVERITIES)}, description="Lowest severity published outward"),
    dict(key="alerts.engine.enabled", value=True, value_type="bool", constraints=None, description="Evaluate rules on live telemetry"),
    dict(key="alerts.analytics.enabled", value=True, value_type="bool", constraints=None, description="Run periodic analytics evaluators (forecast, anomaly, losses, health)"),
    dict(key="alerts.update_min_interval_s", value=30, value_type="integer", constraints={"min": 1, "max": 3600}, description="Minimum seconds between database updates of a persisting alert"),
    dict(key="alerts.auto_close_cleared_h", value=24, value_type="number", constraints={"min": 1, "max": 720}, description="Hours after which a cleared (or resolved) alert that nobody touched is closed automatically"),
    dict(key="alerts.max_row_age_s", value=900, value_type="integer", constraints={"min": 10, "max": 86400}, description="Telemetry older than this (relative to the newest sample) is ignored by the live rule engine"),
]
