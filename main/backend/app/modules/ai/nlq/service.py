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
    """Resolves names the user typed (zone 1, substation 3, an org-unit name) against the live DB."""

    def __init__(self, db: Session):
        self.db = db
        self._units: list[dict[str, Any]] | None = None
        self._subs: list[tuple[str, str]] | None = None

    def _all_units(self) -> list[dict[str, Any]]:
        if self._units is None:
            self._units = [{"id": u.id, "unit_id": u.unit_id, "name": u.name, "level": u.level} for u in self.db.scalars(select(OrgUnit))]
        return self._units

    def org_unit(self, level: str, token: str) -> dict[str, Any] | None:
        units = self._all_units()
        if level == "code":
            return next((u for u in units if u["unit_id"].upper() == token.upper()), None)
        n = int(token)
        cands = [u for u in units if u["level"] == level]
        for u in cands:  # by display name ("Zone 1")
            if re.search(rf"\b{re.escape(level)}\s*0*{n}\b", u["name"].lower()):
                return u
        suffix = {"zone": "", "circle": "C", "division": "D", "subdivision": "S"}.get(level, "")
        matches = [u for u in cands if (u["unit_id"].upper() == f"Z{n}" if level == "zone" else u["unit_id"].upper().endswith(f"-{suffix}{n}"))]
        return matches[0] if len(matches) == 1 else None

    def org_by_name(self, text_: str) -> list[dict[str, Any]]:
        out = []
        for u in self._all_units():
            nm = u["name"].lower()
            if len(nm) >= 5 and nm in text_ and not re.fullmatch(r"(zone|circle|division|subdivision)\s*\d+", nm):
                out.append({**u})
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
}


def build(st: QueryState, ctx: sqlbuild.PlanCtx, db: Session) -> sqlbuild.Built:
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


def _error(code: str, message: str, hint: str | None = None) -> dict[str, Any]:
    return {"code": code, "message": message, "hint": hint}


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
        pr = parser.plan(question, prev, DbResolver(db), prev_ids)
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
