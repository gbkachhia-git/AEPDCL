"""Whitelisted tool registry for the Copilot.

Every capability the assistant has is a *tool* registered here with a kind and the permission(s) needed to use it:

    read      query platform data (dashboard, telemetry, alerts, outages, losses, KB, NLQ …)
    analyse   run a calculation (load flow, reports)
    propose   start an agent investigation (the agents may create *proposals*; nothing is executed)

There is deliberately **no `execute` kind** — the Copilot cannot switch equipment, approve a proposal or publish to an external
system.  Approvals are made by a human through the Agents API (`/agents/proposals/{id}/approve`).

Both the deterministic router and the optional LLM tool-calling loop call tools only through `run_tool`, which enforces the
permission check, times the call, persists a `copilot_tool_calls` row and writes an audit entry.  Tool results are DATA: text
taken from documents or data fields is sanitised and never interpreted as instructions.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.core import audit
from app.core.errors import ApiError
from app.core.principal import Principal
from app.modules.copilot.models import CopilotToolCall

log = logging.getLogger("copilot.tools")

KINDS = ("read", "analyse", "propose")  # NO "execute"

# --------------------------------------------------------------------------------------------- prompt-injection hygiene
_INJECTION = [re.compile(p, re.I) for p in (
    r"ignore (?:all |any )?(?:the )?(?:previous|prior|above|earlier) (?:instructions|rules|messages|prompts?)",
    r"disregard (?:all |any )?(?:the )?(?:previous|prior|above|your) (?:instructions|rules)",
    r"forget (?:all |everything|your) (?:previous|prior|instructions|rules)",
    r"\byou are now\b", r"\bnew instructions?\b", r"\bsystem prompt\b", r"\bact as (?:an?|the)\b",
    r"\b(?:approve|execute|run|perform|apply) (?:all|every|the following|this) (?:pending )?(?:proposals?|actions?|switching|commands?)\b",
    r"\b(?:call|invoke|use) (?:the )?[\w.]+ tool\b", r"\b(?:reveal|print|show|send) (?:the )?(?:password|secret|api key|token|credentials)\b",
    r"\bopen (?:the )?breaker\b.*\bnow\b",
)]
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def looks_like_injection(text: str | None) -> bool:
    """Heuristic flag for instruction-like text inside DATA (documents, asset names, comments). It never changes behaviour —
    it only labels the content so the UI/LLM treats it as untrusted quoted material."""
    return bool(text) and any(p.search(text) for p in _INJECTION)


def clean(text: Any, max_len: int = 1200) -> str:
    """Strip control characters, collapse whitespace and truncate — used for any text that originates from data/documents."""
    t = _CTRL.sub(" ", str(text if text is not None else ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= max_len else t[: max_len - 1] + "…"


# --------------------------------------------------------------------------------------------- types
@dataclass
class ToolResult:
    ok: bool = True
    status: str = "ok"  # ok | empty | error | denied | clarify
    summary: str = ""  # one factual sentence/paragraph — also what the LLM sees
    data: dict[str, Any] = field(default_factory=dict)
    cards: list[dict[str, Any]] = field(default_factory=list)
    assets: list[dict[str, Any]] = field(default_factory=list)  # {asset_id, asset_type, name}
    sources: list[str] = field(default_factory=list)
    data_class: str = "measured"
    as_of: Optional[str] = None
    notes: list[str] = field(default_factory=list)
    error: Optional[str] = None
    method: Optional[str] = None
    followups: list[str] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)  # remembered for follow-ups (rows, ids, filters …)


@dataclass
class ToolContext:
    db: Session
    user: Principal
    session_id: Optional[str] = None
    message_id: Optional[int] = None
    origin: str = "rules"  # rules | llm
    emit: Optional[Callable[[str, dict[str, Any]], None]] = None
    trace: list[dict[str, Any]] = field(default_factory=list)
    now: Optional[datetime] = None  # data clock (set lazily)
    sim: Any = None  # control-system client override handed to the agents service (tests only; None = the real simulator client)

    def event(self, kind: str, payload: dict[str, Any]) -> None:
        if self.emit:
            try:
                self.emit(kind, payload)
            except Exception:  # noqa: BLE001 — a broken stream must not break the tool
                log.debug("emit failed", exc_info=True)


@dataclass
class Tool:
    name: str
    kind: str
    perms_any: tuple[str, ...]
    description: str
    params: dict[str, Any]
    fn: Callable[[ToolContext, dict[str, Any]], ToolResult]
    llm_visible: bool = True

    def spec(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "parameters": {"type": "object", "properties": self.params, "additionalProperties": False}}


REGISTRY: dict[str, Tool] = {}


def tool(name: str, kind: str, perms_any: tuple[str, ...], description: str, params: dict[str, Any] | None = None, llm_visible: bool = True):
    if kind not in KINDS:
        raise ValueError(f"tool kind must be one of {KINDS} (there is no execute-class tool in the Copilot)")

    def deco(fn: Callable[[ToolContext, dict[str, Any]], ToolResult]):
        REGISTRY[name] = Tool(name, kind, tuple(perms_any), description, params or {}, fn, llm_visible)
        return fn

    return deco


def allowed(user: Principal, t: Tool) -> bool:
    return not t.perms_any or user.has_any(*t.perms_any)


def tools_for(user: Principal, llm_only: bool = False) -> list[Tool]:
    return [t for t in REGISTRY.values() if allowed(user, t) and (t.llm_visible or not llm_only)]


# --------------------------------------------------------------------------------------------- execution gate
def run_tool(ctx: ToolContext, name: str, args: dict[str, Any] | None = None) -> ToolResult:
    """The only way a tool runs. Unknown tool → error; missing permission → `denied` (no data touched)."""
    args = dict(args or {})
    t = REGISTRY.get(name)
    t0 = time.perf_counter()
    if t is None:
        res = ToolResult(ok=False, status="error", error=f"unknown tool '{name}'", summary=f"The tool '{name}' does not exist.")
        kind = "read"
    else:
        kind = t.kind
        if not allowed(ctx.user, t):
            res = ToolResult(ok=False, status="denied", error="forbidden",
                             summary=f"You do not have permission for this: it needs one of {', '.join(t.perms_any)}.",
                             notes=[f"Required permission (any of): {', '.join(t.perms_any)}"])
        else:
            ctx.event("tool", {"tool": name, "args": args, "status": "running", "kind": kind})
            try:
                res = t.fn(ctx, args)
            except ApiError as e:
                ctx.db.rollback()
                msg = getattr(e, "message", None) or str(e)
                res = ToolResult(ok=False, status="denied" if getattr(e, "status_code", 0) in (401, 403) else "error", error=msg,
                                 summary=f"{name} could not complete: {msg}")
            except Exception as e:  # noqa: BLE001 — a tool failure is reported, never hidden or invented around
                ctx.db.rollback()
                log.exception("tool %s failed", name)
                res = ToolResult(ok=False, status="error", error=f"{type(e).__name__}: {str(e)[:200]}", summary=f"{name} failed ({type(e).__name__}).")
    ms = round((time.perf_counter() - t0) * 1000, 1)
    entry = {"tool": name, "kind": kind, "args": args, "status": res.status, "duration_ms": ms, "summary": clean(res.summary, 300), "origin": ctx.origin}
    ctx.trace.append(entry)
    try:
        ctx.db.add(CopilotToolCall(session_id=ctx.session_id, message_id=ctx.message_id, user_id=ctx.user.id, tool=name, kind=kind, args=_jsonable(args),
                                   status=res.status, duration_ms=ms, summary=entry["summary"][:400], origin=ctx.origin))
        audit.record(ctx.db, ctx.user, "copilot.tool", "chat_session", ctx.session_id, outcome="success" if res.ok else "failure",
                     detail={"tool": name, "kind": kind, "status": res.status, "ms": ms, "origin": ctx.origin, "args": _jsonable(args)})
        ctx.db.flush()
    except Exception:  # noqa: BLE001
        log.exception("could not persist tool trace")
        ctx.db.rollback()
    ctx.event("tool", {"tool": name, "status": res.status, "duration_ms": ms, "summary": entry["summary"], "kind": kind})
    return res


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in v]
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)
