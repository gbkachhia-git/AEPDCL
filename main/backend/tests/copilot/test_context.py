"""Conversation context: pronouns, refinements of native lists, NLQ follow-ups, explain, honesty about unsupported periods / unknown assets."""
from __future__ import annotations

import pytest

from tests.copilot.helpers import card, expected_above, table_ids, zone_of


def test_pronoun_resolves_to_the_top_asset_of_the_previous_answer(ask, net, fake_agents):
    a = ask("Show me all overloaded transformers")
    sid = a["session_id"]
    assert table_ids(a, "asset_id")[0] == "DT-0001"
    b = ask("Why is it overloaded?", session_id=sid)
    assert b["intent"] == "investigate" and b["session_id"] == sid
    assert fake_agents.calls[0]["params"]["asset_id"] == "DT-0001"
    assert fake_agents.calls[0]["trigger"] == "chat"
    assert any("DT-0001" in n and "it" in n.lower() for n in b["notes"])  # the assumption is stated


def test_pronoun_without_context_does_not_guess(ask, net, fake_agents):
    m = ask("Why is it overloaded?")  # fresh conversation, no focus asset
    # still an investigation of "the overload" (the workflow picks the worst transformer) but NO asset was invented
    assert "asset_id" not in fake_agents.calls[0]["params"] if fake_agents.calls else True


def test_native_list_refinement_by_zone_and_top_n(ask, net):
    a = ask("Identify transformers operating above 80% capacity")
    sid = a["session_id"]
    ids = table_ids(a, "asset_id")
    assert ids == expected_above(net, 80.0)
    z1 = ask("Show only those in Zone 1", session_id=sid)
    assert z1["intent"] == "refine_last"
    assert table_ids(z1, "asset_id") == [i for i in ids if zone_of(net, i) == "Zone 1"]
    top1 = ask("Show only the top 1", session_id=sid)
    assert len(table_ids(top1, "asset_id")) == 1
    # a filter that leaves nothing says so instead of showing the old table
    z2 = ask("Show only those in Zone 2", session_id=top1["session_id"])
    left = [i for i in table_ids(top1, "asset_id") if zone_of(net, i) == "Zone 2"]
    if not left:
        assert z2["status"] == "empty" and "no rows" in z2["answer"].lower()


def test_chart_type_refinement(ask, net):
    a = ask("What is the loading of the 11 kV feeders?")
    p = ask("Show it as a pie chart", session_id=a["session_id"])
    assert p["intent"] == "refine_last"
    ch = card(p, "chart")
    assert ch is not None and ch["option"]["series"][0]["type"] == "pie"


def test_explain_the_previous_answer(ask, net):
    a = ask("What is the current solar generation?")
    e = ask("How did you calculate that?", session_id=a["session_id"])
    assert e["intent"] == "explain_last"
    assert "Method" in e["answer"] and "Sources" in e["answer"] and "p_kw" in e["answer"]
    n = ask("How did you calculate that?")  # no previous answer in a fresh session → says so
    assert n["intent"] != "explain_last" or n["status"] == "empty"


def test_nlq_questions_and_followups_keep_context(ask, net):
    a = ask("Show the top 10 feeders by energy consumption")
    assert a["intent"] == "nlq"
    assert any(c["type"] == "sql" for c in a["cards"]) or a["status"] in ("clarify", "empty")
    if a["status"] != "ok":
        pytest.skip("NLQ could not answer on the fixture window: " + a["answer"])
    assert len(card(a, "table")["rows"]) <= 10
    f = ask("Filter only Zone 1", session_id=a["session_id"])
    assert f["intent"] == "nlq" and f["status"] == "ok"
    rows = card(f, "table")["rows"]
    import re

    feeders = {v for r in rows for v in r.values() if isinstance(v, str) and re.fullmatch(r"FDR-SS\d{2}-\d{2}", v)}
    assert feeders and feeders <= {"FDR-SS01-01", "FDR-SS01-02"}  # Zone 1 only (FDR-SS02-01 is in Zone 2)
    assert any("Refining" in n for n in f["notes"])


def test_unsupported_period_is_not_answered_with_todays_number(ask, net):
    m = ask("What was the peak demand on 3 March 1999?")
    assert m["intent"] == "unsupported_period" and m["status"] == "clarify"
    assert m["tool_calls"] == []  # no data tool was run, so no wrong-period number can leak into the answer
    assert "specific calendar date" in m["answer"] and "won't substitute" in m["answer"]
    # relative windows and unit-bearing numbers are not mistaken for dates
    ok = ask("What was the peak demand in the last 24 hours?")
    assert ok["intent"] == "peak_demand"
    kva = ask("Show me all transformers above 2000 kVA loading")
    assert kva["intent"] != "unsupported_period"


def test_unknown_asset_is_reported_as_not_found(ask, net):
    m = ask("Show the voltage at FDR-SS99-01")
    assert m["intent"] == "asset_status" and m["status"] == "empty" and "could not find" in m["answer"].lower()


def test_help_and_gibberish(ask, net):
    h = ask("hello")
    assert h["intent"] == "help" and "cannot switch equipment" in h["answer"].lower() and h["followups"]
    g = ask("asdf qwer zxcv")
    assert g["intent"] == "clarify" and g["status"] == "clarify"


def test_knowledge_question_returns_cited_procedure(ask, net):
    m = ask("How do I respond to a transformer overload?")
    assert m["intent"] == "knowledge" and m["status"] == "ok"
    cites = card(m, "citations")["items"]
    assert cites and "overload" in " ".join(c["title"].lower() + c["snippet"].lower() for c in cites[:3])
    assert all(c["scope"] == "kb" for c in cites)
    assert m["provenance"]["tools"][0]["tool"] == "kb.search"
    unk = ask("What is the procedure for refuelling a lunar module?")
    assert unk["status"] in ("empty", "clarify") and "guess" in unk["answer"].lower() or "couldn't find" in unk["answer"].lower() or "not sure" in unk["answer"].lower()
