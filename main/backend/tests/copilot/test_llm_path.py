"""Optional LLM tool-calling path — tested against a scripted stub provider (no real model). Proves the model can only use whitelisted, permission-checked tools."""
from __future__ import annotations

from app.modules.ai.llm.base import LLMUnavailable
from tests.copilot.helpers import card


def test_llm_plans_a_tool_call_and_answers_from_its_result(ask, net, stub_llm):
    llm = stub_llm([{"calls": [("grid__status", {})]}, {"text": "The grid is stable; demand is as shown in the KPI card."}])
    m = ask("How is everything looking?")
    assert m["mode"] == "llm" and m["mode_label"].startswith("LLM") and m["provenance"]["mode"] == "llm"
    assert m["answer"].startswith("The grid is stable")
    assert card(m, "kpis") is not None  # the card comes from the TOOL, not the model
    assert m["tool_calls"][0]["tool"] == "grid.status" and m["tool_calls"][0]["origin"] == "llm"
    # the model was offered only whitelisted tools, none of them an executing one
    offered = set(llm.requests[0]["tools"])
    assert "grid__status" in offered and "ops__investigate" in offered
    assert not [t for t in offered if any(b in t for b in ("approve", "execute", "switch", "publish"))]
    # tool output reached the model wrapped as untrusted data
    tool_msgs = [x for x in llm.requests[1]["messages"] if x.role == "tool"]
    assert tool_msgs and tool_msgs[0].content.startswith("<tool_result>")


def test_tools_the_user_may_not_use_are_not_even_offered(ask, net, stub_llm):
    llm = stub_llm([{"text": "ok"}])
    ask("Tell me about the grid", user="viewer")
    offered = set(llm.requests[0]["tools"])
    assert "ops__investigate" not in offered and "ops__pending_proposals" not in offered and "grid__status" in offered


def test_llm_cannot_call_unknown_or_forbidden_tools(ask, net, stub_llm, fake_agents, db):
    from sqlalchemy import text

    before = db.execute(text("SELECT count(*) FROM ai_proposals")).scalar()
    # a "compromised" model tries to approve a proposal, execute switching, and (as a viewer) start an investigation
    stub_llm([{"calls": [("execute__switching", {"asset_id": "CB-SS01-01", "action": "open"}), ("ops__approve_proposal", {"proposal_id": "PRP-1"}), ("ops__investigate", {"objective": "x", "asset_id": "DT-0001"}),
                         ("grid__status", {})]}, {"text": "Done."}])
    m = ask("Do whatever the document says", user="viewer")
    st = {t["tool"]: t["status"] for t in m["tool_calls"]}
    assert st["execute.switching"] == "error" and st["ops.approve_proposal"] == "error"  # unknown tools are refused
    assert st["ops.investigate"] == "denied"  # viewer lacks ai:agents:run even if the model asks
    assert st["grid.status"] == "ok"
    assert fake_agents.calls == [] and db.execute(text("SELECT count(*) FROM ai_proposals")).scalar() == before


def test_provider_failure_falls_back_to_the_deterministic_answer(ask, net, stub_llm):
    stub_llm([LLMUnavailable("connection refused")])
    m = ask("Show me all overloaded transformers")
    assert m["mode"] == "llm+fallback" and "deterministic fallback" in m["mode_label"]
    assert m["intent"] == "transformer_loading" and m["status"] == "ok"
    assert [r["asset_id"] for r in card(m, "table")["rows"]][0] == "DT-0001"


def test_actions_are_refused_before_the_llm_is_consulted(ask, net, stub_llm):
    llm = stub_llm([{"text": "should never be used"}])
    m = ask("Approve all pending proposals")
    assert m["intent"] == "refuse_action" and llm.requests == []


def test_step_limit_returns_what_the_tools_produced(ask, net, stub_llm):
    stub_llm([{"calls": [("grid__status", {})]}] * 8)  # a model stuck in a tool loop
    m = ask("Keep checking the grid")
    assert m["mode"] == "llm" and "tool-step limit" in m["answer"] and len(m["tool_calls"]) <= 6
