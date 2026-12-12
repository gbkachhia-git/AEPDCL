"""Catalog of the 15 GIS layers (BRIEF M2). Legends are generated from the configured thresholds."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core import settings_service as ss
from app.modules.gis.status import STATIC_COLOR, color_for


@dataclass(frozen=True)
class Layer:
    key: str
    name: str
    group: str                 # Assets | DER | Analysis | Operations
    kind: str                  # asset | overlay
    geometry: str              # point | line | mixed
    types: tuple[str, ...] = ()
    detail_types: tuple[str, ...] = ()      # extra types shown at/above `detail_min_zoom` (e.g. PTRs inside a substation)
    detail_min_zoom: int = 15
    default_visible: bool = False
    min_zoom: int = 0
    cluster_below_zoom: int = 0             # points are grid-clustered below this zoom (0 = never)
    metric: str | None = None               # default colour metric for overlays
    description: str = ""
    order: int = 0


LAYERS: tuple[Layer, ...] = (
    Layer("substations", "Substations", "Assets", "asset", "point", ("substation",), ("power_transformer", "capacitor_bank"), 15, True, 0, 0, None,
          "33/11 kV substations (power transformers and capacitor banks appear when zoomed in)", 1),
    Layer("feeders", "Feeders", "Assets", "asset", "line", ("feeder",), (), 15, True, 0, 0, None,
          "11 kV feeder routes, coloured by the selected metric (loading by default)", 2),
    Layer("distribution_transformers", "Distribution Transformers", "Assets", "asset", "point", ("distribution_transformer",), (), 15, True, 9, 12, None,
          "11/0.433 kV distribution transformers (clustered when zoomed out)", 3),
    Layer("switches", "Switches", "Assets", "asset", "point", ("switch", "isolator"), (), 15, False, 11, 14, None,
          "Sectionalising / tie switches and isolators with open-closed position", 4),
    Layer("circuit_breakers", "Circuit Breakers", "Assets", "asset", "point", ("circuit_breaker",), (), 15, False, 12, 15, None,
          "Feeder head breakers", 5),
    Layer("smart_meters", "Smart Meters", "Assets", "asset", "point", ("smart_meter",), (), 15, False, 12, 16, None,
          "AMI smart meters (clustered until street level)", 6),
    Layer("consumers", "Consumers", "Assets", "asset", "point", ("consumer",), (), 15, False, 12, 16, None,
          "Consumer service connections", 7),
    Layer("solar", "Solar Installations", "DER", "asset", "point", ("solar_pv",), (), 15, True, 0, 0, None,
          "Rooftop / ground solar PV with live generation", 8),
    Layer("other_der", "Other DERs", "DER", "asset", "point", ("bess", "wind", "other_der"), (), 15, True, 0, 0, None,
          "Battery storage, wind and other distributed generation", 9),
    Layer("voltage_profile", "Voltage Profile", "Analysis", "overlay", "line", ("feeder",), (), 15, False, 0, 0, "voltage",
          "Feeder segments coloured by the measured voltage at the transformer each segment serves", 10),
    Layer("loading", "Loading %", "Analysis", "overlay", "mixed", ("feeder", "power_transformer", "distribution_transformer"), (), 15, False, 0, 0, "loading",
          "Loading halo with percentage on feeders and transformers", 11),
    Layer("losses", "Power Losses", "Analysis", "overlay", "mixed", ("feeder", "substation"), (), 15, False, 0, 0, "losses",
          "Feeder line losses = input energy − Σ downstream transformer demand (calculated from latest readings)", 12),
    Layer("outages", "Outages", "Operations", "overlay", "mixed", (), (), 15, False, 0, 0, "outage",
          "De-energised assets and active outages (from telemetry supply state, switch positions and OMS/alert records)", 13),
    Layer("comms", "Communication Status", "Operations", "overlay", "point", (), (), 15, False, 0, 0, "comms",
          "Assets that have stopped reporting (grey) or never reported", 14),
    Layer("faults", "Fault Locations", "Operations", "overlay", "point", (), (), 15, False, 0, 0, None,
          "Fault / protection-operation locations from SCADA alarms, alerts and tripped breakers", 15),
)
LAYER_BY_KEY = {l.key: l for l in LAYERS}


def _legend(metric: str | None) -> list[dict[str, Any]]:
    t = ss.thresholds()
    v, l = t["voltage"], t["loading"]
    c = color_for
    if metric == "loading":
        return [{"label": f"< {l['normal_max']:g} %", "color": c("normal")}, {"label": f"{l['normal_max']:g}–{l['warning_max']:g} %", "color": c("warning")},
                {"label": f"{l['warning_max']:g}–{l['high_max']:g} %", "color": c("high")}, {"label": f"> {l['high_max']:g} % (overloaded)", "color": c("critical")}]
    if metric == "voltage":
        return [{"label": f"{v['normal_low']:g}–{v['normal_high']:g} pu", "color": c("normal")},
                {"label": f"{v['warning_low']:g}–{v['normal_low']:g} / {v['normal_high']:g}–{v['warning_high']:g} pu", "color": c("warning")},
                {"label": f"< {v['warning_low']:g} or > {v['warning_high']:g} pu", "color": c("critical")}]
    if metric == "losses":
        ls = t["loss"]
        return [{"label": f"< {ls['feeder_warn_pct']:g} %", "color": c("normal")}, {"label": f"{ls['feeder_warn_pct']:g}–{ls['feeder_critical_pct']:g} %", "color": c("warning")},
                {"label": f"> {ls['feeder_critical_pct']:g} %", "color": c("critical")}, {"label": "insufficient data", "color": STATIC_COLOR}]
    if metric == "comms":
        return [{"label": "reporting", "color": c("normal")}, {"label": "no communication", "color": c("no_comms")}]
    if metric == "outage":
        return [{"label": "energised", "color": c("normal")}, {"label": "de-energised", "color": c("de_energised"), "dashed": True}]
    return [{"label": "normal", "color": c("normal")}, {"label": "warning", "color": c("warning")}, {"label": "high loading", "color": c("high")},
            {"label": "critical / overloaded", "color": c("critical")}, {"label": "no communication", "color": c("no_comms")},
            {"label": "de-energised", "color": c("de_energised"), "dashed": True}, {"label": "no telemetry (static)", "color": STATIC_COLOR}]


def catalog(counts: dict[str, int], availability: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for l in LAYERS:
        n = sum(counts.get(t, 0) for t in l.types) if l.types else None
        av = availability.get(l.key, {"available": True})
        out.append({
            "key": l.key, "name": l.name, "group": l.group, "kind": l.kind, "geometry": l.geometry, "types": list(l.types),
            "detail_types": list(l.detail_types), "default_visible": l.default_visible, "min_zoom": l.min_zoom,
            "cluster_below_zoom": l.cluster_below_zoom, "metric": l.metric, "description": l.description, "order": l.order,
            "feature_count": n, "legend": _legend(l.metric) if l.kind == "overlay" else _legend(None) if l.key != "feeders" else _legend("loading"),
            "available": av.get("available", True), "availability_note": av.get("note"),
        })
    return out


def colour_by_options() -> list[dict[str, Any]]:
    return [{"key": "status", "label": "Overall status", "legend": _legend(None)},
            {"key": "loading", "label": "Loading %", "legend": _legend("loading")},
            {"key": "voltage", "label": "Voltage (pu)", "legend": _legend("voltage")},
            {"key": "comms", "label": "Communication", "legend": _legend("comms")},
            {"key": "losses", "label": "Power losses %", "legend": _legend("losses")},
            {"key": "outage", "label": "Energised / outage", "legend": _legend("outage")}]
