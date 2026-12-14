"""Deterministic SQL generation from a `QueryState`.

Every builder returns `Built(sql, title, chart-hints, tables, …)`. The SQL is plain PostgreSQL meant to be READ by the user:
explicit aliases, no tricks. It is ALWAYS passed through `validator.validate` before execution (same as LLM output).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from .catalog import Catalog
from .semantic import ENTITIES, METRICS, Metric
from .state import QueryState
from .timeparse import Window, resolve, shift_window, sql_ts

ORG_CTE = (
    "unit_anc AS (SELECT id, id AS anc_id, unit_id AS anc_unit_id, level AS anc_level, name AS anc_name FROM org_units "
    "UNION ALL SELECT o.id, ua.anc_id, ua.anc_unit_id, ua.anc_level, ua.anc_name FROM org_units o JOIN unit_anc ua ON o.parent_id = ua.id)"
)
_SAFE = re.compile(r"^[A-Za-z0-9_.\- /]+$")


class PlanError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None, options: list[str] | None = None):
        super().__init__(message)
        self.code, self.message, self.hint, self.options = code, message, hint, options or []


@dataclass
class PlanCtx:
    anchor: datetime  # data clock (UTC)
    tz: str
    catalog: Catalog
    rollup_hourly: bool = False
    event_source: dict[str, Any] | None = None  # resolved outage/event source (see resolve_event_source)


@dataclass
class Built:
    sql: str
    title: str
    chart: dict[str, Any]
    tables: list[str]
    kind: str
    data_class: str = "measured"
    notes: list[str] = field(default_factory=list)
    labels: dict[str, tuple[str, str]] = field(default_factory=dict)  # column -> (label, unit)
    window: Window | None = None
    id_column: str | None = "asset_id"
    suggestions: list[str] = field(default_factory=list)


def lit(v: Any) -> str:
    if isinstance(v, (int, float)):
        return repr(float(v)) if isinstance(v, float) else str(int(v))
    s = str(v)
    if not _SAFE.match(s):
        raise PlanError("bad_value", f"Unsupported characters in '{s[:30]}'")
    return "'" + s.replace("'", "''") + "'"


def in_list(vals: list[Any]) -> str:
    return ", ".join(lit(v) for v in vals)


def rnd(expr: str, d: int) -> str:
    return f"ROUND(CAST({expr} AS DECIMAL), {d})"


class QB:
    """Tiny SELECT composer (keeps generated SQL tidy and readable)."""

    def __init__(self) -> None:
        self.ctes: list[str] = []
        self.select: list[str] = []
        self.frm: list[str] = []
        self.where: list[str] = []
        self.group: list[str] = []
        self.having: list[str] = []
        self.order: list[str] = []
        self.limit: int | None = None

    def body(self) -> str:
        """SELECT ... without the WITH prefix (so it can be embedded as a CTE)."""
        out = ["SELECT " + ",\n       ".join(self.select)]
        out.append("\n".join(self.frm))
        if self.where:
            out.append("WHERE " + "\n  AND ".join(self.where))
        if self.group:
            out.append("GROUP BY " + ", ".join(self.group))
        if self.having:
            out.append("HAVING " + " AND ".join(self.having))
        if self.order:
            out.append("ORDER BY " + ", ".join(self.order))
        if self.limit:
            out.append(f"LIMIT {int(self.limit)}")
        return "\n".join(out)

    def sql(self) -> str:
        return with_ctes(self.ctes, self.body())


def with_ctes(ctes: list[str], tail: str) -> str:
    if not ctes:
        return tail
    rec = "RECURSIVE " if any(c.startswith("unit_anc") for c in ctes) else ""
    return "WITH " + rec + ",\n     ".join(ctes) + "\n" + tail


# ---------------------------------------------------------------------------------------------- shared pieces
def local_expr(col: str, tz: str, anchor: datetime) -> str:
    """Naive local timestamp of a timestamptz column. Uses a fixed offset computed in Python (no dependency on the DB's tz database,
    which some embedded/minimal PostgreSQL builds lack). Fixed offsets are exact for zones without DST (e.g. Asia/Kolkata)."""
    from zoneinfo import ZoneInfo

    off = anchor.astimezone(ZoneInfo(tz)).utcoffset()
    total = int(off.total_seconds()) if off else 0
    sign = "+" if total >= 0 else "-"
    h, m = divmod(abs(total) // 60, 60)
    return f"(CAST({col} AS TIMESTAMP) {sign} INTERVAL '{h} hours {m} minutes')"


def types_pred(alias: str, types: tuple[str, ...]) -> str:
    if len(types) == 1:
        return f"{alias}.asset_type = {lit(types[0])}"
    return f"{alias}.asset_type IN ({in_list(list(types))})"


def assets_from(qb: QB, entity: str, with_zone: bool, alias: str = "a") -> None:
    """FROM assets a  LEFT JOIN assets s (parent substation)  [LEFT JOIN unit_anc z (zone)]."""
    qb.frm.append(f"FROM assets {alias}")
    qb.frm.append(f"LEFT JOIN assets s ON s.asset_id = {alias}.substation_id AND s.asset_type = 'substation' AND {alias}.asset_type <> 'substation'")
    if with_zone:
        if ORG_CTE not in qb.ctes:
            qb.ctes.insert(0, ORG_CTE)
        qb.frm.append(f"LEFT JOIN unit_anc z ON z.id = COALESCE({alias}.org_unit_id, s.org_unit_id) AND z.anc_level = 'zone'")


def asset_filters(qb: QB, st: QueryState, types: tuple[str, ...], alias: str = "a", org_expr: str | None = None,
                  substation_col: str | None = None, ids_ok: bool = True) -> None:
    """Common WHERE predicates from the state's filters."""
    if types:
        qb.where.append(types_pred(alias, types))
    qb.where.append(f"{alias}.deleted_at IS NULL")
    org_expr = org_expr or f"COALESCE({alias}.org_unit_id, s.org_unit_id)"
    for f in st.filters:
        fld = f.get("field")
        if fld == "org":
            if ORG_CTE not in qb.ctes:
                qb.ctes.insert(0, ORG_CTE)
            qb.where.append(f"EXISTS (SELECT 1 FROM unit_anc ua WHERE ua.id = {org_expr} AND ua.anc_unit_id = {lit(f['value'])})")
        elif fld == "substation":
            vals = f["value"] if isinstance(f["value"], list) else [f["value"]]
            col = substation_col or (f"{alias}.asset_id" if types == ("substation",) else f"{alias}.substation_id")
            qb.where.append(f"{col} IN ({in_list(vals)})")
        elif fld == "feeder":
            vals = f["value"] if isinstance(f["value"], list) else [f["value"]]
            col = f"{alias}.asset_id" if types == ("feeder",) else f"{alias}.feeder_id"
            qb.where.append(f"{col} IN ({in_list(vals)})")
        elif fld == "status":
            qb.where.append(f"{alias}.status = {lit(f['value'])}")
    if ids_ok and st.ids:
        qb.where.append(f"{alias}.asset_id IN ({in_list(st.ids[:500])})")


def _op(op: str) -> str:
    return {">": ">", ">=": ">=", "<": "<", "<=": "<=", "=": "="}.get(op, ">")


