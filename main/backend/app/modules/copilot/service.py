"""Copilot conversation service — `answer()` is the Python API used by the REST/SSE router (and by tests / other modules).

    answer(db, user, message, session_id=None, *, emit=None, sim=None) -> dict   # the assistant message payload (also persisted)

Flow: rate-limit → persist user message → route (deterministic rules; optional LLM tool-calling first when a provider is configured)
→ run whitelisted tools through the permission/audit gate → compose an answer that carries provenance (sources, as-of time,
data class, method, tools used, mode) → persist + update the conversation context (last result, focus asset) for follow-ups.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from sqlalchemy import text

from app.core import audit
from app.core import settings_service as ss
from app.core.errors import ApiError, bad_request
from app.core.principal import Principal
from app.modules.ai.chat import store as chat_store
from app.modules.ai.llm import get_provider, mode_label
from app.modules.copilot import cards as C
from app.modules.copilot import intents, llm_path
from app.modules.copilot import t_grid, t_ops  # noqa: F401  (importing registers the tools)
from app.modules.copilot import tools as T
from app.modules.copilot.tools import ToolContext, ToolResult, clean

log = logging.getLogger("copilot")

EXAMPLES: list[tuple[str, str]] = [
    ("What is the current status of the grid?", "grid.status"),
    ("Show me all overloaded transformers", "grid.transformer_loading"),
    ("Which feeders have voltage violations?", "grid.voltage_violations"),
    ("Identify substations with abnormal power losses", "grid.losses"),
    ("What is the loading of the 11 kV feeders?", "grid.feeder_loading"),
    ("Show today's peak demand", "grid.peak_demand"),
    ("Which feeders experienced the maximum outages?", "outages.ranking"),
    ("Compare power consumption between yesterday and today", "grid.compare_energy"),
    ("Identify transformers operating above 90% capacity", "grid.transformer_loading"),
    ("Generate a report for all critical grid events", "report.critical_events"),
    ("What is the current solar generation?", "grid.solar"),
    ("Which substations are experiencing communication failures?", "grid.communication"),
    ("Investigate all critical grid issues and prepare an executive summary with recommended corrective actions", "ops.investigate"),
    ("How do I respond to a transformer overload?", "kb.search"),
    ("Show the top 10 feeders by energy consumption", "nlq.query"),
]

# --------------------------------------------------------------------------------------------- rate limit
_rl_lock = threading.Lock()
_rl: dict[int, deque] = defaultdict(deque)


def check_rate(user: Principal) -> None:
    limit = int(ss.get_setting("copilot.rate_limit_per_min", 30) or 30)
    now = time.monotonic()
    with _rl_lock:
        q = _rl[user.id]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= limit:
            raise ApiError(429, "rate_limited", f"Too many Copilot messages: the limit is {limit} per minute. Try again shortly.", headers={"Retry-After": "10"})
        q.append(now)


def reset_rate() -> None:
    with _rl_lock:
        _rl.clear()


# --------------------------------------------------------------------------------------------- conversation context
def _get_state(db, session_id: str) -> dict[str, Any]:
    from app.modules.ai.models import ChatSession

    s = db.get(ChatSession, session_id)
    return dict((s.state or {}).get("copilot") or {}) if s else {}


def _history(db, session_id: str, n: int = 24) -> list[dict[str, str]]:
    msgs = chat_store.messages(db, session_id, limit=200)
    out = [{"role": m.role, "content": m.content or ""} for m in msgs if m.role in ("user", "assistant") and m.content]
    return out[-n:-1] if out and out[-1]["role"] == "user" else out[-n:]


def help_result(user: Principal) -> ToolResult:
    allowed = {t.name for t in T.tools_for(user)}
    lines = ["I'm the grid Copilot. I answer from live platform data and I always show my sources. I can:"]
    caps = [("grid.status", "summarise the current state of the grid"), ("grid.transformer_loading", "list overloaded / highly loaded transformers"),
            ("grid.voltage_violations", "find voltage violations"), ("grid.losses", "rank energy losses"), ("outages.ranking", "analyse outages"),
            ("nlq.query", "answer any data question in plain English (tables and charts)"), ("kb.search", "look up procedures and definitions in the knowledge base"),
            ("ops.investigate", "start a multi-agent investigation (recommendations need a human approval)"), ("report.generate", "generate reports"), ("ops.loadflow", "run a load flow")]
    for tn, label in caps:
        if tn in allowed:
            lines.append(f"- {label}")
    lines.append("I cannot switch equipment or approve anything — approvals are made by authorised operators with the Approve/Reject buttons.")
    ex = [e for e, tn in EXAMPLES if tn in allowed][:6]
    return ToolResult(summary="\n".join(lines), followups=ex, sources=["copilot"], data_class="measured")


REFUSE = ("I can't do that. The Copilot can read data, run analyses and start investigations, but it never approves proposals, switches equipment or publishes to external systems. "
          "Recommendations from an investigation appear as proposal cards; an authorised operator (with the ai:approve permission) approves or rejects them with the buttons on the card — "
          "which uses the same approval API as the Agents page, and switching only ever executes on the simulator.")


def _explain(last: dict[str, Any]) -> ToolResult:
    ex = last.get("explain") or {}
    parts = []
    if ex.get("method"):
        parts.append(f"**Method:** {ex['method']}")
    if ex.get("sources"):
        parts.append("**Sources:** " + ", ".join(ex["sources"]))
    if ex.get("as_of"):
        parts.append(f"**Data as of:** {ex['as_of']}")
    if ex.get("data_class"):
        parts.append(f"**Data class:** {ex['data_class']}")
    if ex.get("sql"):
        parts.append("**Query used** (read-only, org-scope applied):\n```sql\n" + ex["sql"] + "\n```")
    if not parts:
        return ToolResult(status="empty", summary="I do not have method details stored for the previous answer.")
    return ToolResult(summary="Here is how the previous answer was produced.\n\n" + "\n\n".join(parts), sources=ex.get("sources") or [], data_class=ex.get("data_class") or "measured")


def _refine(ctx: ToolContext, last: dict[str, Any], refine: dict[str, Any]) -> ToolResult:
    rows = list(last.get("rows") or [])
    cols = list(last.get("columns") or [])
    title = last.get("title") or "Previous result"
    total = len(rows)
    notes: list[str] = []
    if refine.get("zone"):
        za = {"zone": refine["zone"]}
        if (bad := t_grid.resolve_zone_arg(ctx, za)) is not None:
            return bad
        refine = {**refine, "zone": za["zone"]}
        id_key = next((c["key"] for c in cols if c.get("link") == "asset"), None)
        ids = [r.get(id_key) for r in rows if id_key and r.get(id_key)]
        zm = t_grid.zone_map(ctx.db)
        org = {r[0]: r[1] for r in ctx.db.execute(text("SELECT asset_id, org_unit_id FROM assets WHERE asset_id = ANY(:ids)"), {"ids": ids}).all()} if ids else {}
        rows = [r for r in rows if t_grid.zone_match(refine["zone"], zm.get(org.get(r.get(id_key))))]
        notes.append(f"Filtered to {refine['zone']}: {len(rows)} of {total} row(s) remain.")
    if refine.get("top_n"):
        rows = rows[: int(refine["top_n"])]
        notes.append(f"Showing the first {len(rows)} row(s).")
    if not rows:
        return ToolResult(status="empty", summary=f"No rows remain after applying that filter to '{title}'.", notes=notes, sources=["previous result"], context={**last, "rows": []})
    cards = [C.table_card(title + (f" — {refine['zone']}" if refine.get("zone") else ""), cols, rows)]
    chart = refine.get("chart")
    if chart != "table":
        num = next((c for c in cols if str(c.get("format", "")).startswith(("float", "int")) and c["key"] not in ("rank",)), None)
        idc = next((c for c in cols if c.get("link") == "asset"), cols[0] if cols else None)
        if num and idc:
            opt = C.bar_option([str(r.get(idc["key"])) for r in rows[:30]], [r.get(num["key"]) for r in rows[:30]], name=num["label"])
            if chart == "line":
                opt["series"][0]["type"] = "line"
            if chart == "pie":
                opt = {"tooltip": {"trigger": "item"}, "series": [{"type": "pie", "radius": "60%", "data": [{"name": str(r.get(idc["key"])), "value": r.get(num["key"])} for r in rows[:20]]}]}
            cards.append(C.chart_card(num["label"] + " by " + idc["label"], opt, chart or "bar"))
    ids2 = [r.get(c["key"]) for r in rows for c in cols if c.get("link") == "asset" and r.get(c["key"])]
    return ToolResult(summary=" ".join(notes) or f"{len(rows)} row(s).", cards=cards, assets=[{"asset_id": i, "asset_type": None, "name": None} for i in ids2[:60]], notes=[], sources=["previous result"],
                      data={"rows": len(rows)}, context={**last, "rows": rows, "asset_ids": ids2}, data_class="measured", method="Filter applied to the previous answer's rows (no new query).")


# --------------------------------------------------------------------------------------------- the main entry point
def answer(db, user: Principal, message: str, session_id: Optional[str] = None, *, emit: Optional[Callable[[str, dict[str, Any]], None]] = None, sim: Any = None,
           _skip_rate: bool = False) -> dict[str, Any]:
    msg = clean(message, 2000)
    if not msg:
        raise bad_request("The message is empty.", "empty_message")
    if not _skip_rate:
        check_rate(user)
    sess = chat_store.get_or_create(db, user, session_id, "copilot", title=msg[:60])
    if sess.title == "New conversation":
        sess.title = msg[:60]
    um = chat_store.add_message(db, sess.id, "user", message[:4000])
    db.commit()
    sid = sess.id
    em = emit or (lambda k, p: None)
    em("meta", {"session_id": sid, "user_message_id": um.id})
    ctx = ToolContext(db=db, user=user, session_id=sid, emit=em, sim=sim)
    state = _get_state(db, sid)
    t0 = time.perf_counter()
    em("status", {"text": "Understanding the question…"})
    provider = get_provider()
    use_llm = bool(provider.available and ss.get_setting("copilot.llm_enabled", True) and str(ss.get_setting("ai.nlq_mode", "auto") or "auto") != "deterministic")
    intent = intents.route(msg, state, orgs=_org_units(db))
    mode, res = "deterministic", None
    if use_llm and intent.name not in ("refuse_action", "help"):
        em("status", {"text": f"Asking {provider.model or provider.name} to plan tool calls…"})
        res = llm_path.run(ctx, msg, _history(db, sid), provider)
        mode = "llm" if res is not None else "llm+fallback"
        if res is not None:
            intent = intents.Intent("llm", reason="LLM tool-calling")
    if res is None:
        em("status", {"text": f"Routing: {intent.reason or intent.name}"})
        res = _dispatch(ctx, intent, msg, state)
    am = _persist(db, ctx, sess, user, msg, intent, res, mode, provider, state, t0)
    em("done", am)
    return am


def _org_units(db: Any) -> list[dict[str, Any]]:
    """Org units for name/ordinal resolution in the intent router ("Zone 1", "Pune Zone", "in Baramati")."""
    try:
        return [{"id": r[0], "unit_id": r[1], "name": r[2], "level": r[3]} for r in db.execute(text("SELECT id, unit_id, name, level FROM org_units")).all()]
    except Exception:  # noqa: BLE001 — routing must never fail because of the org tree
        db.rollback()
        return []


def _dispatch(ctx: ToolContext, intent: intents.Intent, msg: str, state: dict[str, Any]) -> ToolResult:
    n = intent.name
    if n == "help":
        return help_result(ctx.user)
    if n == "refuse_action":
        return ToolResult(ok=True, status="denied", summary=REFUSE, sources=["copilot policy"], followups=["Show pending approvals"])
    if n == "clarify":
        return ToolResult(status="clarify", summary="I'm not sure what you're asking. I can answer questions about the grid's state, overloads, voltage, losses, outages, energy, reports, procedures — or investigate an asset.",
                          followups=[e for e, tn in EXAMPLES if tn in {t.name for t in T.tools_for(ctx.user)}][:5])
    if n == "unsupported_period":
        have = ""
        try:
            r = ctx.db.execute(text("SELECT min(ts), max(ts) FROM telemetry WHERE asset_id = (SELECT asset_id FROM telemetry_latest ORDER BY ts DESC LIMIT 1)")).first()
            if r and r[0]:
                have = f" The platform currently holds telemetry from {t_grid.ist(r[0])} to {t_grid.ist(r[1])}."
        except Exception:  # noqa: BLE001
            ctx.db.rollback()
        return ToolResult(status="clarify", summary="I can't answer for a specific calendar date, so I won't substitute another period. My data tools work with today, yesterday, the last 24 hours or the last N days/weeks." + have
                          + " Ask for one of those, or use the Reports page for a custom date range.", sources=["copilot policy"], followups=["Show today's peak demand", "What was the peak demand in the last 24 hours?"])
    if n == "explain_last":
        return _explain(state.get("last") or {})
    if n == "refine_last":
        return _refine(ctx, state.get("last") or {}, intent.refine or {})
    res = T.run_tool(ctx, intent.tool or "", intent.args)
    # graceful fallbacks, never inventing: NLQ could not parse → try the knowledge base once
    if n == "nlq" and res.status == "clarify":
        kb = T.run_tool(ctx, "kb.search", {"query": msg})
        if kb.status == "ok":
            return kb
    if n == "knowledge" and res.status == "empty":
        res.summary = "I couldn't find that in the knowledge base, and it isn't a question I can answer from platform data. " + (
            "Try asking about the grid's state (e.g. 'What is the current status of the grid?') or a data question such as 'Show the top 10 feeders by energy consumption'.")
        res.followups = [e for e, tn in EXAMPLES if tn in {t.name for t in T.tools_for(ctx.user)}][:4]
    return res


def _persist(db, ctx: ToolContext, sess, user: Principal, msg: str, intent: intents.Intent, res: ToolResult, mode: str, provider, state: dict[str, Any], t0: float) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    sources = list(dict.fromkeys(res.sources))
    answer_text = res.summary
    notes = list(res.notes)
    if intent.focus_assumed:
        notes.insert(0, f"I took \"it\" to mean {intent.focus_assumed} (the main asset in my previous answer).")
    cards = list(res.cards)
    if res.assets and not any(c.get("type") == "assets" for c in cards):
        cards.append(C.assets_card(res.assets))
    label = mode_label(provider) if mode != "deterministic" else "Deterministic engine"
    if mode == "llm+fallback":
        label = mode_label(provider) + " → deterministic fallback"
    prov = {"sources": sources, "as_of": res.as_of, "data_class": res.data_class, "method": res.method, "tools": [{"tool": t["tool"], "status": t["status"], "duration_ms": t["duration_ms"]} for t in ctx.trace],
            "generated_at": now.isoformat(), "mode": mode, "mode_label": label, "intent": intent.name, "total_ms": round((time.perf_counter() - t0) * 1000, 1)}
    payload: dict[str, Any] = {"answer": answer_text, "status": res.status, "ok": res.ok, "intent": intent.name, "cards": C.jsonable(cards), "notes": notes, "followups": res.followups[:6], "provenance": C.jsonable(prov),
                               "tool_calls": C.jsonable(ctx.trace), "mode": mode, "mode_label": label, "error": res.error}
    am = chat_store.add_message(db, sess.id, "assistant", answer_text, payload)
    db.execute(text("UPDATE copilot_tool_calls SET message_id = :m WHERE session_id = :s AND message_id IS NULL"), {"m": am.id, "s": sess.id})
    # ---- remember context for follow-ups (merge into the CURRENT stored state: tools may have added keys during this turn, e.g. the hidden NLQ session id)
    from app.modules.ai.models import ChatSession

    s2 = db.get(ChatSession, sess.id)
    new = dict((s2.state or {}).get("copilot") or {})
    ids =[a["asset_id"] for a in res.assets if a.get("asset_id")] or list((res.context or {}).get("asset_ids") or [])
    asked = intents.asset_ids(msg)
    if asked:
        new["focus_asset"] = asked[0]
    elif ids:
        new["focus_asset"] = ids[0]
    if res.context or res.cards:
        ctxd = dict(res.context or {})
        rows = ctxd.get("rows")
        last = {"intent": intent.name, "tool": intent.tool, "source": ctxd.get("source") or ("native" if rows else intent.name), "title": ctxd.get("title"), "columns": ctxd.get("columns"),
                "rows": (rows or [])[:200] if ctxd.get("source") != "nlq" else [], "asset_ids": ids[:60], "run_id": ctxd.get("run_id"),
                "explain": {"method": res.method, "sources": sources, "as_of": res.as_of, "data_class": res.data_class, "sql": (res.data or {}).get("sql")}}
        new["last"] = C.jsonable(last)
    st = dict(s2.state or {})
    st["copilot"] = new
    s2.state = st
    audit.record(db, user, "copilot.answer", "chat_session", sess.id, detail={"message": msg[:300], "intent": intent.name, "status": res.status, "mode": mode,
                                                                           "tools": [t["tool"] for t in ctx.trace], "total_ms": prov["total_ms"]}, outcome="success" if res.ok else "failure")
    db.commit()
    return {"session_id": sess.id, "message_id": am.id, **payload}


# --------------------------------------------------------------------------------------------- suggestions / status
def suggestions(user: Principal) -> list[dict[str, Any]]:
    allowed = {t.name: t for t in T.tools_for(user)}
    out = []
    for text_, tn in EXAMPLES:
        t = allowed.get(tn)
        out.append({"text": text_, "tool": tn, "available": t is not None, "requires": None if t else list(T.REGISTRY[tn].perms_any) if tn in T.REGISTRY else None})
    return out


def status(user: Principal) -> dict[str, Any]:
    p = get_provider()
    return {"mode": "llm" if (p.available and ss.get_setting("copilot.llm_enabled", True)) else "deterministic", "mode_label": mode_label(p), "llm": p.describe(),
            "tools": [{"name": t.name, "kind": t.kind, "description": t.description} for t in T.tools_for(user)],
            "denied_tools": [{"name": t.name, "requires_any": list(t.perms_any)} for t in T.REGISTRY.values() if not T.allowed(user, t)],
            "can_approve": user.has("ai:approve"), "can_run_agents": user.has("ai:agents:run"), "rate_limit_per_min": int(ss.get_setting("copilot.rate_limit_per_min", 30) or 30)}
