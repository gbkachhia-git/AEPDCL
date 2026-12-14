"""SQL validation for Text-to-SQL (applies to BOTH planner output and LLM output — all generated SQL is untrusted).

Rules (any violation => `SqlBlocked` with a machine-readable code and a human message):
  * exactly one statement; root must be SELECT / UNION / WITH…SELECT (no DML, DDL, COPY, SET, CALL, DO, EXPLAIN, SELECT INTO, locks)
  * every table must be in the catalog allow-list (no pg_catalog/information_schema/other schemas)
  * every column must exist in the allow-listed table (sensitive/JSON columns are not in the catalog => unknown column)
  * function allow-list (aggregates, date/time, math, string, window functions…) — pg_sleep, set_config, lo_*, dblink… blocked
  * no cartesian joins (JOIN without ON/USING, comma joins, CROSS JOIN), bounded number of joined relations
  * a LIMIT is enforced (added when missing, clamped when too large)
  * the SQL that is executed is RE-GENERATED from the parsed AST, so comments / hidden payloads in the original text never run
Org-scope restriction is injected at AST level by `apply_scope` (replaces every scoped table by a filtered sub-select).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, SqlglotError, TokenError
from sqlglot.optimizer.qualify import qualify

from .catalog import Catalog

DIALECT = "postgres"
DEFAULT_LIMIT_CAP = 1000
MAX_RELATIONS = 8

_ALLOWED_FUNCS = {
    # aggregates / window
    "sum", "avg", "min", "max", "count", "stddev", "stddev_pop", "stddev_samp", "variance", "var_pop", "var_samp", "median",
    "percentile_cont", "percentile_disc", "row_number", "rank", "dense_rank", "lag", "lead", "first_value", "last_value", "ntile",
    "bool_or", "bool_and", "array_agg", "string_agg", "corr",
    # date/time
    "date_trunc", "extract", "now", "current_date", "current_timestamp", "date", "to_char", "age", "date_part", "make_interval",
    "timezone", "localtimestamp",
    # math
    "round", "abs", "ceil", "ceiling", "floor", "sqrt", "power", "pow", "greatest", "least", "coalesce", "nullif", "sign", "ln", "log", "exp",
    # string / misc
    "lower", "upper", "concat", "length", "substring", "substr", "trim", "ltrim", "rtrim", "replace", "left", "right", "split_part",
    "position", "strpos", "initcap", "to_number", "unnest", "generate_series",
}
# sqlglot typed nodes that are fine even though they are `Func` subclasses with other sql names.
# (built with getattr so a class missing in some sqlglot version never breaks import)
def _types(names: str) -> tuple[type, ...]:
    return tuple(getattr(exp, n) for n in names.split() if hasattr(exp, n))


_ALLOWED_NODE_TYPES = _types(
    "Sum Avg Min Max Count Stddev StddevPop StddevSamp Variance VariancePop DateTrunc Extract CurrentTimestamp CurrentDate Coalesce "
    "Round Abs Ceil Floor Sqrt Greatest Least Nullif Lower Upper Concat Length Substring Trim Cast TryCast If Case RowNumber Rank "
    "DenseRank Lag Lead FirstValue LastValue Ntile TimeToStr Pow Ln Log Exp Sign Median PercentileCont PercentileDisc Unnest "
    "GenerateSeries ArrayAgg GroupConcat Window Date Interval AtTimeZone StrPosition Replace Left Right Initcap Corr CountIf ToNumber "
    "DateSub DateAdd TimestampTrunc DateDiff Timestamp "
    "And Or Xor Not Exists"  # boolean connectors / EXISTS are Func subclasses in sqlglot
)
_FORBIDDEN_NODES = _types(
    "Insert Update Delete Merge Create Drop Alter AlterColumn Command Set Copy TruncateTable Into Lock Grant Use Transaction Commit "
    "Rollback Pragma Describe Analyze Kill LoadData Cache Uncache Show Execute Call"
)
_BAD_SCHEMAS = {"pg_catalog", "information_schema", "pg_temp", "pg_toast"}


class SqlBlocked(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


@dataclass
class Validated:
    sql: str  # sanitised, re-generated (single-line)
    pretty: str  # sanitised, pretty printed (what the UI shows)
    tables: list[str] = field(default_factory=list)
    limit: int | None = None
    limit_added: bool = False
    expression: exp.Expression | None = None


def _root_is_select(e: exp.Expression) -> bool:
    if isinstance(e, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        return True
    if isinstance(e, exp.Subquery):
        return _root_is_select(e.this)
    return False


def _func_name(n: exp.Expression) -> str:
    if isinstance(n, exp.Anonymous):
        return str(n.this).lower()
    try:
        return n.sql_name().lower()
    except Exception:  # noqa: BLE001
        return type(n).__name__.lower()


def parse_single(sql: str) -> exp.Expression:
    if not sql or not sql.strip():
        raise SqlBlocked("empty", "The query is empty.")
    if len(sql) > 20000:
        raise SqlBlocked("too_long", "The query is too long.")
    try:
        stmts = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except (ParseError, TokenError, SqlglotError) as e:
        raise SqlBlocked("syntax", f"The query could not be parsed: {str(e).splitlines()[0][:200]}") from e
    if not stmts:
        raise SqlBlocked("empty", "The query is empty.")
    if len(stmts) != 1:
        raise SqlBlocked("multi_statement", "Only a single SQL statement is allowed.", "Remove everything after the first statement.")
    return stmts[0]


def validate(sql: str, catalog: Catalog, *, limit_cap: int = DEFAULT_LIMIT_CAP) -> Validated:
    tree = parse_single(sql)
    if isinstance(tree, _FORBIDDEN_NODES) or not _root_is_select(tree):
        raise SqlBlocked("not_select", "Only read-only SELECT queries are allowed (no INSERT, UPDATE, DELETE, DROP, ALTER, COPY, SET …).")
    for n in tree.find_all(*_FORBIDDEN_NODES):
        raise SqlBlocked("not_select", f"Statement type {type(n).__name__} is not allowed inside a query.")

    # ---- tables
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    tables: list[str] = []
    relations = 0
    for t in tree.find_all(exp.Table):
        name = (t.name or "").lower()
        schema = (t.args.get("db").name.lower() if t.args.get("db") else "")
        if schema in _BAD_SCHEMAS or name.startswith("pg_") or name.startswith("sql_"):
            raise SqlBlocked("system_catalog", "System catalogs are not accessible.")
        if t.args.get("catalog"):
            raise SqlBlocked("forbidden_table", "Cross-database references are not allowed.")
        if schema and schema != "public":
            raise SqlBlocked("forbidden_table", f"Schema '{schema}' is not accessible.")
        if not schema and name in cte_names:
            continue
        if not catalog.has(name):
            raise SqlBlocked("forbidden_table", f"Table '{t.name}' is not available for questions.",
                             "Available tables: " + ", ".join(sorted(catalog.tables)))
        relations += 1
        if name not in tables:
            tables.append(name)
    if relations > MAX_RELATIONS:
        raise SqlBlocked("too_complex", f"The query references too many tables ({relations}).")

    # ---- functions
    for f in tree.find_all(exp.Func):
        nm = _func_name(f)
        if isinstance(f, exp.Anonymous):
            ok = nm in _ALLOWED_FUNCS
        else:
            ok = isinstance(f, _ALLOWED_NODE_TYPES) or nm in _ALLOWED_FUNCS
        if not ok:
            raise SqlBlocked("forbidden_function", f"Function '{nm}' is not allowed.")

    # ---- cartesian joins / comma joins
    for j in tree.find_all(exp.Join):
        kind = (j.args.get("kind") or "").upper()
        if kind == "CROSS" and not isinstance(j.this, exp.Unnest):
            raise SqlBlocked("cartesian_join", "CROSS JOIN is not allowed.", "Join tables with an ON condition.")
        if not j.args.get("on") and not j.args.get("using") and not j.args.get("kind") and not isinstance(j.this, (exp.Unnest, exp.Lateral)):
            raise SqlBlocked("cartesian_join", "Joins must have an ON condition (cartesian products are not allowed).")

    # ---- column / table resolution against the allow-listed schema (on a COPY: execution uses the original AST)
    try:
        qualify(tree.copy(), schema=catalog.sqlglot_schema(), dialect=DIALECT, validate_qualify_columns=True,
                quote_identifiers=False, identify=False)
    except sqlglot.errors.OptimizeError as e:
        msg = str(e)
        raise SqlBlocked("unknown_column", f"Unknown or ambiguous column/table reference: {msg[:240]}",
                         "Check the column names against the schema browser.") from e
    except Exception as e:  # noqa: BLE001  qualify bugs on exotic SQL → refuse rather than guess
        raise SqlBlocked("unresolvable", f"The query could not be verified against the schema: {str(e)[:200]}") from e

    # ---- LIMIT
    limit_added = False
    lim = tree.args.get("limit")
    cur: int | None = None
    if lim is not None and isinstance(lim.expression, exp.Literal) and lim.expression.is_int:
        cur = int(lim.expression.name)
    if lim is None:
        tree = tree.limit(limit_cap) if isinstance(tree, exp.Select) else exp.select("*").from_(tree.subquery("q")).limit(limit_cap)
        cur, limit_added = limit_cap, True
    elif cur is None or cur > limit_cap:
        lim.set("expression", exp.Literal.number(limit_cap))
        cur = limit_cap

    pretty = tree.sql(dialect=DIALECT, pretty=True, comments=False)
    flat = tree.sql(dialect=DIALECT, comments=False)
    return Validated(sql=flat, pretty=pretty, tables=tables, limit=cur, limit_added=limit_added, expression=tree)


# --------------------------------------------------------------------------------------------- org scope
_ASSET_SCOPE = (
    "(org_unit_id IN ({ids}) OR substation_id IN "
    "(SELECT asset_id FROM assets WHERE asset_type = 'substation' AND org_unit_id IN ({ids})))"
)


def scope_predicates(unit_ids: set[int] | frozenset[int]) -> dict[str, str]:
    ids = ",".join(str(int(i)) for i in sorted(unit_ids)) or "-1"
    assets_pred = _ASSET_SCOPE.format(ids=ids)
    scoped_assets = f"SELECT asset_id FROM assets WHERE {assets_pred}"
    return {
        "assets": assets_pred,
        "org_units": f"id IN ({ids})",
        "telemetry": f"asset_id IN ({scoped_assets})",
        "telemetry_latest": f"asset_id IN ({scoped_assets})",
        "telemetry_hourly": f"asset_id IN ({scoped_assets})",
        "telemetry_daily": f"asset_id IN ({scoped_assets})",
        "alerts": f"asset_id IN ({scoped_assets})",
        "maintenance_records": f"asset_id IN ({scoped_assets})",
        "asset_connections": f"from_asset_id IN ({scoped_assets})",
        "consumers": f"dt_id IN ({scoped_assets}) OR feeder_id IN ({scoped_assets})",
        "outages": f"root_asset_id IN ({scoped_assets})",  # outages carry the root asset in root_asset_id (there is no asset_id column)
        "outage_affected": f"asset_id IN ({scoped_assets})",
        "external_alarms": f"asset_id IN ({scoped_assets})",
        "external_events": f"asset_id IN ({scoped_assets})",
    }


def apply_scope(v: Validated, unit_ids: set[int] | frozenset[int] | None, catalog: Catalog) -> tuple[str, bool]:
    """Return (executable_sql, scope_applied). `unit_ids=None` = unrestricted user."""
    if unit_ids is None:
        return v.sql, False
    preds = scope_predicates(unit_ids)
    tree = v.expression.copy()  # type: ignore[union-attr]
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    targets = [t for t in tree.find_all(exp.Table) if (t.name or "").lower() in preds and not (not t.args.get("db") and (t.name or "").lower() in cte_names)]
    for t in targets:
        name = t.name.lower()
        if not catalog.has(name):
            continue
        alias = t.alias or t.name
        inner = sqlglot.parse_one(f"SELECT * FROM {name} WHERE {preds[name]}", read=DIALECT)
        t.replace(exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias))))
    return tree.sql(dialect=DIALECT, comments=False), True