def threshold_value(st: QueryState) -> tuple[str, float] | None:
    if st.threshold and st.threshold.get("op") == "outside":
        return None
    return (_op(st.threshold["op"]), float(st.threshold["value"])) if st.threshold else None


def band_pred(st: QueryState, expr: str) -> str | None:
    """'outside the normal band' predicate (limits come from app_settings so they stay configurable)."""
    if not (st.threshold and st.threshold.get("op") == "outside"):
        return None
    from app.core import settings_service as ss

    lo = float(ss.get_setting("threshold.voltage.normal_low", st.threshold.get("lo", 0.95)))
    hi = float(ss.get_setting("threshold.voltage.normal_high", st.threshold.get("hi", 1.05)))
    return f"({expr} < {lo} OR {expr} > {hi})"


@dataclass
class Src:
    join: str
    time_pred: Callable[[Window], str] | None
    expr: str
    tables: list[str]
    alias: str
    via_rollup: bool = False


def value_source(m: Metric, agg: str, win: Window | None, ctx: PlanCtx) -> Src:
    """How to compute `agg` of metric `m` over `win` (raw telemetry, or hourly rollup for long windows)."""
    if agg == "latest" or win is None:
        return Src("JOIN telemetry_latest tl ON tl.asset_id = a.asset_id", None, f"tl.{m.col}", ["telemetry_latest"], "tl")
    span_h = (win.end - win.start).total_seconds() / 3600
    use_roll = ctx.rollup_hourly and span_h > 72
    if use_roll:
        e = None
        if agg == "delta" and m.cumulative:
            e = "SUM(r.energy_kwh_delta)"
        elif agg == "avg" and m.roll_avg:
            e = f"AVG(r.{m.roll_avg})"
        elif agg == "max" and (m.roll_max or m.roll_avg):
            e = f"MAX(r.{m.roll_max or m.roll_avg})"
        elif agg == "min" and (m.roll_min or m.roll_avg):
            e = f"MIN(r.{m.roll_min or m.roll_avg})"
        elif agg == "sum" and m.roll_avg:
            e = f"SUM(r.{m.roll_avg})"
        if e and m.key == "v_ll_kv":  # kV is not rolled up; derive from per-unit and nominal
            e = None
        if e:
            return Src("JOIN telemetry_hourly r ON r.asset_id = a.asset_id",
                       lambda w: f"r.bucket >= {sql_ts(w.start)} AND r.bucket < {sql_ts(w.end)}", e, ["telemetry_hourly"], "r", True)
    col = f"t.{m.col}"
    e = {"avg": f"AVG({col})", "max": f"MAX({col})", "min": f"MIN({col})", "sum": f"SUM({col})",
         "delta": f"MAX({col}) - MIN({col})", "count": f"COUNT({col})"}[agg if agg in ("avg", "max", "min", "sum", "delta", "count") else "avg"]
    return Src("JOIN telemetry t ON t.asset_id = a.asset_id",
               lambda w: f"t.ts >= {sql_ts(w.start)} AND t.ts < {sql_ts(w.end)}", e, ["telemetry"], "t")


def _agg_label(agg: str) -> str:
    return {"avg": "Average", "max": "Maximum", "min": "Minimum", "sum": "Total", "delta": "", "latest": "Current", "count": "Count"}.get(agg, agg)


def value_alias(m: Metric, agg: str) -> str:
    return m.key if agg == "latest" else (m.key if agg == "delta" else f"{agg}_{m.key}")


def _window(st: QueryState, ctx: PlanCtx, default: dict[str, Any]) -> Window:
    spec = st.time if st.time and st.time.get("kind") not in (None, "latest") else default
    w = resolve(spec, ctx.anchor, ctx.tz)
    assert w is not None
    return w


# ---------------------------------------------------------------------------------------------- RANK / LIST
def build_rank(st: QueryState, ctx: PlanCtx) -> Built:
    m = METRICS[st.metric or "loading_pct"]
    ent = ENTITIES[st.entity]
    types = ent.types
    multi = len(types) > 1
    n = st.limit or (10 if st.intent == "rank" else 200)
    agg = st.agg if st.agg in ("latest", "avg", "max", "min", "sum", "delta") else "latest"
    if m.cumulative and agg not in ("delta", "latest"):
        agg = "delta"
    if m.cumulative and agg == "latest":
        agg = "delta"
        st.defaulted.append("window")
    win = _window(st, ctx, {"kind": "last_n", "n": 24, "unit": "hours"}) if agg != "latest" else None
    src = value_source(m, agg, win, ctx)
    alias = value_alias(m, agg)
    qb = QB()
    assets_from(qb, st.entity, with_zone=True)
    qb.select = ["a.asset_id AS asset_id", "a.name AS name"]
    if multi:
        qb.select.append("a.asset_type AS asset_type")
    if st.entity != "substation":
        qb.select.append("s.name AS substation")
    qb.select.append("z.anc_name AS zone")
    qb.frm.append(src.join)
    asset_filters(qb, st, types)
    thr = threshold_value(st)
    labels = {alias: (f"{_agg_label(agg)} {m.label}".strip(), m.unit)}
    tables = ["assets", *src.tables]
    notes: list[str] = []
    if agg == "latest":
        v = f"tl.{m.col}"
        qb.select.append(f"{rnd(v, m.decimals)} AS {alias}")
        qb.select.append("tl.ts AS measured_at")
        qb.where.append(f"{v} IS NOT NULL")
        if thr:
            qb.where.append(f"{v} {thr[0]} {lit(thr[1])}")
        bp = band_pred(st, v)
        if bp:
            qb.where.append(bp)
        qb.order.append(f"{v} {'ASC' if st.order == 'asc' else 'DESC'}")
        asof = "latest telemetry"
    else:
        assert win is not None and src.time_pred
        qb.where.append(src.time_pred(win))
        raw_col = f"{src.alias}.{m.col}" if not src.via_rollup else None
        if raw_col:
            qb.where.append(f"{raw_col} IS NOT NULL")
        gb = ["a.asset_id", "a.name"] + (["a.asset_type"] if multi else []) + (["s.name"] if st.entity != "substation" else []) + ["z.anc_name"]
        qb.group = gb
        qb.select.append(f"{rnd(src.expr, m.decimals)} AS {alias}")
        qb.select.append("COUNT(*) AS samples")
        if thr:
            qb.having.append(f"{src.expr} {thr[0]} {lit(thr[1])}")
        qb.order.append(f"{src.expr} {'ASC' if st.order == 'asc' else 'DESC'}")
        asof = win.label
    qb.order.append("a.asset_id")
    qb.limit = n
    if band_pred(st, "x"):
        notes.append("Voltage violation = outside the configured normal band (threshold.voltage.normal_low / normal_high).")
    ord_word = "Lowest" if st.order == "asc" else "Top"
    what = f"{ord_word} {n} {ent.label}" if n != 1 else f"{'Lowest' if st.order == 'asc' else 'Highest'} {ent.label[:-1] if ent.label.endswith('s') else ent.label}"
    title = f"{what} by {labels[alias][0].lower()} ({asof})" if st.intent == "rank" else f"{ent.label.capitalize()} — {labels[alias][0].lower()} ({asof})"
    if thr:
        title += f", {m.label.lower()} {thr[0]} {thr[1]:g}{m.unit}"
    if src.via_rollup:
        notes.append("Long window: used hourly rollups (telemetry_hourly).")
    return Built(qb.sql(), title, {"type": "bar", "x": "name", "y": [alias], "y_label": f"{labels[alias][0]} ({m.unit})".replace(" ()", "")},
                 tables, "rank", notes=notes, labels=labels, window=win)


