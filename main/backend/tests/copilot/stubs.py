"""Test doubles for the COPILOT tests: a fake agents service (records how the Copilot starts/polls runs) and a scripted LLM provider."""
from __future__ import annotations

from typing import Any

from app.modules.ai.llm.base import LLMError, LLMProvider, LLMResult, ToolCall


class FakeAgents:
    """Replaces app.modules.agents.service.start_run/get_run. The run 'executes' over successive polls (running → awaiting_approval)."""

    def __init__(self, proposals: list[dict[str, Any]] | None = None, fail_start: Exception | None = None, final_status: str = "awaiting_approval") -> None:
        self.calls: list[dict[str, Any]] = []
        self.polls = 0
        self.fail_start = fail_start
        self.final_status = final_status
        self.proposals = proposals if proposals is not None else [
            {"id": "PRP-1", "run_id": "RUN-FAKE-1", "type": "capacity_upgrade", "title": "Upgrade DT-0001 to 630 kVA", "summary": "Load-flow shows 94 % after the upgrade.", "severity": "high",
             "target_asset_id": "DT-0001", "target_asset_type": "distribution_transformer", "status": "pending", "data_class": "ai_inferred", "confidence": 0.8,
             "confidence_basis": "load flow + 7-day history", "required_permissions": ["ai:approve"], "expires_at": None, "decided_by": None, "has_switching": False, "action_count": 1},
            {"id": "PRP-2", "run_id": "RUN-FAKE-1", "type": "switching", "title": "Transfer load via SW-TIE-001", "summary": "Close tie after isolating the section.", "severity": "high",
             "target_asset_id": "FDR-SS01-01", "target_asset_type": "feeder", "status": "pending", "data_class": "ai_inferred", "confidence": 0.7, "confidence_basis": "load flow",
             "required_permissions": ["ai:approve", "ops:switch"], "expires_at": None, "decided_by": None, "has_switching": True, "action_count": 3}]
        self._steps = [
            {"seq": 1, "parent_seq": None, "agent": "orchestrator", "tool": "plan", "kind": "plan", "title": "Plan the investigation", "summary": "4 steps", "status": "ok", "duration_ms": 5, "confidence": None, "data_class": "calculated"},
            {"seq": 2, "parent_seq": 1, "agent": "grid_monitoring", "tool": "telemetry.asset_context", "kind": "read", "title": "Read DT-0001", "summary": "loading 112 %", "status": "ok", "duration_ms": 40, "confidence": 0.95, "data_class": "measured"},
            {"seq": 3, "parent_seq": 1, "agent": "network_planning", "tool": "loadflow.relief", "kind": "analyse", "title": "Evaluate options", "summary": "capacity upgrade best", "status": "ok", "duration_ms": 900, "confidence": 0.8, "data_class": "calculated"}]

    def start_run(self, db, user, *, workflow=None, objective=None, params=None, agent_key=None, trigger="manual", wait=False, sim=None, correlation_id=None, timeout_s=600.0):
        if self.fail_start:
            raise self.fail_start
        self.calls.append({"workflow": workflow, "objective": objective, "params": dict(params or {}), "trigger": trigger, "sim": sim, "user": user.username})
        return {"id": "RUN-FAKE-1", "workflow": workflow or "auto", "status": "running", "objective": objective}

    def get_run(self, db, user, run_id, steps=True, after_seq=0):
        self.polls += 1
        done = self.polls >= 3
        rows = [s for s in self._steps if s["seq"] > after_seq]
        if not done:
            rows = rows[: min(2, len(rows))] if after_seq == 0 else rows[:0]
        out = {"id": run_id, "workflow": "transformer_overload", "status": self.final_status if done else "running", "objective": "x", "summary": "DT-0001 is overloaded at 112 %; the best option is a capacity upgrade." if done else None,
               "confidence": 0.8 if done else None, "confidence_basis": "load flow", "error": None, "asset_id": "DT-0001"}
        if steps:
            out["steps"] = rows
            out["graph"] = {"nodes": [{"id": "orchestrator"}], "edges": []}
        out["proposals"] = self.proposals if done else []
        out["artifacts"] = []
        return out


class StubLLM(LLMProvider):
    """Scripted provider: each chat() call pops the next scripted step ({'text': str} or {'calls': [(name, args)…]}) or raises it if it is an exception."""

    name = "stub"
    model = "stub-model"
    available = True

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None, json_mode=False, timeout=None, purpose="chat"):
        self.requests.append({"messages": list(messages), "tools": [t.name for t in (tools or [])], "purpose": purpose})
        if not self.script:
            raise LLMError("script exhausted")
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        calls = [ToolCall(id=f"call_{len(self.requests)}_{i}", name=n, arguments=a) for i, (n, a) in enumerate(step.get("calls", []))]
        return LLMResult(text=step.get("text", ""), tool_calls=calls, model=self.model)

    def describe(self):
        return {"provider": "stub", "model": self.model, "available": True}
