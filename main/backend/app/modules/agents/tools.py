"""Tool registry for the agent framework.

Every capability an agent can use is a *tool*: a typed (pydantic) function with a class —

    read     reads platform data                                        (no side effect)
    analyse  computes something (load flow, forecast, health …)         (no side effect on the grid; may write run artefacts)
    propose  records a recommendation as an ``ai_proposals`` row        (the ONLY thing an agent can do towards an action)
    execute  causes an effect outside the platform (switching on the simulator, publishing to an external system)
             — **refused unless a verified, persisted human approval token is supplied** (see ``ApprovalToken`` /
             ``proposals.verify_token``). Agents and the orchestrator never receive such a token; only
             ``proposals.execute_proposal`` can mint one, after re-validating the approval in the database.

A tool has a permission (RBAC, checked against the acting user), an optional restriction to specific agents, a
timeout, and returns a :class:`ToolOut` that carries evidence, a confidence figure *with its stated basis* and a
``data_class`` label (measured | calculated | forecast | ai_inferred | simulator).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.principal import Principal

log = logging.getLogger("agents.tools")

KINDS = ("read", "analyse", "propose", "execute")
DATA_CLASSES = ("measured", "calculated", "forecast", "ai_inferred", "simulator")


class ToolError(RuntimeError):
    """A tool failed (bad input, unavailable service, engine error). The message is shown to the user."""


class PermissionDenied(ToolError):
    pass


class ApprovalRequired(ToolError):
    """An execute-class tool was called without a valid, persisted human approval."""


@dataclass(frozen=True)
class ApprovalToken:
    """Proof that a human approved a proposal. Never trusted by itself: ``verify_token`` re-checks the database."""

    proposal_id: str
    approval_ref: str
    payload_hash: str
    approver: str


@dataclass
class ToolOut:
    output: Any
    summary: str = ""
    evidence: Optional[dict[str, Any]] = None
    confidence: Optional[float] = None  # 0..1 — always accompanied by confidence_basis
    confidence_basis: Optional[str] = None
    data_class: str = "measured"


@dataclass
class ToolCtx:
    db: Session
    user: Principal
    run_id: Optional[str]
    agent: str
    approval: Optional[ApprovalToken] = None
    sim: Any = None  # SimulatorClient (injectable for tests)
    extra: dict[str, Any] = field(default_factory=dict)


ToolFn = Callable[[ToolCtx, Any], ToolOut]


@dataclass
class ToolDef:
    name: str
    description: str
    kind: str
    input_model: type[BaseModel]
    fn: ToolFn
    permission: Optional[str] = None
    timeout_s: float = 90.0
    agents: Optional[frozenset[str]] = None  # None = any agent whose whitelist includes it

    def spec(self) -> dict[str, Any]:
        """JSON-schema description (UI catalogue, optional LLM tool-calling)."""
        return {"name": self.name, "description": self.description, "kind": self.kind, "permission": self.permission,
                "timeout_s": self.timeout_s, "parameters": self.input_model.model_json_schema()}


REGISTRY: dict[str, ToolDef] = {}


def tool(name: str, *, kind: str, description: str, input_model: type[BaseModel], permission: Optional[str] = None,
         timeout_s: float = 90.0, agents: Optional[list[str]] = None) -> Callable[[ToolFn], ToolFn]:
    if kind not in KINDS:
        raise ValueError(f"bad tool kind {kind}")

    def deco(fn: ToolFn) -> ToolFn:
        if name in REGISTRY:
            raise ValueError(f"duplicate tool {name}")
        REGISTRY[name] = ToolDef(name, description, kind, input_model, fn, permission, timeout_s, frozenset(agents) if agents else None)
        return fn

    return deco


def load_all() -> None:
    """Import every tool module so the registry is complete (idempotent)."""
    import importlib

    for m in ("tools_read", "tools_analyse", "tools_act", "reporting"):
        importlib.import_module(f"app.modules.agents.{m}")


def get_tool(name: str) -> ToolDef:
    td = REGISTRY.get(name)
    if td is None:
        raise ToolError(f"unknown tool '{name}'")
    return td


def invoke(ctx: ToolCtx, name: str, args: dict[str, Any]) -> ToolOut:
    """Validate and run one tool with every gate applied (agent whitelist is enforced by the runner; RBAC, input
    validation and the approval gate are enforced here so that ANY caller — workflow, playbook, API — is covered)."""
    td = get_tool(name)
    if td.agents is not None and ctx.agent not in td.agents and ctx.agent != "system":
        raise PermissionDenied(f"tool '{name}' is not available to agent '{ctx.agent}'")
    if td.permission and not ctx.user.has(td.permission):
        raise PermissionDenied(f"user '{ctx.user.username}' lacks permission '{td.permission}' required by tool '{name}'")
    if td.kind == "execute":
        # the hard gate: the token must exist AND be re-verified against the persisted approval right now
        from app.modules.agents import proposals

        if ctx.approval is None:
            raise ApprovalRequired(f"tool '{name}' is an execute-class action and needs a human-approved proposal")
        proposals.verify_token(ctx.db, ctx.approval)
    try:
        data = td.input_model(**(args or {}))
    except ValidationError as e:
        raise ToolError(f"invalid arguments for '{name}': " + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())) from e
    out = td.fn(ctx, data)
    if not isinstance(out, ToolOut):
        raise ToolError(f"tool '{name}' returned {type(out).__name__}, expected ToolOut")
    if out.data_class not in DATA_CLASSES:
        out.data_class = "ai_inferred"
    if out.confidence is not None:
        out.confidence = max(0.0, min(1.0, float(out.confidence)))
    return out