def build_substation_transformer_loading(st: QueryState, ctx: PlanCtx) -> Built:
    """Substations having at least one power transformer above a loading threshold."""
    thr = threshold_value(st) or (">", 80.0)
    qb = QB()
    qb.frm.append("FROM assets s")
    qb.frm.append("JOIN assets p ON p.substation_id = s.asset_id AND p.asset_type = 'power_transformer' AND p.deleted_at IS NULL")
    qb.frm.append("JOIN telemetry_latest tl ON tl.asset_id = p.asset_id")
    qb.ctes.insert(0, ORG_CTE)
    qb.frm.append("LEFT JOIN unit_anc z ON z.id = s.org_unit_id AND z.anc_level = 'zone'")
    qb.select = ["s.asset_id AS asset_id", "s.name AS name", "z.anc_name AS zone", "COUNT(*) AS transformers_over_limit",
                 f"{rnd('MAX(tl.loading_pct)', 1)} AS max_transformer_loading_pct", "MAX(tl.ts) AS measured_at"]
    qb.where.append("s.asset_type = 'substation'")
    qb.where.append("s.deleted_at IS NULL")
    qb.where.append(f"tl.loading_pct {thr[0]} {lit(thr[1])}")
    for f in st.filters:
        if f.get("field") == "org":
            qb.where.append(f"EXISTS (SELECT 1 FROM unit_anc ua WHERE ua.id = s.org_unit_id AND ua.anc_unit_id = {lit(f['value'])})")
        elif f.get("field") == "substation":
            vals = f["value"] if isinstance(f["value"], list) else [f["value"]]
            qb.where.append(f"s.asset_id IN ({in_list(vals)})")
    qb.group = ["s.asset_id", "s.name", "z.anc_name"]
    qb.order = ["MAX(tl.loading_pct) DESC", "s.asset_id"]
    qb.limit = st.limit or 100
    return Built(qb.sql(), f"Substations with power-transformer loading {thr[0]} {thr[1]:g}% (latest telemetry)",
                 {"type": "bar", "x": "name", "y": ["max_transformer_loading_pct"], "y_label": "Max transformer loading (%)"},
                 ["assets", "telemetry_latest"], "rank",
                 labels={"max_transformer_loading_pct": ("Max transformer loading", "%"), "transformers_over_limit": ("Transformers over limit", "")})


# ---------------------------------------------------------------------------------------------- PROFILE / TREND
def build_profile(st: QueryState, ctx: PlanCtx, n_assets: int | None = None) -> Built:
    m = METRICS[st.metric or "p_kw"]
    ent = ENTITIES[st.entity if st.entity in ENTITIES else "substation"]
    types = ent.types or ("substation",)
    win = _window(st, ctx, {"kind": "last_n", "n": 24, "unit": "hours"})
    span_h = (win.end - win.start).total_seconds() / 3600
    gb = st.group_by or ("day" if span_h > 72 else "hour")
    tz = ctx.tz
    use_roll = ctx.rollup_hourly and span_h > 72 and (m.roll_avg is not None)
    if gb == "hour_of_day":
        bucket = f"EXTRACT(hour FROM {local_expr('r.bucket' if use_roll else 't.ts', tz, ctx.anchor)})"
        blabel = "hour_of_day"
    else:
        unit = "day" if gb == "day" else "hour"
        bucket = f"date_trunc({lit(unit)}, {local_expr('r.bucket' if use_roll else 't.ts', tz, ctx.anchor)})"
        blabel = f"{unit}_local"
    val = f"r.{m.roll_avg}" if use_roll else f"t.{m.col}"
    tsp = f"r.bucket >= {sql_ts(win.start)} AND r.bucket < {sql_ts(win.end)}" if use_roll else f"t.ts >= {sql_ts(win.start)} AND t.ts < {sql_ts(win.end)}"
    join = "JOIN telemetry_hourly r ON r.asset_id = a.asset_id" if use_roll else "JOIN telemetry t ON t.asset_id = a.asset_id"
    total = n_assets is not None and n_assets > 12 and not st.ids and not any(f.get("field") in ("substation", "feeder") for f in st.filters)
    qb = QB()
    assets_from(qb, st.entity, with_zone=False)
    qb.frm.append(join)
    asset_filters(qb, st, types)
    qb.where.append(tsp)
    qb.where.append(f"{val} IS NOT NULL")
    alias = f"avg_{m.key}"
    labels = {alias: (f"Average {m.label}", m.unit)}
    notes: list[str] = []
    if total:
        inner = QB()
        inner.ctes, inner.frm, inner.where = qb.ctes, qb.frm, qb.where
        inner.select = [f"{bucket} AS bucket", "a.asset_id AS asset_id", f"AVG({val}) AS v"]
        inner.group = ["1", "2"]
        agg_fn = "SUM" if m.key in ("p_kw", "q_kvar", "i_avg_a") else "AVG"
        alias = f"{'total' if agg_fn == 'SUM' else 'avg'}_{m.key}"
        tail = (f"SELECT bucket AS {blabel}, {lit('All ' + ent.label)} AS name, {rnd(f'{agg_fn}(v)', m.decimals)} AS {alias}\n"
                f"FROM per_asset\nGROUP BY bucket\nORDER BY bucket")
        sql = with_ctes(list(inner.ctes) + [f"per_asset AS (\n{inner.body()}\n)"], tail)
        labels = {alias: (f"{'Total' if agg_fn == 'SUM' else 'Average'} {m.label}", m.unit)}
        notes.append(f"More than 12 {ent.label} match, so the profile shows the {'sum' if agg_fn == 'SUM' else 'average'} across all of them. Name one to see it individually.")
        series = None
    else:
        qb.select = [f"{bucket} AS {blabel}", "a.name AS name", f"{rnd(f'AVG({val})', m.decimals)} AS {alias}"]
        qb.group = ["1", "2"]
        qb.order = ["1", "2"]
        qb.limit = 2000
        sql = qb.sql()
        series = "name"
    title = f"{m.label} profile of {ent.label} — {'hourly' if gb in ('hour', 'hour_of_day') else 'daily'} ({win.label}, {tz})"
    return Built(sql, title, {"type": "line", "x": blabel, "y": [alias], "series": series, "time_axis": gb != "hour_of_day", "y_label": f"{labels[alias][0]} ({m.unit})"},
                 ["assets", "telemetry_hourly" if use_roll else "telemetry"], "profile", notes=notes, labels=labels, window=win, id_column=None)


# ---------------------------------------------------------------------------------------------- COMPARE
_SHIFT_INTERVAL = {"yesterday": "1 day", "last_week": "7 days", "last_month": "30 days", "previous_period": "1 day"}
_SHIFT_LABEL = {"yesterday": "yesterday", "last_week": "last week", "last_month": "last month", "previous_period": "previous period"}


