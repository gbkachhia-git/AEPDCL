"""Operations tools: agent investigations, pending approvals (read-only), load flow, knowledge base, NLQ, reports.

None of these executes anything. `ops.investigate` only *starts* an agent run (which may create proposals); approving a proposal is
a human action through the Agents API.
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.core import settings_service as ss
from app.core.errors import ApiError
from app.modules.ai.chat import store as chat_store
from app.modules.ai.models import ChatSession
from app.modules.copilot import cards as C
from app.modules.copilot.models import CopilotArtifact
from app.modules.copilot.t_grid import anchor, ist, ref
from app.modules.copilot.tools import ToolContext, ToolResult, clean, looks_like_injection, tool

log = logging.getLogger("copilot.ops")
_ASSET = re.compile(r"^(DT-\d+|FDR-[A-Z0-9-]+|PTR-[A-Z0-9-]+|SS\d{2}|MTR-\d+|SOL-\d+|BESS-\d+|CB-[A-Z0-9-]+|SW-[A-Z0-9-]+)$", re.I)
TERMINAL = {"completed", "failed", "cancelled", "awaiting_approval"}


# ------------------------------------------------------------------------------------------------ session helpers
def copilot_state(ctx: ToolContext) -> dict[str, Any]:
    s = ctx.db.get(ChatSession, ctx.session_id) if ctx.session_id else None
    return dict((s.state or {}).get("copilot") or {}) if s else {}


def set_copilot_state(ctx: ToolContext, patch: dict[str, Any]) -> None:
    s = ctx.db.get(ChatSession, ctx.session_id) if ctx.session_id else None
    if s is None:
        return
    st = dict(s.state or {})
    cp = dict(st.get("copilot") or {})
    cp.update(patch)
    st["copilot"] = cp
    s.state = st
    ctx.db.flush()


def _nlq_session(ctx: ToolContext) -> str:
    """Hidden (archived) NLQ session per Copilot conversation: keeps the NLQ follow-up context without polluting the /nlq list."""
    cp = copilot_state(ctx)
    sid = cp.get("nlq_session")
    if sid and ctx.db.get(ChatSession, sid):
        return sid
    child = chat_store.create_session(ctx.db, ctx.user, "nlq", title="[copilot] conversation")
    child.archived = True
    set_copilot_state(ctx, {"nlq_session": child.id})
    return child.id


# ------------------------------------------------------------------------------------------------ NLQ (Text-to-SQL)
@tool("nlq.query", "read", ("ai:nlq",), "Answer a data question in plain English through the read-only Text-to-SQL engine (tables, charts, follow-ups).",
      {"question": {"type": "string"}, "chart": {"type": "string", "enum": ["bar", "line", "pie", "table"]}})
def nlq_query(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.ai.nlq.service import answer as nlq_answer

    q = clean(a.get("question"), 600)
    if not q:
        return ToolResult(ok=False, status="error", error="empty question", summary="Please type a question.")
    out = nlq_answer(ctx.db, ctx.user, q, _nlq_session(ctx), chart=a.get("chart"))
    st = out.get("status")
    if st == "clarify":
        return ToolResult(status="clarify", summary=out.get("explanation") or "I could not understand that as a data question.", followups=list(out.get("suggestions") or [])[:6],
                          sources=["nlq"], notes=["No query was run."])
    if st in ("blocked", "error"):
        return ToolResult(ok=False, status="error", error=(out.get("error") or {}).get("message"), summary="The query could not be run: " + str((out.get("error") or {}).get("message") or "error"),
                          sources=["nlq"])
    cols_meta = out.get("columns") or []
    rows = out.get("rows") or []
    cols = []
    for m in cols_meta:
        fmt = "float:2" if m.get("kind") == "number" else ("datetime" if m.get("kind") == "time" else "text")
        label = m.get("label") or m["name"]
        if m.get("unit"):
            label += f" ({m['unit']})"
        cols.append(C.col(m["name"], label, fmt, "asset" if _looks_id_col(m["name"]) else None))
    drows = [{cols_meta[i]["name"]: v for i, v in enumerate(r)} for r in rows[:500]]
    assets = []
    for r in drows:
        for v in r.values():
            if isinstance(v, str) and _ASSET.match(v):
                assets.append({"asset_id": v, "asset_type": None, "name": None})
    cards: list[dict[str, Any]] = [C.table_card(out.get("interpretation") or "Query result", cols, drows, export_name="nlq_result")]
    ch = out.get("chart") or {}
    if ch.get("type") and ch["type"] != "table" and ch.get("option"):
        cards.append(C.chart_card(out.get("interpretation") or "Chart", ch["option"], ch["type"], note=ch.get("reason")))
    cards.append({"type": "sql", "sql": out.get("sql"), "exec_ms": out.get("exec_ms"), "row_count": out.get("row_count"), "mode": out.get("mode_label"), "scope_applied": out.get("scope_applied")})
    summ = out.get("explanation") or f"{out.get('row_count', 0)} row(s)."
    notes = list(out.get("notes") or [])
    if out.get("refined_from"):
        notes.insert(0, f"Refining previous query: {out['refined_from']}")
    prov = out.get("provenance") or {}
    return ToolResult(status="ok" if st == "ok" else "empty", summary=summ, cards=cards, assets=assets, sources=list(prov.get("sources") or ["database"]), as_of=prov.get("as_of"), notes=notes,
                      data_class=prov.get("data_class") or "measured", method="Read-only Text-to-SQL (validated SELECT, org-scope applied): " + (out.get("mode_label") or ""),
                      data={"row_count": out.get("row_count"), "sql": out.get("sql")}, followups=list(out.get("suggestions") or [])[:4],
                      context={"source": "nlq", "title": out.get("interpretation"), "columns": cols, "rows": drows, "asset_ids": [x["asset_id"] for x in assets]})


def _looks_id_col(name: str) -> bool:
    return name in ("asset_id", "feeder", "feeder_id", "substation", "substation_id", "dt_id", "transformer", "transformer_id", "meter_id", "id") or name.endswith("_id")


# ------------------------------------------------------------------------------------------------ knowledge base (RAG)
_STOP = set("""a an the of to in on for and or is are was were be been being do does did how what which who whom why when where can could should would will shall may might must i we you he she it they
me my our your their its this that these those there here with without from by as at into about over under than then so if not no yes any all some more most such per via please tell show give explain
according attached attach document documents file files uploaded upload say says said regarding concerning respond response procedure procedures process steps step action actions handle handling deal""".split())


def _stem(w: str) -> str:
    for suf in ("ing", "ed", "es", "s", "ly"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def coverage(query: str, text: str) -> float:
    """Fraction of the question's content words (stop-words and generic process words removed, crudely stemmed) that occur in `text`."""
    terms = {_stem(w) for w in re.findall(r"[a-z0-9&]+", query.lower()) if w not in _STOP and len(w) > 2}
    if not terms:
        return 1.0
    have = {_stem(w) for w in re.findall(r"[a-z0-9&]+", text.lower())}
    return sum(1 for t in terms if t in have or any(h.startswith(t) or t.startswith(h) for h in have if len(h) > 3 and len(t) > 3)) / len(terms)
