"""Schema catalog for Text-to-SQL: the ONLY tables/columns a generated query may touch.

* Tables are an explicit allow-list (core analytics tables + soft-detected optional ones). Users, roles, audit log,
  app_settings, integration connectors/messages and every other table are never visible to generated SQL.
* Columns are introspected from the live database (so new columns appear automatically) minus JSON blobs and anything
  that looks like a secret.
* Curated descriptions/synonyms/join paths make the catalog useful both to the deterministic planner and to an LLM prompt.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.engine import Engine

# table -> description  (order = order in the LLM prompt)
TABLE_DOCS: dict[str, str] = {
    "org_units": "Organisation hierarchy: DISCOM > region > zone > circle > division > subdivision (MSEDCL structure). parent_id links to the parent unit; level says which (discom|region|zone|circle|division|subdivision); names are real/placeholder names such as 'Pune Zone', users also say 'Zone 1' = the 1st zone ordered by unit_id.",
    "assets": "Every network element. asset_type in (substation, grid_source, power_transformer, busbar, circuit_breaker, isolator, feeder, "
              "distribution_transformer, switch, smart_meter, capacitor_bank, solar_pv, wind, bess, other_der). substation_id/feeder_id/"
              "parent_asset_id reference assets.asset_id (strings). org_unit_id references org_units.id. Soft-deleted rows have deleted_at set.",
    "asset_connections": "Electrical connectivity edges from_asset_id -> to_asset_id (connection_type feeds|switch|tie|busbar|lt|der; state closed|open).",
    "consumers": "Consumer master (category residential|commercial|industrial|agricultural, tariff, connected_load_kw) linked to dt_id, feeder_id, meter_id.",
    "maintenance_records": "Maintenance history per asset (kind, status planned|in_progress|completed|cancelled, cost, due_date).",
    "telemetry": "Raw time series, one row per asset_id and ts (UTC). Measurements in wide columns (p_kw, loading_pct, v_ll_kv, ...). "
                 "energy_kwh is a CUMULATIVE register: energy used in a window = MAX(energy_kwh) - MIN(energy_kwh) within the window.",
    "telemetry_latest": "Most recent telemetry row per asset (current values). last_seen_at = wall-clock time of the last message (communication check).",
    "telemetry_hourly": "Hourly rollup per asset: avg/min/max of key measurements and energy_kwh_delta (energy in that hour).",
    "telemetry_daily": "Daily rollup per asset (same columns as telemetry_hourly).",
    "alerts": "Alerts/alarms: category, severity critical|high|medium|low, state open|acknowledged|assigned|resolved|closed, asset_id, raised_at.",
    "outages": "Supply interruptions (when available).",
    "outage_affected": "Assets/consumers affected by an outage (when available).",
    "external_alarms": "Alarms received from SCADA (when available).",
    "external_events": "Events received from external systems such as switching or outage events (when available).",
}
CORE_TABLES = ("org_units", "assets", "asset_connections", "consumers", "maintenance_records", "telemetry", "telemetry_latest",
               "telemetry_hourly", "telemetry_daily", "alerts")
OPTIONAL_TABLES = ("outages", "outage_affected", "external_alarms", "external_events")

COLUMN_DOCS: dict[str, dict[str, str]] = {
    "org_units": {
        "unit_id": "Business id: R1 (region), Z1 (zone), Z1-C1 (circle), Z1-C1-D1 (division), Z1-C1-D1-S1 (sub-division)",
        "name": "Display name, e.g. 'Pune Region', 'Pune Zone', 'Baramati Zone', 'Rastapeth Urban Circle'",
        "level": "discom | region | zone | circle | division | subdivision (users say 'Zone 1' = the 1st zone by unit_id, 'Region 1', 'Circle 3' ...)",
        "parent_id": "-> org_units.id of the parent unit (zone -> region -> discom)",
    },
    "assets": {
        "asset_id": "Business id, e.g. FDR-SS01-01, DT-0042, SS03", "name": "Display name", "asset_type": "Equipment type (see table doc)",
        "org_unit_id": "-> org_units.id (usually the subdivision)", "substation_id": "asset_id of the parent substation", "feeder_id": "asset_id of the feeder",
        "voltage_kv": "Nominal voltage (kV)", "rated_kva": "Rated capacity (kVA)", "rated_a": "Rated current (A)", "status": "in_service|out_of_service|standby|proposed",
        "health_score": "0-100 health index", "lat": "Latitude", "lon": "Longitude", "deleted_at": "NULL when the asset is active",
    },
    "telemetry": {
        "ts": "Measurement time (UTC)", "p_kw": "Active power kW (import +)", "q_kvar": "Reactive power kVAr", "s_kva": "Apparent power kVA", "pf": "Power factor",
        "loading_pct": "Loading % of rating", "v_ll_kv": "Line voltage kV", "v_pu": "Voltage per unit", "i_avg_a": "Average current A", "freq_hz": "Frequency Hz",
        "energy_kwh": "Cumulative energy register kWh", "temp_c": "Oil temperature °C", "supply_ok": "FALSE when supply is lost",
        "comm_ok": "FALSE when the device reports communication failure",
    },
    "telemetry_latest": {"last_seen_at": "Wall-clock time of the last received message", "stale": "TRUE when no data for longer than the stale limit"},
    "alerts": {"category": "e.g. overloading, overvoltage, undervoltage, feeder_outage, communication_failure", "severity": "critical|high|medium|low",
               "state": "open|acknowledged|assigned|resolved|closed", "condition_active": "TRUE while the condition persists", "raised_at": "When first raised"},
    "consumers": {"category": "residential|commercial|industrial|agricultural", "connected_load_kw": "Sanctioned/connected load"},
}

JOINS = [
    "assets.substation_id = substation.asset_id (self-join, alias the second copy)",
    "assets.org_unit_id = org_units.id ; org_units.parent_id = org_units.id (walk up: subdivision > division > circle > zone > region > discom)",
    "telemetry.asset_id = assets.asset_id ; telemetry_latest.asset_id = assets.asset_id ; telemetry_hourly/daily.asset_id = assets.asset_id",
    "consumers.dt_id / feeder_id / meter_id = assets.asset_id",
    "alerts.asset_id = assets.asset_id",
    "a region/zone/circle/division filter: EXISTS an ancestor-or-self unit of assets.org_unit_id (recursive walk of org_units.parent_id) whose level and name/unit_id match",
]
# words users say for the org levels -> org_units.level value (documented for the LLM prompt and the planner)
ORG_SYNONYMS = {"region": "region", "zone": "zone", "circle": "circle", "division": "division", "sub-division": "subdivision",
                "subdivision": "subdivision", "sub division": "subdivision", "section": "subdivision"}

_SECRET = re.compile(r"(password|secret|token|api_?key|hash|credential)", re.I)
_EXCLUDED_COLS = {"geojson", "attrs", "extra", "embedding", "evidence", "mitigation", "links", "defaults", "params", "levels", "guards", "applies_to"}


@dataclass
class ColumnInfo:
    name: str
    type: str
    description: str = ""
    kind: str = "text"  # text | number | time | bool


@dataclass
class TableInfo:
    name: str
    description: str
    columns: dict[str, ColumnInfo] = field(default_factory=dict)


class Catalog:
    def __init__(self, tables: dict[str, TableInfo]):
        self.tables = tables

    def has(self, table: str) -> bool:
        return table in self.tables

    def has_col(self, table: str, col: str) -> bool:
        return table in self.tables and col in self.tables[table].columns

    def cols(self, table: str) -> list[str]:
        return list(self.tables[table].columns) if table in self.tables else []

    def sqlglot_schema(self) -> dict[str, dict[str, str]]:
        return {t: {c: ci.type for c, ci in ti.columns.items()} for t, ti in self.tables.items()}

    def describe_for_prompt(self) -> str:
        out = []
        for t, ti in self.tables.items():
            out.append(f"TABLE {t} — {ti.description}")
            for c in ti.columns.values():
                out.append(f"  - {c.name} {c.type}" + (f" — {c.description}" if c.description else ""))
        out.append("JOINS:")
        out += [f"  - {j}" for j in JOINS]
        return "\n".join(out)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tables": [
                {"name": t, "description": ti.description,
                 "columns": [{"name": c.name, "type": c.type, "description": c.description} for c in ti.columns.values()]}
                for t, ti in self.tables.items()
            ],
            "joins": JOINS,
        }


def _kind(type_str: str) -> str:
    s = type_str.lower()
    if any(k in s for k in ("int", "float", "numeric", "double", "real", "decimal")):
        return "number"
    if "time" in s or "date" in s:
        return "time"
    if "bool" in s:
        return "bool"
    return "text"


_lock = threading.Lock()
_cache: tuple[float, Catalog] | None = None
_TTL = 60.0


def build_catalog(engine: Engine) -> Catalog:
    insp = inspect(engine)
    existing = set(insp.get_table_names())
    tables: dict[str, TableInfo] = {}
    for t in (*CORE_TABLES, *OPTIONAL_TABLES):
        if t not in existing:
            continue
        ti = TableInfo(t, TABLE_DOCS.get(t, t))
        for col in insp.get_columns(t):
            name = col["name"]
            tstr = str(col["type"])
            if name in _EXCLUDED_COLS or _SECRET.search(name) or "JSON" in tstr.upper():
                continue
            ti.columns[name] = ColumnInfo(name, tstr, COLUMN_DOCS.get(t, {}).get(name, ""), _kind(tstr))
        if ti.columns:
            tables[t] = ti
    return Catalog(tables)


def get_catalog(engine: Engine, refresh: bool = False) -> Catalog:
    global _cache
    with _lock:
        if not refresh and _cache and time.monotonic() - _cache[0] < _TTL:
            return _cache[1]
    cat = build_catalog(engine)
    with _lock:
        _cache = (time.monotonic(), cat)
    return cat


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None