def build_compare(st: QueryState, ctx: PlanCtx) -> Built:
    m = METRICS[st.metric or "loading_pct"]
    kind = (st.compare or {}).get("kind", "yesterday")
    if st.entity == "network" and m.cumulative:
        return build_energy_periods(st, ctx)
    if st.agg == "latest" and not m.cumulative:
        return _compare_latest(st, ctx, m, kind)
    return _compare_window(st, ctx, m, kind)


def _compare_latest(st: QueryState, ctx: PlanCtx, m: Metric, kind: str) -> Built:
    ent = ENTITIES[st.entity]
    types = ent.types
    iv = _SHIFT_INTERVAL.get(kind, "1 day")
    lab = _SHIFT_LABEL.get(kind, kind)
    qb = QB()
    assets_from(qb, st.entity, with_zone=True)
    qb.frm.append("JOIN telemetry_latest tl ON tl.asset_id = a.asset_id")
    qb.select = ["a.asset_id AS asset_id", "a.name AS name"] + (["s.name AS substation"] if st.entity != "substation" else []) + \
                ["z.anc_name AS zone", f"tl.{m.col} AS cur_v", "tl.ts AS cur_ts"]
    asset_filters(qb, st, types)
    qb.where.append(f"tl.{m.col} IS NOT NULL")
    thr = threshold_value(st)
    if thr:
        qb.where.append(f"tl.{m.col} {thr[0]} {lit(thr[1])}")
    qb.order = [f"tl.{m.col} {'ASC' if st.order == 'asc' else 'DESC'}", "a.asset_id"]
    qb.limit = None if st.ids else (st.limit or 10)
    prev = (f"prev AS (\n  SELECT DISTINCT ON (t.asset_id) t.asset_id AS asset_id, t.{m.col} AS prev_v, t.ts AS prev_ts\n  FROM telemetry t\n"
            f"  JOIN cur c ON c.asset_id = t.asset_id\n"
            f"  WHERE t.{m.col} IS NOT NULL\n    AND t.ts BETWEEN c.cur_ts - INTERVAL '{iv}' - INTERVAL '45 minutes' AND c.cur_ts - INTERVAL '{iv}' + INTERVAL '45 minutes'\n"
            f"  ORDER BY t.asset_id, ABS(EXTRACT(EPOCH FROM (t.ts - (c.cur_ts - INTERVAL '{iv}'))))\n)")
    now_a, prev_a, chg_a = f"{m.key}_now", f"{m.key}_{lab.replace(' ', '_')}", "change"
    tail = ("SELECT c.asset_id AS asset_id, c.name AS name" + (", c.substation AS substation" if st.entity != "substation" else "") + ", c.zone AS zone,\n"
            f"       {rnd('c.cur_v', m.decimals)} AS {now_a},\n       {rnd('p.prev_v', m.decimals)} AS {prev_a},\n"
            f"       {rnd('c.cur_v - p.prev_v', m.decimals)} AS {chg_a}\n"
            "FROM cur c\nLEFT JOIN prev p ON p.asset_id = c.asset_id\nORDER BY c.cur_v " + ("ASC" if st.order == "asc" else "DESC") + ", c.asset_id")
    sql = with_ctes(list(qb.ctes) + [f"cur AS (\n{qb.body()}\n)", prev], tail)
    labels = {now_a: (f"{m.label} now", m.unit), prev_a: (f"{m.label} {lab} (same time)", m.unit), chg_a: ("Change", m.unit)}
    return Built(sql, f"{ent.label.capitalize()} — {m.label.lower()} now vs {lab} (same time of day)",
                 {"type": "bar", "x": "name", "y": [now_a, prev_a], "y_label": f"{m.label} ({m.unit})".replace(" ()", ""), "grouped": True},
                 ["assets", "telemetry_latest", "telemetry"], "compare", labels=labels,
                 notes=[f"'{lab}' is the telemetry sample closest to the same time of day ({iv} earlier, +/-45 min)."])


def _compare_window(st: QueryState, ctx: PlanCtx, m: Metric, kind: str) -> Built:
    ent = ENTITIES[st.entity]
    types = ent.types
    agg = "delta" if m.cumulative else (st.agg if st.agg != "latest" else "avg")
    w1 = _window(st, ctx, {"kind": "today"})
    w0 = shift_window(w1, kind, ctx.tz)
    src = value_source(m, agg, w1, ctx)
    src0 = value_source(m, agg, w0, ctx)
    qb = QB()
    assets_from(qb, st.entity, with_zone=True)
    qb.frm.append(src.join)
    qb.select = ["a.asset_id AS asset_id", "a.name AS name"] + (["s.name AS substation"] if st.entity != "substation" else []) + ["z.anc_name AS zone", f"{src.expr} AS v"]
    asset_filters(qb, st, types)
    qb.where.append(src.time_pred(w1))  # type: ignore[misc]
    qb.group = ["a.asset_id", "a.name"] + (["s.name"] if st.entity != "substation" else []) + ["z.anc_name"]
    qb.order = [f"{src.expr} {'ASC' if st.order == 'asc' else 'DESC'}"]
    qb.limit = None if st.ids else (st.limit or 10)
    prev = (f"prev AS (\n  SELECT a.asset_id AS asset_id, {src0.expr} AS v\n  FROM assets a\n  {src0.join}\n"
            f"  WHERE a.asset_id IN (SELECT asset_id FROM cur)\n    AND {src0.time_pred(w0)}\n  GROUP BY a.asset_id\n)")  # type: ignore[misc]
    lab = _SHIFT_LABEL.get(kind, kind)
    now_a, prev_a = f"{m.key}_current", f"{m.key}_{lab.replace(' ', '_')}"
    tail = ("SELECT c.asset_id AS asset_id, c.name AS name" + (", c.substation AS substation" if st.entity != "substation" else "") + ", c.zone AS zone,\n"
            f"       {rnd('c.v', m.decimals)} AS {now_a},\n       {rnd('p.v', m.decimals)} AS {prev_a},\n"
            f"       {rnd('100 * (c.v - p.v) / NULLIF(p.v, 0)', 1)} AS change_pct\n"
            "FROM cur c\nLEFT JOIN prev p ON p.asset_id = c.asset_id\nORDER BY c.v " + ("ASC" if st.order == "asc" else "DESC") + ", c.asset_id")
    sql = with_ctes(list(qb.ctes) + [f"cur AS (\n{qb.body()}\n)", prev], tail)
    labels = {now_a: (f"{m.label} ({w1.label})", m.unit), prev_a: (f"{m.label} ({w0.label})", m.unit), "change_pct": ("Change", "%")}
    return Built(sql, f"{ent.label.capitalize()} — {m.label.lower()}: {w1.label} vs {w0.label}",
                 {"type": "bar", "x": "name", "y": [now_a, prev_a], "y_label": f"{m.label} ({m.unit})", "grouped": True},
                 ["assets", *src.tables], "compare", labels=labels, window=w1)


