"""Field-mapping & transformation engine (expression-free: no eval/format-attribute access).

A rule maps `source_field` (dotted path, e.g. "values.p_w") to `target_field` (dotted path) through one transform:

    none | rename | scale | offset | unit | default | enum | cast | trim | upper | lower | round | clamp | template

params per transform:  scale {factor}  offset {offset}  unit {conversion}  default {value}  enum {map, default?}
                       cast {to: int|float|str|bool|datetime|epoch}  round {digits}  clamp {min?, max?}
                       template {template: "{a}-{b}"}  (placeholders are top-level or dotted field names of the record)

`apply_rules(rules, record)` returns (new_record, errors). Pass-through: fields without rules are kept. `rename`
moves (removes the source); every other transform keeps the source unless target == source.
"""
from __future__ import annotations

import copy
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

UNIT_CONVERSIONS: dict[str, tuple[str, float, float]] = {
    # name: (description, factor, offset)  result = value * factor + offset
    "w_to_kw": ("W → kW", 0.001, 0.0),
    "kw_to_w": ("kW → W", 1000.0, 0.0),
    "kw_to_mw": ("kW → MW", 0.001, 0.0),
    "mw_to_kw": ("MW → kW", 1000.0, 0.0),
    "va_to_kva": ("VA → kVA", 0.001, 0.0),
    "var_to_kvar": ("VAr → kVAr", 0.001, 0.0),
    "v_to_kv": ("V → kV", 0.001, 0.0),
    "kv_to_v": ("kV → V", 1000.0, 0.0),
    "a_to_ka": ("A → kA", 0.001, 0.0),
    "ka_to_a": ("kA → A", 1000.0, 0.0),
    "wh_to_kwh": ("Wh → kWh", 0.001, 0.0),
    "mwh_to_kwh": ("MWh → kWh", 1000.0, 0.0),
    "pct_to_pu": ("% → per-unit", 0.01, 0.0),
    "pu_to_pct": ("per-unit → %", 100.0, 0.0),
    "c_to_f": ("°C → °F", 1.8, 32.0),
    "f_to_c": ("°F → °C", 1 / 1.8, -32 / 1.8),
    "k_to_c": ("K → °C", 1.0, -273.15),
    "ms_to_s": ("ms → s", 0.001, 0.0),
    "min_to_s": ("min → s", 60.0, 0.0),
}
TRANSFORMS = ("none", "rename", "scale", "offset", "unit", "default", "enum", "cast", "trim", "upper", "lower", "round", "clamp", "template")
_MISSING = object()


@dataclass
class MappingRule:
    source_field: str
    target_field: str
    transform: str = "none"
    params: dict[str, Any] = field(default_factory=dict)
    required: bool = False

    @classmethod
    def from_row(cls, r: Any) -> "MappingRule":
        return cls(r.source_field, r.target_field, r.transform or "none", dict(r.params or {}), bool(r.required))