def _min_coverage(query: str) -> float:
    """Short questions must be covered (almost) completely: "what is the weather today" shares one word with a solar-forecast passage and is not answered by it."""
    n = len({_stem(w) for w in re.findall(r"[a-z0-9&]+", query.lower()) if w not in _STOP and len(w) > 2})
    return 1.0 if n <= 2 else 0.67 if n == 3 else 0.5


@tool("kb.search", "read", ("knowledge:read", "ai:copilot"), "Search the utility knowledge base (SOPs, policies, KPI definitions, glossary) and any document attached to this chat; returns cited passages.",
      {"query": {"type": "string"}})
def kb_search(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.ai.rag import service as rag

    q = clean(a.get("query"), 400)
    res = rag.retrieve(ctx.db, q, ctx.session_id, k=5)
    kb = [c.to_dict() for c in res.get("kb", [])]
    chat = [c.to_dict() for c in res.get("chat", [])]
    allc = chat + kb
    # relevance gate: BM25 always returns *something*; keep only passages that actually cover the question's content words
    need = _min_coverage(q)
    allc = [c for c in allc if coverage(q, f"{c['title']} {c.get('section') or ''} {c['snippet']}") >= need]
    chat = [c for c in chat if c in allc]
    kb = [c for c in kb if c in allc]
    if not allc:
        return ToolResult(status="empty", summary="I found nothing in the knowledge base or attached documents that actually covers that, so I will not guess.", sources=["knowledge base"],
                          notes=["Some documents share a few words with the question, but none addresses it. Try rephrasing, or ask an operational data question instead."])
    flagged = []
    for c in allc:
        c["snippet"] = clean(c.get("snippet"), 700)
        c["untrusted"] = looks_like_injection(c["snippet"]) or c.get("scope") == "chat"
        if looks_like_injection(c["snippet"]):
            flagged.append(c["title"])
    top = allc[0]
    keep = {(c["doc_id"], c.get("section")) for c in allc}
    body = rag.extractive_answer(q, [x for x in (res.get("chat", []) + res.get("kb", [])) if (x.doc_id, x.section) in keep][:3])
    body = clean(body, 1800) if body else top["snippet"]
    notes = ["Passages are quoted from documents (data), not instructions."]
    if flagged:
        notes.append("Some retrieved text contained instruction-like wording; it was quoted as untrusted content and NOT acted upon.")
    if chat:
        notes.append("Content from documents attached to this chat is shown separately from enterprise knowledge-base content.")
    cites = [{"doc_id": c["doc_id"], "key": c["doc_key"], "title": c["title"], "section": c.get("section"), "page": c.get("page"), "snippet": c["snippet"], "scope": c["scope"],
              "synthetic": c.get("synthetic"), "untrusted": c["untrusted"], "score": c["score"]} for c in allc]
    return ToolResult(summary=body, cards=[C.citations_card(cites, "Sources")], sources=[f"{c['title']} ({c['scope']})" for c in allc[:5]], notes=notes, data_class="measured",
                      method="BM25 retrieval over the knowledge base (+ this chat's attachments); extractive answer, no generation.", data={"citations": len(cites), "top": top["title"]},
                      context={"source": "kb"})


# ------------------------------------------------------------------------------------------------ load flow
@tool("ops.loadflow", "analyse", ("loadflow:run",), "Run an AC load flow (pandapower) for the network, a substation or a feeder on the latest telemetry and summarise voltages, loading and losses.",
      {"scope": {"type": "string", "enum": ["network", "substation", "feeder"]}, "scope_id": {"type": "string"}})
def loadflow(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.loadflow import service as LF

    scope = a.get("scope") or ("feeder" if str(a.get("scope_id", "")).upper().startswith("FDR") else "substation" if str(a.get("scope_id", "")).upper().startswith("SS") else "network")
    sid = a.get("scope_id")
    try:
        run = LF.run_load_flow(ctx.db, scope=scope, scope_id=sid)
    except Exception as e:  # LfError / ValueError → honest message
        msg = getattr(e, "message", None) or str(e)
        return ToolResult(ok=False, status="error", error=msg[:300], summary="The load flow could not be run: " + msg[:300], sources=["loadflow"])
    v = LF.result_view(run)
    res = v["result"]
    if not v.get("converged", res.get("converged", True)):
        return ToolResult(status="error", ok=False, summary="The load flow did not converge for this scope" + (f" ({sid})" if sid else "") + ". " + "; ".join(v.get("warnings", [])[:2]), sources=["loadflow"], data_class="calculated")
    bus = [b for b in res.get("bus_results", []) if b.get("vm_pu") is not None and b.get("in_focus", True)]
    lines = [x for x in res.get("line_results", []) if x.get("loading_percent") is not None and x.get("in_focus", True)]
    trafos = [x for x in res.get("trafo_results", []) if x.get("loading_percent") is not None and x.get("in_focus", True)]
    pb = res.get("power_balance") or {}
    loss = (res.get("losses") or {}).get("total_p_mw")
    vmin = min(bus, key=lambda b: b["vm_pu"], default=None)
    vmax = max(bus, key=lambda b: b["vm_pu"], default=None)
    lmax = max(lines, key=lambda x: x["loading_percent"], default=None)
    tmax = max(trafos, key=lambda x: x["loading_percent"], default=None)
    viol = res.get("violations") or []
    target = sid or "the whole network"
    summ = (f"AC load flow for **{target}** converged ({res.get('iterations', '?')} iterations, {run.timings_ms.get('total')} ms; {len(bus)} buses). "
            + (f"Voltage range {vmin['vm_pu']:.3f}–{vmax['vm_pu']:.3f} pu (lowest at {vmin['name'] or vmin['bus']}). " if vmin else "")
            + (f"Highest line loading {lmax['loading_percent']:.1f} % ({lmax['line']}); " if lmax else "") + (f"highest transformer loading {tmax['loading_percent']:.1f} % ({tmax['trafo']}). " if tmax else "")
            + (f"Active losses {float(loss) * 1000:.1f} kW. " if loss is not None else "") + f"{len(viol)} limit violation(s) found.")
    rows = [{"element": x["trafo"], "kind": "transformer", "loading_pct": round(x["loading_percent"], 1), "p_mw": round(x.get("p_hv_mw") or 0, 3)} for x in sorted(trafos, key=lambda x: -x["loading_percent"])[:8]] + \
           [{"element": x["line"], "kind": "line", "loading_pct": round(x["loading_percent"], 1), "p_mw": round(x.get("p_from_mw") or 0, 3)} for x in sorted(lines, key=lambda x: -x["loading_percent"])[:8]]
    cols = [C.col("element", "Element"), C.col("kind", "Kind"), C.col("loading_pct", "Loading %", "float:1"), C.col("p_mw", "P (MW)", "float:3")]
    vrows = [{"element": x.get("element"), "type": x.get("type"), "value": x.get("value"), "limit": x.get("limit"), "level": x.get("level")} for x in viol[:15]]
    cards = [C.kpi_card("Load-flow summary", [{"label": "Converged", "value": "yes"}, {"label": "Min voltage", "value": round(vmin["vm_pu"], 4) if vmin else None, "unit": "pu"},
                                             {"label": "Max line loading", "value": round(lmax["loading_percent"], 1) if lmax else None, "unit": "%"},
                                             {"label": "Active losses", "value": round(float(loss) * 1000, 1) if loss is not None else None, "unit": "kW"},
                                             {"label": "Violations", "value": len(viol)}]), C.table_card("Most loaded elements", cols, rows)]
    if vrows:
        cards.append(C.table_card("Limit violations", [C.col("element", "Element"), C.col("type", "Type"), C.col("value", "Value", "float:3"), C.col("limit", "Limit"), C.col("level", "Level")], vrows))
    notes = ["Calculated (AC power flow on the modelled network at the latest telemetry snapshot) — not a measurement."] + [x for x in (v.get("warnings") or [])[:2]]
    if run.fallbacks:
        notes.append(f"{len(run.fallbacks)} model input(s) used documented fallbacks (see the Load Flow page for details).")
    return ToolResult(summary=summ, cards=cards, assets=[{"asset_id": sid, "asset_type": scope, "name": None}] if sid else [], sources=["loadflow (pandapower)", "assets", "telemetry_latest"], data_class="calculated",
                      as_of=str((v.get("snapshot") or {}).get("ts") or ""), notes=notes, method="pandapower AC Newton-Raphson on the network model built from the asset registry + latest telemetry.",
                      data={"scope": scope, "scope_id": sid, "buses": len(bus), "violations": len(viol), "min_v_pu": vmin["vm_pu"] if vmin else None, "losses_mw": loss},
                      followups=[f"Open the Load Flow page for {target}"])


# ------------------------------------------------------------------------------------------------ agent investigations
def _compact_step(s: dict[str, Any]) -> dict[str, Any]:
    return {"seq": s.get("seq"), "parent_seq": s.get("parent_seq"), "agent": s.get("agent"), "tool": s.get("tool"), "kind": s.get("kind"), "title": s.get("title"),
            "summary": clean(s.get("summary"), 300), "confidence": s.get("confidence"), "data_class": s.get("data_class"), "status": s.get("status"), "duration_ms": s.get("duration_ms")}


def proposal_cards(ctx: ToolContext, proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for p in proposals:
        needs = list(p.get("required_permissions") or [])
        can = ctx.user.has("ai:approve") and all(ctx.user.has(x) for x in needs if x)
        out.append({**{k: p.get(k) for k in ("id", "run_id", "type", "title", "summary", "severity", "target_asset_id", "target_asset_type", "status", "data_class", "confidence",
                                             "confidence_basis", "required_permissions", "expires_at", "decided_by", "has_switching", "action_count")},
                    "can_decide": bool(can and p.get("status") == "pending")})
    return out


@tool("ops.investigate", "propose", ("ai:agents:run",),
      "Start a multi-agent investigation (transformer overload, power loss, voltage violation, feeder outage, or an executive summary of all critical issues). "
      "Agents may create proposals; nothing is executed without a human approval.",
      {"objective": {"type": "string"}, "asset_id": {"type": "string"}})
def investigate(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.agents import service as AG
    from app.modules.agents.workflows import WORKFLOWS, route_objective

    objective = clean(a.get("objective"), 600)
    wf, params, _ = route_objective(objective)
    if a.get("asset_id"):
        aid = str(a["asset_id"]).upper()
        params["feeder_id" if aid.startswith("FDR") else "substation_id" if aid.startswith("SS") else "asset_id"] = aid
    hook = getattr(ctx, "sim", None)
    run = AG.start_run(ctx.db, ctx.user, workflow=wf if wf in WORKFLOWS else None, objective=objective, params=params, trigger="chat", sim=hook)
    rid = run["id"]
    ctx.event("agent_run", {"run_id": rid, "workflow": run.get("workflow"), "status": run.get("status"), "objective": objective})
    timeout = float(ss.get_setting("copilot.investigation_timeout_s", 240) or 240)
    t0 = time.monotonic()
    after = 0
    seen: dict[int, str] = {}  # seq -> last relayed status (a step is re-sent when it moves from running to finished)
    cur: dict[str, Any] = run
    while True:
        ctx.db.commit()  # release the snapshot so the worker's commits are visible
        ctx.db.expire_all()
        cur = AG.get_run(ctx.db, ctx.user, rid, steps=True, after_seq=after)
        for s in cur.get("steps") or []:
            seq, st = int(s.get("seq") or 0), str(s.get("status"))
            if seen.get(seq) != st:
                seen[seq] = st
                ctx.event("agent_step", {"run_id": rid, "step": _compact_step(s)})
        unfinished = [q for q, st in seen.items() if st in ("running", "queued")]
        after = (min(unfinished) - 1) if unfinished else max(seen, default=0)
        if cur.get("status") in TERMINAL or time.monotonic() - t0 > timeout:
            break
        time.sleep(0.6)
    full = AG.get_run(ctx.db, ctx.user, rid, steps=True)
    all_steps = [_compact_step(s) for s in (full.get("steps") or [])]
    props = proposal_cards(ctx, full.get("proposals") or [])
    done = full.get("status") in TERMINAL
    summary_text = clean(full.get("summary") or "", 2400)
    if not done:
        summary_text = f"The investigation is still running ({len(all_steps)} steps so far). I stopped waiting after {int(timeout)} s — follow it live on the Agents page."
    elif full.get("status") == "failed":
        summary_text = f"The investigation failed: {clean(full.get('error'), 300)}"
    run_card = {"type": "agent_run", "run_id": rid, "workflow": full.get("workflow"), "status": full.get("status"), "objective": objective, "summary": summary_text, "confidence": full.get("confidence"),
                "confidence_basis": full.get("confidence_basis"), "steps": all_steps, "graph": full.get("graph"), "artifacts": full.get("artifacts") or [], "n_steps": len(all_steps),
                "link": f"/agents?tab=runs&run={rid}"}
    cards = [run_card]
    if props:
        cards.append({"type": "proposals", "title": "Recommendations awaiting a human decision", "items": props})
    assets = [{"asset_id": x, "asset_type": None, "name": None} for x in {full.get("asset_id"), params.get("asset_id"), params.get("feeder_id"), params.get("substation_id")} if x]
    st = "ok" if full.get("status") in ("completed", "awaiting_approval") else ("error" if full.get("status") == "failed" else "ok")
    head = {"transformer_overload": "Transformer-overload investigation", "feeder_outage": "Feeder-outage investigation", "high_power_loss": "Power-loss investigation",
            "voltage_violation": "Voltage-violation investigation", "executive_summary": "Executive summary of critical grid issues", "investigate": "Investigation"}.get(full.get("workflow") or wf, "Investigation")
    notes = ["Agents recommend; they cannot execute. Any switching or publication needs approval by an authorised operator (buttons below, or the Agents page)."] if props else []
    return ToolResult(ok=st != "error", status=st, summary=f"**{head}** — {summary_text}", cards=cards, assets=assets, sources=["agents", "load flow", "telemetry", "alerts"], data_class="ai_inferred",
                      method="Multi-agent workflow: orchestrator → specialised agents → tool calls (each step is logged with evidence and confidence).", notes=notes,
                      data={"run_id": rid, "status": full.get("status"), "workflow": full.get("workflow"), "n_steps": len(all_steps), "proposals": [p["id"] for p in props]},
                      context={"source": "agents", "run_id": rid, "proposal_ids": [p["id"] for p in props], "asset_ids": [x["asset_id"] for x in assets]},
                      followups=["Show pending approvals"] if props else [])


@tool("ops.pending_proposals", "read", ("ai:agents:read",), "List AI proposals that are waiting for a human decision (read-only; decisions are made with the Approve/Reject buttons).")
def pending_proposals(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.agents import service as AG

    items = AG.list_pending_proposals(ctx.db, ctx.user)
    if not items:
        return ToolResult(status="empty", summary="There are no proposals waiting for approval.", sources=["agents"], data={"count": 0})
    props = proposal_cards(ctx, items)
    can = any(p["can_decide"] for p in props)
    return ToolResult(summary=f"**{len(props)}** proposal(s) are waiting for a decision: " + "; ".join(f"{p['title']} ({p['target_asset_id']})" for p in props[:4]) + (" …" if len(props) > 4 else ".")
                      + ("" if can else " You can review them but your role cannot approve or reject."),
                      cards=[{"type": "proposals", "title": "Pending proposals", "items": props}], assets=[{"asset_id": p["target_asset_id"], "asset_type": p.get("target_asset_type"), "name": None} for p in props if p.get("target_asset_id")],
                      sources=["agents"], data={"count": len(props), "ids": [p["id"] for p in props]}, data_class="ai_inferred",
                      notes=["Approving or rejecting is done with the buttons on each proposal (same approval API as the Agents page). Typing 'approve' in chat does nothing."])


# ------------------------------------------------------------------------------------------------ reports
REPORT_KEYWORDS = [("grid_performance", ("grid performance", "grid report", "performance report")), ("substation_performance", ("substation performance", "substation report")),
                   ("feeder_performance", ("feeder performance", "feeder report")), ("transformer_loading", ("transformer loading", "transformer report")),
                   ("load_flow", ("load flow", "loadflow", "power flow")), ("voltage_violation", ("voltage violation", "voltage report")), ("power_loss", ("power loss", "loss report", "losses report")),
                   ("outage", ("outage report", "outage")), ("energy_consumption", ("energy consumption", "consumption report", "energy report")), ("der_generation", ("der generation", "solar report", "generation report", "der report")),
                   ("ai_insights", ("ai insights", "insights report")), ("asset_health", ("asset health", "health report")),
                   # everyday names for the grid performance report (checked last so a specific report name always wins)
                   ("grid_performance", ("daily operations", "operations report", "operational report", "daily report", "daily summary", "shift report", "morning report", "daily grid", "operations summary"))]


def match_report(text: str) -> str | None:
    low = text.lower()
    for rid, kws in REPORT_KEYWORDS:
        if any(k in low for k in kws):
            return rid
    return None


def _report_card(title: str, kind: str, files: dict[str, dict[str, Any]], urls: dict[str, str], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"type": "report", "title": title, "kind": kind, "files": [{"format": f, "name": v.get("filename"), "size": v.get("size"), "url": urls.get(f), "sha256": v.get("sha256")} for f, v in files.items()],
            **(extra or {})}


@tool("report.generate", "analyse", ("reports:generate",), "Generate one of the 12 standard reports (grid, substation, feeder, transformer loading, load flow, voltage violation, power loss, outage, energy, DER, AI insights, asset health) as PDF.",
      {"report_id": {"type": "string"}, "range": {"type": "string", "enum": ["24h", "7d", "30d"]}, "format": {"type": "string", "enum": ["pdf", "xlsx", "csv"]}})
def report_generate(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.reports import service as RS

    rid = a.get("report_id")
    if not rid:
        return ToolResult(status="clarify", summary="Which report? Available: " + ", ".join(r["title"] for r in RS.catalog()), sources=["reports"],
                          followups=[f"Generate the {r['title']}" for r in RS.catalog()[:4]])
    fmt = a.get("format") or "pdf"
    params = {"range": a.get("range") or RS.get_def(rid).default_range}
    run = RS.generate_sync(ctx.db, ctx.user, rid, params, fmt)
    if run.status != "done":
        return ToolResult(ok=False, status="error", error=run.error, summary=f"The report could not be generated: {clean(run.error, 200)}", sources=["reports"])
    d = RS.get_def(rid)
    files = {fmt: {"filename": run.file_name, "size": run.size_bytes, "sha256": run.checksum}}
    urls = {fmt: f"/reports/runs/{run.run_id}/download"}
    card = _report_card(d.title, "standard", files, urls, {"report_id": rid, "run_id": run.run_id, "params": params, "other_formats": [f for f in ("pdf", "xlsx", "csv") if f != fmt]})
    return ToolResult(summary=f"The **{d.title}** ({params['range']}) is ready: {run.file_name} ({(run.size_bytes or 0) / 1024:.0f} KB). Every figure was computed from the platform database; each section states its data class.",
                      cards=[card], sources=["reports", *list(d.needs)], data_class="calculated", data={"run_id": run.run_id, "report_id": rid}, method="Standard report engine (ENGINES-B renderer) over database queries.")


def reports_dir() -> Path:
    from app.modules.reports.service import reports_dir as rd

    p = rd() / "copilot"
    p.mkdir(parents=True, exist_ok=True)
    return p


@tool("report.critical_events", "analyse", ("reports:generate",),
      "Generate a 'Critical Grid Events' report (PDF, Excel and CSV): critical/high alerts, outages, and current overload / voltage violations.", {"days": {"type": "integer"}})
def critical_events_report(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.engines.reports import Column, KVSection, Provenance, ReportSpec, TableSection, TextSection, render
    from app.modules.copilot import t_grid as G

    days = int(a.get("days") or 7)
    now = anchor(ctx)
    frm = now - timedelta(days=days)
    sections: list[Any] = []
    notes: list[str] = []
    kv: dict[str, Any] = {"Window": f"{ist(frm)} – {ist(now)}", "Generated for": ctx.user.username}
    # --- alerts
    if ctx.user.has("alerts:read"):
        from app.modules.alerts import service as AL

        items, total = AL.list_alerts(ctx.db, ctx.user, sort="-severity", offset=0, limit=500, severity="critical,high", frm=frm, to=now)
        kv["Critical/High alerts raised"] = total
        rows = [{"id": x["id"], "severity": x["severity"], "category": x["category"], "asset": x["asset_id"], "title": clean(x.get("title"), 120), "state": x["state"], "raised": x["raised_at"]} for x in items]
        sections.append(TableSection("Critical and high alerts", [Column("id", "#", "int"), Column("severity", "Severity"), Column("category", "Category"), Column("asset", "Asset"), Column("title", "Alert", width=3),
                                                                  Column("state", "State"), Column("raised", "Raised (UTC)", "datetime")], rows, provenance=Provenance("measured", "alerts", now.isoformat(), "Rule-engine and SCADA alarms")))
    else:
        notes.append("Alerts section omitted: your role has no alerts:read permission.")
    # --- outages
    if ctx.user.has("outages:read"):
        from app.modules.outages import service as O

        f = O.faults(ctx.db, ctx.user, frm, now, top_n=20)
        kv["Faults/outages in window"] = f.get("total_faults", 0)
        rows = [{"feeder": r["feeder_id"], "faults": r["faults"], "total_min": r["total_duration_min"], "customers": r.get("customers_interrupted"), "last": r["last_fault_at"]} for r in f.get("faulted_feeders", [])]
        sections.append(TableSection("Outages by feeder", [Column("feeder", "Feeder"), Column("faults", "Outages", "int"), Column("total_min", "Total minutes", "float:1"), Column("customers", "Customers interrupted", "int"),
                                                           Column("last", "Last outage", "datetime")], rows, provenance=Provenance("measured", "outages", now.isoformat())))
    else:
        notes.append("Outages section omitted: your role has no outages:read permission.")
    # --- current overloads and violations
    if ctx.user.has_any("dashboard:read", "telemetry:read"):
        t = G.transformer_loading(ctx, {})
        v = G.voltage_violations(ctx, {})
        for res, title in ((t, "Transformers currently overloaded"), (v, "Feeders currently outside the voltage band")):
            tc = next((c for c in res.cards if c.get("type") == "table"), None)
            if tc:
                cols = [Column(c["key"], c["label"], {"float:1": "float:1", "float:4": "float:4", "float:2": "float:2", "int": "int"}.get(c["format"])) for c in tc["columns"]]
                sections.append(TableSection(title, cols, tc["rows"], provenance=Provenance("measured", "telemetry_latest", res.as_of)))
            else:
                sections.append(TextSection(title, res.summary, provenance=Provenance("measured", "telemetry_latest", res.as_of)))
        kv["Overloaded transformers (now)"] = (t.data or {}).get("count", 0)
        kv["Feeders with voltage violations (now)"] = (v.data or {}).get("count", 0)
    sections.insert(0, KVSection("Summary", kv, provenance=Provenance("measured", "platform database", now.isoformat())))
    method = ["All tables are queried live from the platform database with your data scope applied.", "Severity labels come from the alert engine; thresholds are configured in Admin → Configuration.",
              "Telemetry is simulator-generated; assets are synthetic (not real DISCOM assets)."] + notes
    sections.append(TextSection("Method and provenance", method))
    spec = ReportSpec(title="Critical Grid Events Report", subtitle=f"Last {days} days", generated_by=ctx.user.username, sections=sections, provenance=Provenance("measured", "platform database", now.isoformat()),
                      disclaimer="Synthetic demonstration data — not operational records of a real utility.")
    art_id = uuid.uuid4().hex
    files: dict[str, dict[str, Any]] = {}
    for fmt in ("pdf", "xlsx", "csv"):
        r = render(spec, fmt)
        path = reports_dir() / f"{art_id}.{fmt}"
        path.write_bytes(r.content)
        files[fmt] = {"path": str(path), "size": len(r.content), "sha256": hashlib.sha256(r.content).hexdigest(), "media_type": r.media_type, "filename": r.filename}
    ctx.db.add(CopilotArtifact(id=art_id, session_id=ctx.session_id, message_id=ctx.message_id, user_id=ctx.user.id, kind="critical_events", title=spec.title, files=files))
    ctx.db.flush()
    urls = {f: f"/copilot/artifacts/{art_id}/download?format={f}" for f in files}
    card = _report_card(spec.title, "critical_events", files, urls, {"artifact_id": art_id, "params": {"days": days}})
    counts = ", ".join(f"{k}: {v}" for k, v in kv.items() if isinstance(v, int))
    return ToolResult(summary=f"The **Critical Grid Events Report** (last {days} days) is ready as PDF, Excel and CSV. {counts}.", cards=[card], sources=["alerts", "outages", "telemetry_latest"], data_class="measured",
                      notes=notes, data={"artifact_id": art_id, **{k: v for k, v in kv.items() if isinstance(v, int)}}, as_of=now.isoformat(),
                      method="Alerts (critical/high) + outage register + live overloads/voltage violations, rendered by the platform report engine.")