def build_energy_periods(st: QueryState, ctx: PlanCtx) -> Built:
    """Network energy: today so far vs yesterday (same elapsed period and full day) — feeders only, so nothing is double counted."""
    tz = ctx.tz
    w_today = resolve({"kind": "today"}, ctx.anchor, tz)
    w_y = resolve({"kind": "yesterday"}, ctx.anchor, tz)
    assert w_today and w_y
    elapsed = w_today.end - w_today.start
    y_same_end = w_y.start + elapsed
    t0, t1, y0, y1, y2 = sql_ts(w_today.start), sql_ts(w_today.end), sql_ts(w_y.start), sql_ts(y_same_end), sql_ts(w_y.end)
    zone_cte = ""
    where_org = ""
    for f in st.filters:
        if f.get("field") == "org":
            zone_cte = "RECURSIVE " + ORG_CTE + ",\n     "
            where_org = (f"\n    AND EXISTS (SELECT 1 FROM unit_anc ua WHERE ua.id = COALESCE(a.org_unit_id, s.org_unit_id) AND ua.anc_unit_id = {lit(f['value'])})")
    sql = (
        f"WITH {zone_cte}per_feeder AS (\n"
        f"  SELECT t.asset_id AS asset_id,\n"
        f"         MAX(t.energy_kwh) FILTER (WHERE t.ts >= {t0} AND t.ts < {t1}) - MIN(t.energy_kwh) FILTER (WHERE t.ts >= {t0} AND t.ts < {t1}) AS today_kwh,\n"
        f"         MAX(t.energy_kwh) FILTER (WHERE t.ts >= {y0} AND t.ts < {y1}) - MIN(t.energy_kwh) FILTER (WHERE t.ts >= {y0} AND t.ts < {y1}) AS yday_same_kwh,\n"
        f"         MAX(t.energy_kwh) FILTER (WHERE t.ts >= {y0} AND t.ts < {y2}) - MIN(t.energy_kwh) FILTER (WHERE t.ts >= {y0} AND t.ts < {y2}) AS yday_full_kwh\n"
        f"  FROM telemetry t\n  JOIN assets a ON a.asset_id = t.asset_id\n  LEFT JOIN assets s ON s.asset_id = a.substation_id AND s.asset_type = 'substation'\n"
        f"  WHERE a.asset_type = 'feeder' AND a.deleted_at IS NULL AND t.energy_kwh IS NOT NULL AND t.ts >= {y0} AND t.ts < {t1}{where_org}\n"
        f"  GROUP BY t.asset_id\n)\n"
        f"SELECT 'Today (so far)' AS period, {rnd('SUM(today_kwh)', 0)} AS energy_kwh FROM per_feeder\n"
        f"UNION ALL SELECT 'Yesterday (same period)', {rnd('SUM(yday_same_kwh)', 0)} FROM per_feeder\n"
        f"UNION ALL SELECT 'Yesterday (full day)', {rnd('SUM(yday_full_kwh)', 0)} FROM per_feeder"
    )
    return Built(sql, "Energy consumption: today so far vs yesterday (all feeders)",
                 {"type": "bar", "x": "period", "y": ["energy_kwh"], "y_label": "Energy (kWh)"}, ["telemetry", "assets"], "compare",
                 labels={"energy_kwh": ("Energy", "kWh")}, window=w_today, id_column=None,
                 notes=["Energy is the change of the cumulative kWh register over the window, summed over all 11 kV feeders (no double counting).",
                        "'Same period' compares like with like (midnight to now vs yesterday midnight to the same time)."])


# ---------------------------------------------------------------------------------------------- EVENTS (outages)
def resolve_event_source(cat: Catalog, entity: str = "distribution_transformer") -> dict[str, Any] | None:
    """Pick the best available source of outage events.
    DT/meter level: outage_affected (+outages for time)  >  outages  >  alerts.      Feeder/substation level: outages (root/feeder id)  >  alerts."""
    def pick(table: str, cands: tuple[str, ...]) -> str | None:
        return next((c for c in cands if cat.has_col(table, c)), None)

    if entity in ("feeder", "substation", "power_transformer") and cat.has("outages"):
        col = {"feeder": ("feeder_id", "root_asset_id"), "substation": ("substation_id",), "power_transformer": ("root_asset_id",)}[entity]
        a = pick("outages", col)
        ts = pick("outages", ("started_at", "start_time", "start_ts", "start", "raised_at", "ts"))
        if a and ts:
            return {"kind": "outages", "sql_from": "outages ev", "asset": f"ev.{a}", "ts": f"ev.{ts}", "where": [], "label": "outage records (outages)", "tables": ["outages"]}
    if cat.has("outage_affected") and cat.has("outages"):
        a = pick("outage_affected", ("asset_id", "dt_id"))
        k = pick("outage_affected", ("outage_id",))
        ts = pick("outages", ("started_at", "start_time", "start_ts", "start", "raised_at", "ts"))
        oid = pick("outages", ("id", "outage_id"))
        if a and k and ts and oid:
            return {"kind": "outage_affected", "sql_from": f"outage_affected ev JOIN outages o ON o.{oid} = ev.{k}", "asset": f"ev.{a}", "ts": f"o.{ts}",
                    "where": [], "label": "outage records (outage_affected)", "tables": ["outage_affected", "outages"]}
    if cat.has("outages"):
        a = pick("outages", ("asset_id", "dt_id", "feeder_id"))
        ts = pick("outages", ("started_at", "start_time", "start_ts", "start", "raised_at", "ts"))
        if a and ts:
            return {"kind": "outages", "sql_from": "outages ev", "asset": f"ev.{a}", "ts": f"ev.{ts}", "where": [], "label": "outage records", "tables": ["outages"]}
    if cat.has("alerts"):
        return {"kind": "alerts", "sql_from": "alerts ev", "asset": "ev.asset_id", "ts": "ev.raised_at",
                "where": ["(ev.category ILIKE '%outage%' OR ev.category ILIKE '%supply%' OR ev.category ILIKE '%failure%')"],
                "label": "outage/supply-loss alerts (no outage table available)", "tables": ["alerts"]}
    return None


def build_count_events(st: QueryState, ctx: PlanCtx) -> Built:
    ent = ENTITIES[st.entity if st.entity in ENTITIES and ENTITIES[st.entity].types else "distribution_transformer"]
    src = resolve_event_source(ctx.catalog, ent.key)
    if not src:
        raise PlanError("no_source", "There is no outage or alert data to count yet.")
    types = ent.types
    win = _window(st, ctx, {"kind": "this_month"})
    qb = QB()
    qb.frm.append(f"FROM {src['sql_from']}")
    qb.frm.append(f"JOIN assets a ON a.asset_id = {src['asset']}")
    qb.frm.append("LEFT JOIN assets s ON s.asset_id = a.substation_id AND s.asset_type = 'substation' AND a.asset_type <> 'substation'")
    qb.ctes.insert(0, ORG_CTE)
    qb.frm.append("LEFT JOIN unit_anc z ON z.id = COALESCE(a.org_unit_id, s.org_unit_id) AND z.anc_level = 'zone'")
    qb.select = ["a.asset_id AS asset_id", "a.name AS name", "s.name AS substation", "z.anc_name AS zone", "COUNT(*) AS outages", f"MAX({src['ts']}) AS last_outage"]
    asset_filters(qb, st, types)
    qb.where += src["where"]
    qb.where.append(f"{src['ts']} >= {sql_ts(win.start)} AND {src['ts']} < {sql_ts(win.end)}")
    qb.group = ["a.asset_id", "a.name", "s.name", "z.anc_name"]
    if st.min_count is not None:
        qb.having.append(f"COUNT(*) > {int(st.min_count)}")
    qb.order = ["COUNT(*) DESC", "a.asset_id"]
    qb.limit = st.limit or 100
    title = f"{ent.label.capitalize()} with" + (f" more than {st.min_count}" if st.min_count is not None else "") + f" outages ({win.label})"
    return Built(qb.sql(), title, {"type": "bar", "x": "name", "y": ["outages"], "y_label": "Outages"}, ["assets", *src["tables"]], "count_events",
                 labels={"outages": ("Outages", "")}, window=win, notes=[f"Source: {src['label']}."])


