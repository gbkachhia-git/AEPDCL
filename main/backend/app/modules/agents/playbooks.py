"""Agent Builder: user-defined agents as declarative playbooks (no code).

A custom agent has a name, objective, instructions, business rules, an ALLOWED-TOOL subset (never execute-class) and a playbook:

    [{"id": "s1", "tool": "telemetry.overloaded", "args": {"threshold_pct": "{{params.threshold}}"}, "title": "Find overloads"},
     {"id": "s2", "tool": "assets.consumers", "args": {"asset_id": "{{steps.s1.output.items.0.asset_id}}"}, "if": "steps.s1.output.count"}]

`{{path}}` is resolved against {"params": run params, "steps": {step id: {"output", "summary", "ok"}}}. A value that is exactly one
template keeps its type (number/list/dict); templates embedded in text are substituted. Steps run through the same `RunContext.call`
choke point as built-in agents (whitelist, RBAC, validation, audit, step log). A playbook may include `proposal.create` (a pending
proposal); it can never include an execute-class tool.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy import select

from app.core import audit
from app.core.db import session_scope
from app.core.principal import Principal
from app.models.base import utcnow
from app.modules.agents import tools
from app.modules.agents.models import AgentDefinition, AgentDefinitionVersion
from app.modules.agents.runner import RunContext, StepFailed

_T = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")
_KEY = re.compile(r"^[a-z][a-z0-9_]{2,40}$")


def resolve_path(path: str, scope: dict[str, Any]) -> Any:
    cur: Any = scope
    for part in path.split("."):
        if cur is None:
            return None
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def render(value: Any, scope: dict[str, Any]) -> Any:
    if isinstance(value, str):
        m = _T.fullmatch(value.strip())
        if m:
            return resolve_path(m.group(1), scope)
        return _T.sub(lambda mm: "" if (r := resolve_path(mm.group(1), scope)) is None else str(r), value)
    if isinstance(value, list):
        return [render(v, scope) for v in value]
    if isinstance(value, dict):
        return {k: render(v, scope) for k, v in value.items()}
    return value


def validate_definition(data: dict[str, Any]) -> list[str]:
    tools.load_all()
    errs: list[str] = []
    key = data.get("key") or ""
    if not _KEY.match(key):
        errs.append("key must be 3-41 chars: lowercase letters, digits, underscore, starting with a letter")
    if not (data.get("name") or "").strip():
        errs.append("name is required")
    allowed = list(data.get("allowed_tools") or [])
    for t in allowed:
        td = tools.REGISTRY.get(t)
        if td is None:
            errs.append(f"unknown tool '{t}'")
        elif td.kind == "execute":
            errs.append(f"tool '{t}' is execute-class — custom agents can never execute actions (create a proposal instead)")
        elif td.agents is not None:
            errs.append(f"tool '{t}' is reserved for system actors")
    pb = data.get("playbook") or []
    if not pb:
        errs.append("a playbook with at least one step is required")
    ids: set[str] = set()
    for i, s in enumerate(pb):
        sid = s.get("id") or f"s{i + 1}"
        if sid in ids:
            errs.append(f"duplicate step id '{sid}'")
        ids.add(sid)
        if s.get("tool") not in allowed:
            errs.append(f"step '{sid}' uses tool '{s.get('tool')}' which is not in the agent's allowed tools")
        elif s["tool"] in tools.REGISTRY:
            try:
                tools.REGISTRY[s["tool"]].input_model.model_json_schema()
            except Exception:  # noqa: BLE001
                pass
    if data.get("permission_level") not in (None, "read", "analyse", "propose"):
        errs.append("permission_level must be read, analyse or propose")
    return errs


def snapshot(d: AgentDefinition) -> dict[str, Any]:
    return {c: getattr(d, c) for c in ("key", "name", "description", "objective", "instructions", "business_rules", "allowed_tools", "permission_level", "playbook", "enabled", "version")}


def save_definition(db, user: Principal, data: dict[str, Any], key: Optional[str] = None, note: Optional[str] = None) -> AgentDefinition:
    """Create (key None) or update a custom agent; every edit stores an immutable version snapshot."""
    from app.core.errors import conflict, not_found, unprocessable

    payload = {**data, "key": key or data.get("key")}
    errs = validate_definition(payload)
    if errs:
        raise unprocessable("invalid agent definition: " + "; ".join(errs), "invalid_agent", {"errors": errs})
    if key is None:
        if db.scalar(select(AgentDefinition).where(AgentDefinition.key == payload["key"])):
            raise conflict(f"agent '{payload['key']}' already exists")
        d = AgentDefinition(key=payload["key"], kind="custom", created_by=user.username, version=1)
        db.add(d)
    else:
        d = db.scalar(select(AgentDefinition).where(AgentDefinition.key == key))
        if d is None:
            raise not_found("agent not found")
        if d.kind != "custom":
            raise conflict("built-in agents cannot be edited (clone them as a custom agent)")
        d.version = (d.version or 1) + 1
    before = snapshot(d) if key else None
    for f in ("name", "description", "objective", "instructions", "business_rules", "allowed_tools", "playbook", "enabled"):
        if f in payload and payload[f] is not None:
            setattr(d, f, payload[f])
    d.permission_level = payload.get("permission_level") or d.permission_level or "analyse"
    for i, s in enumerate(d.playbook or []):
        s.setdefault("id", f"s{i + 1}")
    d.updated_by = user.username
    d.updated_at = utcnow()
    db.flush()
    db.add(AgentDefinitionVersion(agent_key=d.key, version=d.version, snapshot=snapshot(d), changed_by=user.username, note=note))
    audit.record(db, user, "agent.definition.update" if key else "agent.definition.create", "agent_definition", d.key, before=before, after=snapshot(d))
    return d


def run_playbook(ctx: RunContext, agent_key: str, params: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as db:
        d = db.scalar(select(AgentDefinition).where(AgentDefinition.key == agent_key, AgentDefinition.kind == "custom"))
        if d is None or not d.enabled:
            raise StepFailed(f"custom agent '{agent_key}' not found or disabled")
        steps, objective, name, rules = list(d.playbook or []), d.objective, d.name, d.business_rules
    ctx.set_plan([{"agent": agent_key, "task": s.get("title") or s["tool"], "tools": [s["tool"]]} for s in steps])
    scope: dict[str, Any] = {"params": params, "steps": {}}
    confs: list[float] = []
    lines: list[str] = []
    for s in steps:
        sid = s["id"]
        cond = s.get("if")
        if cond and not resolve_path(cond, scope):
            ctx.note(agent_key, f"Skipped step {sid} (condition false)", summary=f"{cond} is empty/false", kind="plan")
            scope["steps"][sid] = {"ok": False, "skipped": True, "output": None}
            continue
        args = render(s.get("args") or {}, scope)
        r = ctx.call(agent_key, s["tool"], step_title=s.get("title"), required=bool(s.get("required", True)), **(args if isinstance(args, dict) else {}))
        scope["steps"][sid] = {"ok": r.ok, "output": r.output, "summary": r.summary, "error": r.error}
        if r.ok:
            lines.append(f"{s.get('title') or s['tool']}: {r.summary}")
            if r.confidence is not None:
                confs.append(r.confidence)
    summary = (f"{name}: " + " | ".join(lines)) if lines else f"{name}: no step produced output"
    return {"summary": summary, "result": {"steps": {k: {"ok": v.get("ok"), "summary": v.get("summary"), "error": v.get("error")} for k, v in scope["steps"].items()}, "objective": objective, "business_rules": rules},
            "confidence": min(confs) if confs else None, "confidence_basis": "minimum confidence of the steps that reported one" if confs else None, "data_class": "ai_inferred",
            "proposals": list(ctx.proposal_ids)}
