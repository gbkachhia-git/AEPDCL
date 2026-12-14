"""Text-to-SQL orchestration.

    from app.modules.ai.nlq.service import answer
    result = answer(db, user, "Show the top 10 overloaded feeders and generate a bar chart", session_id=None)

`answer` returns a JSON-serialisable dict:
  status        ok | empty | clarify | blocked | error
  session_id, message_id, question, mode ("deterministic" | "llm" | "llm+fallback"), mode_label
  interpretation (what was understood), refined_from (previous query summary when this was a follow-up), changes[]
  sql (validated, pretty — what the user sees), executed_sql (with org-scope restriction when applicable), scope_applied
  columns[{name,label,unit,kind}], rows[[...]], row_count, truncated, exec_ms
  chart{type,x,y,series,…,option(ECharts)}, explanation, notes[], provenance{data_class,sources,as_of,…}
  state (structured query state, kept in the session for follow-ups), suggestions[], error{code,message,hint}
All SQL — planner or LLM — passes the same validator and the same read-only executor.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.db import get_engine
from app.core.deps import scope_unit_ids
from app.core.principal import Principal
from app.models.assets import OrgUnit
from app.modules.assets.orgref import OrgIndex, load_index
from app.modules.ai.chat import store as chat_store
from app.modules.ai.llm import LLMError, get_provider, mode_label
from app.modules.ai.models import NlqHistory
from app.modules.ai.nlq import llm_sql, parser, presenter, sqlbuild
from app.modules.ai.nlq.catalog import Catalog, get_catalog
from app.modules.ai.nlq.executor import ExecError, ExecResult, execute
from app.modules.ai.nlq.state import QueryState
from app.modules.ai.nlq.validator import SqlBlocked, Validated, apply_scope, validate

log = logging.getLogger("ai.nlq")
ROW_CAP = 1000


# ---------------------------------------------------------------------------------------------- resolver / context
class DbResolver:
    """Resolves names the user typed against the live DB: org units by NAME ("Pune Zone", "in Baramati", "Rastapeth Urban Circle") or
    ORDINAL alias ("Zone 1", "Region 1", "Circle 3" = Nth unit of that level by unit_id) — see `modules.assets.orgref` — and substations."""

    def __init__(self, db: Session, user: Principal | None = None):
        self.db = db
        self._idx: OrgIndex | None = None
        self._subs: list[tuple[str, str]] | None = None
        self._problems: list[dict[str, Any]] = []
        self._covers: set[str] = set()  # unit ids ABOVE the user's scope root: a filter on them cannot narrow the user's data
        if user is not None and getattr(user, "scope_unit_id", None) is not None:
            by_id = {u.id: u for u in db.scalars(select(OrgUnit))}
            cur, hops = by_id.get(user.scope_unit_id), 0
            cur = by_id.get(cur.parent_id) if cur is not None and cur.parent_id else None
            while cur is not None and hops < 12:
                self._covers.add(cur.unit_id)
                cur, hops = (by_id.get(cur.parent_id) if cur.parent_id else None), hops + 1

    def index(self) -> OrgIndex:
        if self._idx is None:
            self._idx = load_index(self.db)
        return self._idx

    def _all_units(self) -> list[dict[str, Any]]:
        return list(self.index().units)

    def _dict(self, r) -> dict[str, Any]:
        u = {**r.unit}
        if r.alias:
            u["alias"] = r.alias
        if r.message:
            u["note"] = r.message
        if u.get("unit_id") in self._covers:
            u["covers_scope"] = True
            u["note"] = (u.get("note", "") + f" {u['name']} contains your whole data scope, so it does not narrow the result.").strip()
        return u

    def org_unit(self, level: str, token: str) -> dict[str, Any] | None:
        idx = self.index()
        r = idx.resolve(token) if level == "code" else idx.resolve(f"{level} {token}")
        return self._dict(r) if r.status == "found" else None

    def org_message(self, level: str, token: str) -> str:
        return self.index().resolve(f"{level} {token}").message

    def org_by_name(self, text_: str) -> list[dict[str, Any]]:
        found, problems = self.index().find_in_text(text_)
        self._problems = [{"status": p.status, "query": p.query, "message": p.message,
                           "options": [f"Filter only {c['name']}" for c in p.candidates[:4]]} for p in problems]
        return [self._dict(r) for r in found]

    def org_problems(self) -> list[dict[str, Any]]:
        out, self._problems = self._problems, []
        return out

    def substations(self) -> list[tuple[str, str]]:
        if self._subs is None:
            rows = self.db.execute(text("SELECT asset_id, name FROM assets WHERE asset_type = 'substation' AND deleted_at IS NULL ORDER BY asset_id")).all()
            self._subs = [(r[0], r[1]) for r in rows]
        return self._subs


def data_anchor(db: Session) -> datetime:
    v = db.execute(text("SELECT max(ts) FROM telemetry_latest")).scalar()
    if v is None:
        return datetime.now(timezone.utc)
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


_roll_cache: tuple[float, bool] | None = None


def _rollup_available(db: Session, catalog: Catalog) -> bool:
    global _roll_cache
    if not catalog.has("telemetry_hourly"):
        return False
    if _roll_cache and time.monotonic() - _roll_cache[0] < 60:
        return _roll_cache[1]
    ok = db.execute(text("SELECT 1 FROM telemetry_hourly LIMIT 1")).first() is not None
    _roll_cache = (time.monotonic(), ok)
    return ok


def _tz() -> str:
    return str(ss.get_setting("nlq.timezone", "Asia/Kolkata") or "Asia/Kolkata")


BUILDERS = {
    "rank": sqlbuild.build_rank, "list": sqlbuild.build_rank, "compare": sqlbuild.build_compare, "count_events": sqlbuild.build_count_events,
    "losses": sqlbuild.build_losses, "stale": sqlbuild.build_stale, "inventory": sqlbuild.build_inventory, "alerts": sqlbuild.build_alerts,
    "total": sqlbuild.build_total, "peak": sqlbuild.build_peak, "energy_total": sqlbuild.build_energy_total,
    "affected_consumers": sqlbuild.build_affected_consumers,
}


def build(st: QueryState, ctx: sqlbuild.PlanCtx, db: Session) -> sqlbuild.Built:
    if any(f.get("covers_scope") for f in st.filters):  # an org filter above the user's scope root is a no-op (the scope itself is injected later)
        st = st.copy()
        st.filters = [f for f in st.filters if not f.get("covers_scope")]
    if st.intent == "profile":
        n = db.execute(text("SELECT count(*) FROM assets WHERE deleted_at IS NULL AND asset_type = ANY(:t)"),
                       {"t": list(sqlbuild.ENTITIES[st.entity].types or ("substation",))}).scalar()
        return sqlbuild.build_profile(st, ctx, n_assets=int(n or 0))
    if st.intent in ("rank", "list") and st.metric == "transformer_loading":
        return sqlbuild.build_substation_transformer_loading(st, ctx)
    fn = BUILDERS.get(st.intent)
    if fn is None:
        raise sqlbuild.PlanError("unsupported", f"I can't answer '{st.intent}' questions yet.")
    return fn(st, ctx)


# ---------------------------------------------------------------------------------------------- run
def _run_sql(db: Session, user: Principal, sql: str, catalog: Catalog) -> tuple[Validated, str, bool, ExecResult]:
    v = validate(sql, catalog, limit_cap=ROW_CAP)
    exec_sql, scoped = apply_scope(v, scope_unit_ids(db, user), catalog)
    res = execute(exec_sql, row_cap=ROW_CAP)
    return v, exec_sql, scoped, res


def _ids_of(built: sqlbuild.Built | None, res: ExecResult) -> list[str]:
    if not built or not built.id_column or built.id_column not in res.columns:
        return []
    i = res.columns.index(built.id_column)
    return [str(r[i]) for r in res.rows if r[i] is not None][:500]


_WRITE_REQUEST_RE = re.compile(
    r"^\W*(?:please\s+|can you\s+|could you\s+)?(?:drop|delete|truncate|erase|wipe|alter|insert|update|grant|revoke|create)\b\s+"
    r"(?:\w+\s+){0,2}?(?:table|tables|database|schema|from|into|all|every|everything|records?|rows?|data|users?|assets?|alerts?|outages?|set|where|index|view)\b"
    r"|;\s*(?:drop|delete|truncate|update|insert|alter)\b", re.I)


def _error(code: str, message: str, hint: str | None = None) -> dict[str, Any]:
    return {"code": code, "message": message, "hint": hint}


def _nearest_hint(db: Session, user: Principal, st: QueryState, ctx: sqlbuild.PlanCtx, catalog: Catalog) -> str | None:
    """For an empty threshold query ("loading > 100 %": nothing matches) report the closest real value, so the answer says what the data
    does contain instead of a bare "no rows". Same builder/validator/executor; never raises."""
    try:
        st2 = st.copy()
        st2.threshold, st2.limit = None, 1
        if st2.metric == "transformer_loading":  # this builder defaults a missing threshold to > 80 %: ask for "anything above 0"
            st2.threshold = {"op": ">", "value": 0.0, "unit": "%"}
        b = build(st2, ctx, db)
        _, _, _, r = _run_sql(db, user, b.sql, catalog)
        if not r.rows:
            return None
        ycol = (b.chart.get("y") or [None])[0]
        if ycol not in r.columns:
            return None
        row = dict(zip(r.columns, r.rows[0]))
        val = row.get(ycol)
        if not isinstance(val, (int, float)):
            return None
        label, unit = b.labels.get(ycol, (ycol.replace("_", " "), ""))
        who = row.get(b.id_column or "asset_id") or row.get("name")
        op = {">": "above", ">=": "at or above", "<": "below", "<=": "at or below"}.get(str(st.threshold.get("op")), "matching")
        return (f"Nothing is {op} {st.threshold.get('value'):g}{(' ' + unit) if unit else ''}: the closest value in the database is {label.lower()} "
                f"{val:g}{(' ' + unit) if unit else ''}" + (f" at {who}." if who else "."))
    except Exception:  # noqa: BLE001 - a hint must never break the answer
        return None


def answer(db: Session, user: Principal, question: str, session_id: str | None = None, *, chart: str | None = None) -> dict[str, Any]:
    t_all = time.perf_counter()
    question = (question or "").strip()
    sess = chat_store.get_or_create(db, user, session_id, "nlq", title=question[:60] or None)
    if sess.title == "New conversation" and question:
        sess.title = question[:60]
    chat_store.add_message(db, sess.id, "user", question)
    state_blob: dict[str, Any] = dict(sess.state or {})
    prev = QueryState.from_dict(state_blob["query"]) if state_blob.get("query") else None
    prev_ids: list[str] = list(state_blob.get("result_ids") or [])

    engine = get_engine()
    catalog = get_catalog(engine)
    anchor, tz = data_anchor(db), _tz()
    ctx = sqlbuild.PlanCtx(anchor=anchor, tz=tz, catalog=catalog, rollup_hourly=_rollup_available(db, catalog))
    provider = get_provider()
    nlq_mode = str(ss.get_setting("ai.nlq_mode", "auto") or "auto")
    want_llm = provider.available and nlq_mode != "deterministic"

    out: dict[str, Any] = {"question": question, "session_id": sess.id, "status": "error", "mode": "deterministic", "mode_label": "Deterministic engine",
                           "interpretation": None, "refined_from": None, "changes": [], "sql": None, "executed_sql": None, "scope_applied": False,
                           "columns": [], "rows": [], "row_count": 0, "truncated": False, "exec_ms": None, "chart": None, "explanation": "", "notes": [],
                           "provenance": None, "state": None, "suggestions": [], "error": None}
    new_state: QueryState | None = None
    built: sqlbuild.Built | None = None
    res: ExecResult | None = None
    llm_note: str | None = None
    done = False

    # ---------------------------------------------------------------- 0) write / DDL requests are refused before anything is planned or sent to a model
    if _WRITE_REQUEST_RE.search(question):
        msg = "This assistant is read-only: it can only answer questions with SELECT queries, so it will not delete, change, drop or create anything in the database."
        out.update(status="blocked", explanation=msg, error=_error("read_only", msg, "Ask for the data instead, e.g. 'Show the open alerts'."),
                   suggestions=parser.HELP_EXAMPLES[:4])
        audit.record(db, user, "nlq.sql_blocked", "question", None, detail={"code": "read_only", "question": question[:300]}, outcome="denied")
        done = True
        want_llm = False

    # ---------------------------------------------------------------- 1) LLM path (optional)
    if want_llm:
        try:
            prev_llm = state_blob.get("llm")
            g = llm_sql.generate(provider, catalog, question, anchor, tz, prev_llm)
            try:
                v, exec_sql, scoped, res = _run_sql(db, user, g.sql, catalog)
            except (SqlBlocked, ExecError) as e1:
                msg = getattr(e1, "message", str(e1))
                g = llm_sql.generate(provider, catalog, question, anchor, tz, prev_llm, error=msg, bad_sql=g.sql)  # one repair attempt
                v, exec_sql, scoped, res = _run_sql(db, user, g.sql, catalog)
            cols = presenter.column_meta(res.columns, None, res.rows)
            out.update(mode="llm", mode_label=mode_label(provider), sql=v.pretty, executed_sql=exec_sql if scoped else None, scope_applied=scoped,
                       interpretation=g.explanation or "Answered by the language model from the schema.", columns=cols, rows=res.rows, row_count=res.row_count,
                       truncated=res.truncated, exec_ms=res.exec_ms, refined_from=(prev_llm or {}).get("question"))
            desc = presenter.recommend_chart(None, None, cols, res.rows, chart or g.chart)
            desc["option"] = presenter.echarts_option(desc, cols, res.rows, g.explanation)
            out["chart"] = desc
            out["explanation"] = g.explanation or f"{res.row_count} row(s) returned."
            out["provenance"] = presenter.provenance(None, anchor, tz, "llm", scoped)
            out["provenance"]["sources"] = v.tables
            out["status"] = "ok" if res.row_count else "empty"
            state_blob["llm"] = {"question": question, "sql": v.pretty, "chart": desc.get("type")}
            state_blob["result_ids"] = []
            done = True
        except (LLMError, SqlBlocked, ExecError) as e:
            llm_note = f"LLM path failed ({type(e).__name__}: {getattr(e, 'message', str(e))[:160]}); used the deterministic engine."
            out["mode"] = "llm+fallback"
            out["mode_label"] = mode_label(provider) + " → deterministic fallback"
            db.rollback() if False else None

    # ---------------------------------------------------------------- 2) deterministic planner
    if not done:
        if llm_note:
            out["notes"].append(llm_note)
        pr = parser.plan(question, prev, DbResolver(db, user), prev_ids)
        if not pr.understood or pr.state is None:
            c = pr.clarification or {"message": "I could not understand the question.", "options": parser.HELP_EXAMPLES[:5]}
            out.update(status="clarify", explanation=c["message"], suggestions=c.get("options", []),
                       error=_error("not_understood", c["message"], "Try one of the suggested questions."))
            done = True
        else:
            new_state = pr.state
            out["refined_from"] = pr.refined_from if pr.is_followup else None
            out["changes"] = pr.changes
            try:
                built = build(new_state, ctx, db)
                v, exec_sql, scoped, res = _run_sql(db, user, built.sql, catalog)
                cols = presenter.column_meta(res.columns, built, res.rows)
                desc = presenter.recommend_chart(built, new_state, cols, res.rows, chart or new_state.chart)
                desc["option"] = presenter.echarts_option(desc, cols, res.rows, built.title)
                out.update(sql=v.pretty, executed_sql=exec_sql if scoped else None, scope_applied=scoped, interpretation=built.title, columns=cols,
                           rows=res.rows, row_count=res.row_count, truncated=res.truncated, exec_ms=res.exec_ms, chart=desc,
                           explanation=presenter.explain(built, new_state, cols, res.rows, res, anchor, tz),
                           notes=[*out["notes"], *new_state.notes, *built.notes], state=new_state.to_dict(),
                           provenance=presenter.provenance(built, anchor, tz, out["mode"], scoped), suggestions=presenter.suggestions_for(new_state, built.kind, bool(res.rows)))
                out["provenance"]["sources"] = list(dict.fromkeys([*built.tables, *v.tables]))
                out["status"] = "ok" if res.row_count else "empty"
                if out["status"] == "empty" and (new_state.time or {}).get("kind") == "date":
                    # never answer a dated question with other data: say what the database really covers
                    from app.modules.telemetry import repository as _telemetry_repo

                    cov = _telemetry_repo.coverage(db)
                    span = f"{cov['from']:%Y-%m-%d} to {cov['to']:%Y-%m-%d}" if cov.get("from") and cov.get("to") else "no telemetry yet"
                    msg = f"No data exists for {new_state.time['date']}: the telemetry in the database covers {span}."
                    out["notes"].append(msg)
                    out["explanation"] = msg
                if out["status"] == "empty" and new_state.ids:
                    # a named asset that does not exist is reported as such (never "no rows" / never invented)
                    try:
                        _v, _e, _s, ex = _run_sql(db, user, f"SELECT asset_id FROM assets WHERE asset_id IN ({sqlbuild.in_list(new_state.ids[:20])}) LIMIT 50", catalog)
                        known = {str(r[0]) for r in ex.rows}
                    except Exception:  # noqa: BLE001 - the hint is optional
                        known = set(new_state.ids)
                    missing = [i for i in new_state.ids if i not in known]
                    if missing:
                        msg = f"There is no asset {', '.join(missing)} in the data you can access, so there is nothing to report. Check the asset id or try 'Show the top 10 {new_state.entity.replace('_', ' ') if new_state.entity else 'asset'}s by loading'."
                        out["notes"].append(msg)
                        out["explanation"] = msg
                if out["status"] == "empty" and new_state.threshold and new_state.intent in ("rank", "list"):
                    hint = _nearest_hint(db, user, new_state, ctx, catalog)  # "nothing is above 100 % - the highest is X at 38 %" instead of a bare "no rows"
                    if hint:
                        generic = " Try a lower threshold, a longer period, or remove a filter."
                        out["explanation"] = out["explanation"].replace(generic, "") + " " + hint
                state_blob["query"] = new_state.to_dict()
                state_blob["result_ids"] = _ids_of(built, res)
                state_blob.pop("llm", None)
                if new_state.chart != desc.get("type") and chart:
                    new_state.chart = chart
                    state_blob["query"] = new_state.to_dict()
            except sqlbuild.PlanError as e:
                out.update(status="clarify", explanation=e.message, suggestions=e.options or parser.HELP_EXAMPLES[:4], error=_error(e.code, e.message, e.hint))
            except SqlBlocked as e:
                out.update(status="blocked", error=_error(e.code, e.message, e.hint), explanation=e.message,
                           sql=built.sql if built else None)
                log.warning("planner SQL blocked (%s): %s", e.code, e.message)
            except ExecError as e:
                out.update(status="error", error=_error(e.code, e.message, e.hint), explanation=e.message, sql=built.sql if built else None)
            out["state"] = out["state"] or (new_state.to_dict() if new_state else None)

    # ---------------------------------------------------------------- persist
    sess.state = state_blob
    payload = {k: out[k] for k in ("status", "mode", "mode_label", "interpretation", "refined_from", "changes", "sql", "executed_sql", "scope_applied", "columns",
                                   "row_count", "truncated", "exec_ms", "chart", "explanation", "notes", "provenance", "state", "suggestions", "error")}
    payload["rows"] = out["rows"][:ROW_CAP]
    msg = chat_store.add_message(db, sess.id, "assistant", out["explanation"], payload)
    out["message_id"] = msg.id
    db.add(NlqHistory(session_id=sess.id, message_id=msg.id, user_id=user.id, question=question, sql=out["sql"], status=out["status"],
                      row_count=out["row_count"], exec_ms=out["exec_ms"], mode=out["mode"], intent=(new_state.intent if new_state else None),
                      error=(out["error"] or {}).get("message")))
    audit.record(db, user, "nlq.query", "chat_session", sess.id, detail={"question": question[:300], "status": out["status"], "rows": out["row_count"],
                                                                         "mode": out["mode"], "blocked": out["status"] == "blocked",
                                                                         "sql": (out["sql"] or "")[:1500], "total_ms": round((time.perf_counter() - t_all) * 1000, 1)},
                 outcome="success" if out["status"] in ("ok", "empty", "clarify") else "failure")
    db.commit()
    return out


def run_user_sql(db: Session, user: Principal, sql: str) -> dict[str, Any]:
    """Execute a user-typed SELECT through the SAME validator/scope/read-only pipeline (the 'edit SQL' feature)."""
    catalog = get_catalog(get_engine())
    try:
        v, exec_sql, scoped, res = _run_sql(db, user, sql, catalog)
    except SqlBlocked as e:
        audit.record(db, user, "nlq.sql_blocked", "sql", None, detail={"code": e.code, "sql": sql[:1500]}, outcome="denied")
        db.commit()
        return {"status": "blocked", "error": _error(e.code, e.message, e.hint), "sql": sql}
    except ExecError as e:
        return {"status": "error", "error": _error(e.code, e.message, e.hint), "sql": sql}
    cols = presenter.column_meta(res.columns, None, res.rows)
    desc = presenter.recommend_chart(None, None, cols, res.rows, None)
    desc["option"] = presenter.echarts_option(desc, cols, res.rows, None)
    audit.record(db, user, "nlq.sql_run", "sql", None, detail={"rows": res.row_count, "sql": v.pretty[:1500]})
    db.commit()
    return {"status": "ok" if res.row_count else "empty", "sql": v.pretty, "executed_sql": exec_sql if scoped else None, "scope_applied": scoped, "columns": cols,
            "rows": res.rows, "row_count": res.row_count, "truncated": res.truncated, "exec_ms": res.exec_ms, "chart": desc,
            "provenance": presenter.provenance(None, data_anchor(db), _tz(), "user_sql", scoped)}