# ---------------------------------------------------------------------------------------------- CONSUMERS WITHOUT SUPPLY
def build_affected_consumers(st: QueryState, ctx: PlanCtx) -> Built:
    """"How many consumers lost supply?": consumers behind transformers that are de-energised in an outage (still active, not restored)
    or - when a period is given - in outages that started in that period. Source: outages + outage_affected (consumers per transformer)."""
    if not (ctx.catalog.has("outages") and ctx.catalog.has("outage_affected")):
        raise PlanError("no_source", "There is no outage data to count consumers from yet.")
    timed = bool(st.time and st.time.get("kind") not in (None, "latest"))
    win = _window(st, ctx, {"kind": "today"}) if timed else None
    qb = QB()
    # nested outages overlap (a feeder outage and the DT outages inside it list the same transformers): each transformer is counted once,
    # under the earliest outage that took it out, so the total is the number of distinct consumers affected
    inner_where = ("ox.state IN ('active', 'partially_restored') AND x.restored_at IS NULL" if win is None
                   else f"ox.started_at >= {sql_ts(win.start)} AND ox.started_at < {sql_ts(win.end)}")
    qb.frm.append("FROM outages o")
    qb.frm.append("JOIN (SELECT DISTINCT ON (x.asset_id) x.outage_id AS outage_id, x.asset_id AS asset_id, x.consumers AS consumers, x.restored_at AS restored_at "
                  "FROM outage_affected x JOIN outages ox ON ox.id = x.outage_id "
                  f"WHERE {inner_where} ORDER BY x.asset_id, ox.started_at, ox.id) oa ON oa.outage_id = o.id")
    qb.frm.append("JOIN assets a ON a.asset_id = o.root_asset_id")
    qb.frm.append("LEFT JOIN assets s ON s.asset_id = a.substation_id AND s.asset_type = 'substation' AND a.asset_type <> 'substation'")
    asset_filters(qb, st, (), ids_ok=False)
    if win is None:
        qb.where.append("o.state IN ('active', 'partially_restored')")
        qb.where.append("oa.restored_at IS NULL")
    else:
        qb.where.append(f"o.started_at >= {sql_ts(win.start)} AND o.started_at < {sql_ts(win.end)}")
    qb.select = ["o.root_asset_id AS asset_id", "COALESCE(o.root_asset_name, o.root_asset_id) AS name", "o.state AS state", "o.started_at AS started_at",
                 "COUNT(DISTINCT oa.asset_id) AS transformers", "COALESCE(SUM(oa.consumers), 0) AS consumers"]
    qb.group = ["o.id", "o.root_asset_id", "o.root_asset_name", "o.state", "o.started_at"]
    qb.order = ["COALESCE(SUM(oa.consumers), 0) DESC", "o.root_asset_id"]
    qb.limit = st.limit or 100
    title = "Consumers without supply (active outages)" if win is None else f"Consumers who lost supply ({win.label})"
    return Built(qb.sql(), title, {"type": "bar", "x": "name", "y": ["consumers"], "y_label": "Consumers"}, ["outages", "outage_affected", "assets"], "affected_consumers",
                 labels={"consumers": ("Consumers", ""), "transformers": ("Transformers", ""), "started_at": ("Outage start", ""), "state": ("Outage state", "")},
                 window=win, notes=["Consumers are counted from the transformers de-energised by each outage (outage_affected); a transformer inside several nested outages is counted once, and restored transformers are not counted."])


# ---------------------------------------------------------------------------------------------- LOSSES
def build_losses(st: QueryState, ctx: PlanCtx) -> Built:
    win = _window(st, ctx, {"kind": "last_n", "n": 24, "unit": "hours"})
    span_h = (win.end - win.start).total_seconds() / 3600
    roll = ctx.rollup_hourly and span_h > 72
    tsp = (lambda a: f"{a}.bucket >= {sql_ts(win.start)} AND {a}.bucket < {sql_ts(win.end)}") if roll else (lambda a: f"{a}.ts >= {sql_ts(win.start)} AND {a}.ts < {sql_ts(win.end)}")
    tbl, a_ = ("telemetry_hourly", "r") if roll else ("telemetry", "t")
    e_expr = f"SUM({a_}.energy_kwh_delta)" if roll else f"MAX({a_}.energy_kwh) - MIN({a_}.energy_kwh)"
    f_where = ["a.asset_type = 'feeder'", "a.deleted_at IS NULL"]
    org = ""
    for f in st.filters:
        if f.get("field") == "org":
            org = f"EXISTS (SELECT 1 FROM unit_anc ua WHERE ua.id = COALESCE(a.org_unit_id, s.org_unit_id) AND ua.anc_unit_id = {lit(f['value'])})"
        elif f.get("field") == "substation":
            vals = f["value"] if isinstance(f["value"], list) else [f["value"]]
            f_where.append(f"a.substation_id IN ({in_list(vals)})")
    if org:
        f_where.append(org)
    if st.ids:
        f_where.append(f"a.asset_id IN ({in_list(st.ids[:500])})")
    cte_org = (ORG_CTE + ",\n     ") if org else ""
    order_col = "loss_kwh" if st.metric == "loss_kwh" else "loss_pct"
    by_sub = st.entity == "substation"
    sql = (
        f"WITH {'RECURSIVE ' if org else ''}{cte_org}feeder_e AS (\n"
        f"  SELECT a.asset_id AS asset_id, a.name AS name, s.name AS substation, a.substation_id AS substation_id, {e_expr} AS energy_in\n"
        f"  FROM assets a\n  LEFT JOIN assets s ON s.asset_id = a.substation_id AND s.asset_type = 'substation'\n"
        f"  JOIN {tbl} {a_} ON {a_}.asset_id = a.asset_id\n"
        f"  WHERE {' AND '.join(f_where)}\n    AND {tsp(a_)}\n"
        f"  GROUP BY a.asset_id, a.name, s.name, a.substation_id\n),\n"
        f"dt_e AS (\n  SELECT d.feeder_id AS feeder_id, SUM(e.energy) AS energy_out\n  FROM (\n"
        f"    SELECT {a_}.asset_id AS asset_id, {e_expr} AS energy\n    FROM {tbl} {a_}\n    WHERE {tsp(a_)}\n    GROUP BY {a_}.asset_id\n  ) e\n"
        f"  JOIN assets d ON d.asset_id = e.asset_id AND d.asset_type = 'distribution_transformer'\n  GROUP BY d.feeder_id\n)\n"
        f"SELECT f.asset_id AS asset_id, f.name AS name, f.substation AS substation,\n"
        f"       {rnd('f.energy_in', 0)} AS energy_in_kwh, {rnd('o.energy_out', 0)} AS energy_out_kwh,\n"
        f"       {rnd('f.energy_in - o.energy_out', 0)} AS loss_kwh,\n"
        f"       {rnd('100 * (f.energy_in - o.energy_out) / NULLIF(f.energy_in, 0)', 2)} AS loss_pct\n"
        f"FROM feeder_e f\nJOIN dt_e o ON o.feeder_id = f.asset_id\n"
        f"WHERE f.energy_in > 0\nORDER BY {order_col} {'ASC' if st.order == 'asc' else 'DESC'} NULLS LAST, f.asset_id\nLIMIT {int(st.limit or 10)}"
    )
    if by_sub:
        sql = sql[: sql.index("SELECT f.asset_id AS asset_id")] + (
            f"SELECT sub.asset_id AS asset_id, sub.name AS name,\n"
            f"       {rnd('SUM(f.energy_in)', 0)} AS energy_in_kwh, {rnd('SUM(o.energy_out)', 0)} AS energy_out_kwh,\n"
            f"       {rnd('SUM(f.energy_in - o.energy_out)', 0)} AS loss_kwh,\n"
            f"       {rnd('100 * SUM(f.energy_in - o.energy_out) / NULLIF(SUM(f.energy_in), 0)', 2)} AS loss_pct\n"
            f"FROM feeder_e f\nJOIN dt_e o ON o.feeder_id = f.asset_id\nJOIN assets sub ON sub.asset_id = f.substation_id AND sub.asset_type = 'substation'\n"
            f"WHERE f.energy_in > 0\nGROUP BY sub.asset_id, sub.name\n"
            f"{'HAVING 100 * SUM(f.energy_in - o.energy_out) / NULLIF(SUM(f.energy_in), 0) > ' + repr(float(st.threshold['value'])) if st.threshold and st.threshold.get('op') == '>' and (st.threshold.get('unit') in ('%', None)) else ''}\n"
            f"ORDER BY {order_col} {'ASC' if st.order == 'asc' else 'DESC'} NULLS LAST, sub.asset_id\nLIMIT {int(st.limit or 10)}")
    return Built(sql, f"{'Substations' if by_sub else 'Feeders'} by technical loss ({win.label})", {"type": "bar", "x": "name", "y": ["loss_pct"], "y_label": "Technical loss (%)"},
                 ["assets", tbl], "losses", data_class="calculated",
                 labels={"energy_in_kwh": ("Energy in (feeder)", "kWh"), "energy_out_kwh": ("Energy out (Σ DTs)", "kWh"), "loss_kwh": ("Loss", "kWh"), "loss_pct": ("Loss", "%")},
                 window=win, notes=["Technical loss = energy at the feeder head − Σ energy at the feeder's distribution transformers (line losses plus any transformer loss "
                                    "inside the metering boundary). Calculated from cumulative energy registers; ranked by loss %."])