def _get(rec: Any, path: str, default: Any = _MISSING) -> Any:
    cur = rec
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def _set(rec: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    cur = rec
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _del(rec: dict, path: str) -> None:
    parts = path.split(".")
    cur = rec
    for p in parts[:-1]:
        cur = cur.get(p) if isinstance(cur, dict) else None
        if cur is None:
            return
    if isinstance(cur, dict):
        cur.pop(parts[-1], None)


def validate_rule(transform: str, params: dict[str, Any] | None) -> str | None:
    """Return an error message when the transform/params combination is invalid."""
    p = params or {}
    if transform not in TRANSFORMS:
        return f"unknown transform '{transform}' (allowed: {', '.join(TRANSFORMS)})"
    if transform == "scale" and not isinstance(p.get("factor"), (int, float)):
        return "scale requires numeric params.factor"
    if transform == "offset" and not isinstance(p.get("offset"), (int, float)):
        return "offset requires numeric params.offset"
    if transform == "unit" and p.get("conversion") not in UNIT_CONVERSIONS:
        return f"unit requires params.conversion in {sorted(UNIT_CONVERSIONS)}"
    if transform == "default" and "value" not in p:
        return "default requires params.value"
    if transform == "enum" and not isinstance(p.get("map"), dict):
        return "enum requires params.map (object)"
    if transform == "cast" and p.get("to") not in ("int", "float", "str", "bool", "datetime", "epoch"):
        return "cast requires params.to in int|float|str|bool|datetime|epoch"
    if transform == "round" and not isinstance(p.get("digits", 0), int):
        return "round requires integer params.digits"
    if transform == "template" and not isinstance(p.get("template"), str):
        return "template requires params.template"
    return None


def _to_float(v: Any) -> float:
    if isinstance(v, bool):
        raise ValueError("boolean is not numeric")
    return float(v)


def _transform(rule: MappingRule, value: Any, rec: dict) -> Any:
    t, p = rule.transform, rule.params or {}
    if t in ("none", "rename"):
        return value
    if t == "default":
        return p["value"] if value is _MISSING or value is None or value == "" else value
    if value is _MISSING or value is None:
        return None if t != "template" else _template(p["template"], rec)
    if t == "scale":
        return _to_float(value) * float(p["factor"])
    if t == "offset":
        return _to_float(value) + float(p["offset"])
    if t == "unit":
        _, f, o = UNIT_CONVERSIONS[p["conversion"]]
        return _to_float(value) * f + o
    if t == "enum":
        m = p["map"]
        key = str(value)
        if key in m:
            return m[key]
        if value in m:
            return m[value]
        if "default" in p:
            return p["default"]
        raise ValueError(f"value {value!r} not in enum map")
    if t == "cast":
        to = p["to"]
        if to == "int":
            return int(round(_to_float(value)))
        if to == "float":
            return _to_float(value)
        if to == "str":
            return str(value)
        if to == "bool":
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "y", "on", "t")
            return bool(value)
        if to == "datetime":
            if isinstance(value, (int, float)):
                return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat().replace("+00:00", "Z")
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if to == "epoch":
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
    if t == "trim":
        return str(value).strip()
    if t == "upper":
        return str(value).upper()
    if t == "lower":
        return str(value).lower()
    if t == "round":
        return round(_to_float(value), int(p.get("digits", 0)))
    if t == "clamp":
        v = _to_float(value)
        if "min" in p and p["min"] is not None:
            v = max(v, float(p["min"]))
        if "max" in p and p["max"] is not None:
            v = min(v, float(p["max"]))
        return v
    if t == "template":
        return _template(p["template"], rec)
    raise ValueError(f"unknown transform {t}")


_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")


def _template(tpl: str, rec: dict) -> str:
    def sub(m: re.Match) -> str:
        v = _get(rec, m.group(1), "")
        return "" if v is None else str(v)

    return _PLACEHOLDER.sub(sub, tpl)


def apply_rules(rules: Iterable[MappingRule], record: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Apply rules to a deep copy of `record`. Never raises: per-rule problems are returned as error strings."""
    out = copy.deepcopy(record)
    errors: list[str] = []
    for r in rules:
        src = _get(record, r.source_field)
        if src is _MISSING and r.transform not in ("default", "template"):
            if r.required:
                errors.append(f"required source field '{r.source_field}' missing")
            continue
        try:
            val = _transform(r, src, out)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{r.source_field}→{r.target_field} [{r.transform}]: {e}")
            continue
        _set(out, r.target_field, val)
        if r.transform == "rename" and r.target_field != r.source_field:
            _del(out, r.source_field)
    return out, errors


# ---------------------------------------------------------------- rule cache (hot path)
class RuleCache:
    def __init__(self, ttl_s: float = 10.0) -> None:
        self._ttl = ttl_s
        self._lock = threading.Lock()
        self._data: dict[tuple[str, str | None], tuple[float, list[MappingRule]]] = {}

    def invalidate(self) -> None:
        with self._lock:
            self._data.clear()

    def get(self, entity: str, connector_key: str | None) -> list[MappingRule]:
        key = (entity, connector_key)
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit and now - hit[0] < self._ttl:
                return hit[1]
        from sqlalchemy import or_, select

        from app.core.db import session_scope
        from app.modules.integration.models import IntegrationMapping as M

        try:
            with session_scope() as db:
                q = select(M).where(M.entity == entity, M.enabled.is_(True))
                q = q.where(or_(M.connector_key.is_(None), M.connector_key == connector_key)) if connector_key else q.where(M.connector_key.is_(None))
                rules = [MappingRule.from_row(r) for r in db.scalars(q.order_by(M.position, M.id))]
        except Exception:  # noqa: BLE001 — DB hiccup must not stop ingestion
            rules = []
        with self._lock:
            self._data[key] = (now, rules)
        return rules


rule_cache = RuleCache()