def build_energy_total(st: QueryState, ctx: PlanCtx) -> Built:
    """Total network energy for a window (sum of per-feeder register deltas — feeders only, so nothing is double counted)."""
    win = _window(st, ctx, {"kind": "today"})
    qb = QB()
    inner = QB()
    assets_from(inner, "feeder", with_zone=False)
    inner.frm.append("JOIN telemetry t ON t.asset_id = a.asset_id")
    asset_filters(inner, st, ("feeder",))
    inner.where.append(f"t.ts >= {sql_ts(win.start)} AND t.ts < {sql_ts(win.end)} AND t.energy_kwh IS NOT NULL")
    inner.select = ["a.asset_id AS asset_id", "MAX(t.energy_kwh) - MIN(t.energy_kwh) AS kwh"]
    inner.group = ["a.asset_id"]
    tail = f"SELECT {rnd('SUM(kwh)', 0)} AS energy_kwh, COUNT(*) AS feeders FROM per_feeder"
    sql = with_ctes(list(inner.ctes) + [f"per_feeder AS (\n{inner.body()}\n)"], tail)
    return Built(sql, f"Network energy consumption — {win.label} (all feeders)", {"type": "table"}, ["telemetry", "assets"], "energy_total", id_column=None, window=win,
                 labels={"energy_kwh": ("Energy", "kWh"), "feeders": ("Feeders included", "")},
                 notes=["Energy = change of each feeder's cumulative kWh register over the window, summed."])


# ---------------------------------------------------------------------------------------------- STALE / COMMUNICATION
def build_stale(st: QueryState, ctx: PlanCtx) -> Built:
    ent = ENTITIES[st.entity if ENTITIES.get(st.entity) and ENTITIES[st.entity].types else "smart_meter"]
    types = ent.types
    spec = st.time if st.time and st.time.get("kind") == "last_n" else ({"kind": "last_n", "n": 24, "unit": "hours"} if types == ("smart_meter",) else {"kind": "last_n", "n": 10, "unit": "minutes"})
    n, unit = int(spec["n"]), spec["unit"]
    iv = f"{n} {unit}"
    qb = QB()
    assets_from(qb, st.entity, with_zone=True)
    qb.frm.append("LEFT JOIN telemetry_latest tl ON tl.asset_id = a.asset_id")
    qb.select = ["a.asset_id AS asset_id", "a.name AS name"] + (["s.name AS substation"] if st.entity != "substation" else []) + \
                ["z.anc_name AS zone", "tl.last_seen_at AS last_seen_at",
                 "ROUND(CAST(EXTRACT(EPOCH FROM (now() - tl.last_seen_at)) / 3600.0 AS DECIMAL), 1) AS hours_silent"]
    asset_filters(qb, st, types)
    qb.where.append(f"(tl.last_seen_at IS NULL OR tl.last_seen_at < now() - INTERVAL '{iv}')")
    qb.order = ["tl.last_seen_at ASC NULLS FIRST", "a.asset_id"]
    qb.limit = st.limit or 200
    return Built(qb.sql(), f"{ent.label.capitalize()} not communicating for more than {iv}", {"type": "bar", "x": "name", "y": ["hours_silent"], "y_label": "Hours silent"},
                 ["assets", "telemetry_latest"], "stale", labels={"hours_silent": ("Hours since last message", "h"), "last_seen_at": ("Last seen", "")},
                 notes=["An asset with no telemetry record at all is listed with an empty 'last seen'."])


# ---------------------------------------------------------------------------------------------- INVENTORY
def build_inventory(st: QueryState, ctx: PlanCtx) -> Built:
    if st.entity == "consumer":
        qb = QB()
        qb.frm.append("FROM consumers c")
        gb = st.group_by or "category"
        col = {"category": "c.category", "substation": "c.substation_id", "feeder": "c.feeder_id", "tariff": "c.tariff"}.get(gb, "c.category")
        qb.select = [f"COALESCE({col}, 'unknown') AS {gb if gb in ('category', 'tariff') else gb}", "COUNT(*) AS consumers",
                     f"{rnd('SUM(c.connected_load_kw)', 0)} AS connected_load_kw"]
        qb.group = [col]
        qb.order = ["COUNT(*) DESC"]
        qb.limit = st.limit or 100
        return Built(qb.sql(), f"Consumers by {gb}", {"type": "bar", "x": gb, "y": ["consumers"], "y_label": "Consumers"}, ["consumers"], "inventory", id_column=None,
                     labels={"consumers": ("Consumers", ""), "connected_load_kw": ("Connected load", "kW")})
    ent = ENTITIES[st.entity if ENTITIES.get(st.entity) and ENTITIES[st.entity].types else "feeder"]
    types = ent.types
    gb = st.group_by
    qb = QB()
    assets_from(qb, st.entity, with_zone=True)
    if gb == "region":
        qb.frm.append("LEFT JOIN unit_anc rg ON rg.id = COALESCE(a.org_unit_id, s.org_unit_id) AND rg.anc_level = 'region'")
    asset_filters(qb, st, types)
    gcol = {"substation": ("COALESCE(s.name, a.name)", "substation"), "zone": ("COALESCE(z.anc_name, 'Unassigned')", "zone"),
            "region": ("COALESCE(rg.anc_name, 'Unassigned')", "region"),
            "status": ("a.status", "status"), "type": ("a.asset_type", "asset_type")}.get(gb or "")
    cnt = ent.label.replace(" ", "_")
    if gcol:
        qb.select = [f"{gcol[0]} AS {gcol[1]}", f"COUNT(*) AS {cnt}"]
        qb.group = [gcol[0]]
        qb.order = ["COUNT(*) DESC", "1"]
        qb.limit = st.limit or 100
        chart = {"type": "bar", "x": gcol[1], "y": [cnt], "y_label": ent.label.capitalize()}
    else:
        qb.select = [f"COUNT(*) AS {cnt}", f"{rnd('SUM(a.rated_kva)', 0)} AS total_rated_kva"]
        chart = {"type": "table"}
    return Built(qb.sql(), f"Number of {ent.label}" + (f" by {gb}" if gb else ""), chart, ["assets"], "inventory", id_column=None,
                 labels={cnt: (ent.label.capitalize(), ""), "total_rated_kva": ("Total rated capacity", "kVA")})


# ---------------------------------------------------------------------------------------------- ALERTS
def build_alerts(st: QueryState, ctx: PlanCtx) -> Built:
    if not ctx.catalog.has("alerts"):
        raise PlanError("no_source", "The alerts table is not available yet.")
    qb = QB()
    qb.frm.append("FROM alerts al")
    win = resolve(st.time, ctx.anchor, ctx.tz) if st.time and st.time.get("kind") != "latest" else None
    for f in st.filters:
        fld = f.get("field")
        if fld in ("severity", "category", "state"):
            vals = f["value"] if isinstance(f["value"], list) else [f["value"]]
            if fld == "category":
                qb.where.append("(" + " OR ".join(f"al.category ILIKE {lit('%' + str(v) + '%')}" for v in vals) + ")")
            else:
                qb.where.append(f"al.{fld} IN ({in_list(vals)})")
        elif fld == "substation":
            vals = f["value"] if isinstance(f["value"], list) else [f["value"]]
            qb.where.append(f"al.substation_id IN ({in_list(vals)})")
    active_only = not any(f.get("field") == "state" for f in st.filters) and win is None
    if active_only:
        qb.where.append("al.state IN ('open', 'acknowledged', 'assigned')")
    if st.ids:
        qb.where.append(f"al.asset_id IN ({in_list(st.ids[:500])})")
    if win:
        qb.where.append(f"al.raised_at >= {sql_ts(win.start)} AND al.raised_at < {sql_ts(win.end)}")
    if st.group_by in ("category", "severity", "state"):
        g = st.group_by
        qb.select = [f"al.{g} AS {g}", "COUNT(*) AS alerts"]
        qb.group = [f"al.{g}"]
        qb.order = ["COUNT(*) DESC"]
        qb.limit = 100
        chart = {"type": "bar", "x": g, "y": ["alerts"], "y_label": "Alerts"}
        title = f"Alerts by {g}" + (" (currently active)" if active_only else (f" ({win.label})" if win else ""))
    else:
        qb.select = ["al.id AS alert_id", "al.severity AS severity", "al.category AS category", "al.asset_id AS asset_id", "al.title AS title",
                     "al.state AS state", "al.raised_at AS raised_at"]
        qb.order = ["CASE al.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END", "al.raised_at DESC"]
        qb.limit = st.limit or 100
        chart = {"type": "table"}
        title = "Alerts" + (f" ({win.label})" if win else " (currently active)")
    return Built(qb.sql(), title, chart, ["alerts"], "alerts", labels={"alerts": ("Alerts", "")}, window=win, id_column="asset_id" if "asset_id" in " ".join(qb.select) else None)


# ---------------------------------------------------------------------------------------------- TOTAL / PEAK
def build_total(st: QueryState, ctx: PlanCtx) -> Built:
    m = METRICS[st.metric or "p_kw"]
    ent_key = st.entity if ENTITIES.get(st.entity) and ENTITIES[st.entity].types else "substation"
    ent = ENTITIES[ent_key]
    qb = QB()
    assets_from(qb, ent_key, with_zone=False)
    qb.frm.append("JOIN telemetry_latest tl ON tl.asset_id = a.asset_id")
    asset_filters(qb, st, ent.types)
    qb.where.append(f"tl.{m.col} IS NOT NULL")
    qb.select = [f"{rnd(f'SUM(tl.{m.col})', m.decimals)} AS total_{m.key}", "COUNT(*) AS assets_reporting", "MAX(tl.ts) AS measured_at"]
    what = "Current generation" if ent_key in ("solar_pv", "bess") else f"Total {m.label.lower()}"
    return Built(qb.sql(), f"{what} — {ent.label} (latest telemetry)", {"type": "table"}, ["assets", "telemetry_latest"], "total", id_column=None,
                 labels={f"total_{m.key}": (f"Total {m.label}", m.unit), "assets_reporting": ("Assets reporting", "")})


def build_peak(st: QueryState, ctx: PlanCtx) -> Built:
    win = _window(st, ctx, {"kind": "today"})
    ent_key = st.entity if ENTITIES.get(st.entity) and ENTITIES[st.entity].types else "substation"
    ent = ENTITIES[ent_key]
    sql = (
        f"WITH per_ts AS (\n  SELECT t.ts AS ts, SUM(t.p_kw) AS demand_kw, COUNT(*) AS assets\n  FROM telemetry t\n  JOIN assets a ON a.asset_id = t.asset_id\n"
        f"  WHERE {types_pred('a', ent.types)} AND a.deleted_at IS NULL AND t.p_kw IS NOT NULL AND t.ts >= {sql_ts(win.start)} AND t.ts < {sql_ts(win.end)}\n  GROUP BY t.ts\n)\n"
        f"SELECT ts AS peak_time, {rnd('demand_kw', 1)} AS peak_demand_kw, assets AS assets_reporting\nFROM per_ts\nORDER BY demand_kw DESC\nLIMIT 1"
    )
    return Built(sql, f"Peak demand — {ent.label} ({win.label})", {"type": "table"}, ["telemetry", "assets"], "peak", id_column=None, window=win,
                 labels={"peak_demand_kw": ("Peak demand", "kW")},
                 notes=["Peak = the timestamp with the highest summed active power across all assets of the type."])
