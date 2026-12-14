"""Pure unit tests for the deterministic planner and time parsing (no database, no HTTP)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.modules.ai.nlq import parser, timeparse
from app.modules.ai.nlq.state import QueryState

UNITS = [
    {"id": 1, "unit_id": "Z1", "name": "Zone 1", "level": "zone"}, {"id": 2, "unit_id": "Z2", "name": "Zone 2", "level": "zone"},
    {"id": 3, "unit_id": "Z1-C1", "name": "Circle 1", "level": "circle"}, {"id": 4, "unit_id": "Z2-C1", "name": "Circle 3", "level": "circle"},
]


class FakeResolver:
    def org_unit(self, level, token):
        if level == "code":
            return next((u for u in UNITS if u["unit_id"] == token.upper()), None)
        return next((u for u in UNITS if u["level"] == level and u["name"].lower().endswith(f" {int(token)}")), None)

    def org_by_name(self, text):
        return []

    def substations(self):
        return [("SS01", "Substation 01"), ("SS02", "Substation 02"), ("SS12", "Substation 12")]


R = FakeResolver()


def plan(q, prev=None, prev_ids=None):
    return parser.plan(q, prev, R, prev_ids)


def test_top_n_entity_metric_and_chart():
    r = plan("Show the top 10 overloaded feeders and generate a bar chart")
    st = r.state
    assert r.understood and st.intent == "rank" and st.entity == "feeder" and st.metric == "loading_pct" and st.limit == 10 and st.chart == "bar" and st.agg == "latest"
    assert any("Overloaded" in n for n in st.notes)


def test_threshold_and_units():
    st = plan("Show all substations where transformer loading exceeds 80%").state
    assert st.entity == "substation" and st.metric == "transformer_loading" and st.threshold == {"op": ">", "value": 80.0, "unit": "%"}
    st = plan("List feeders having average voltage below 11 kV").state
    assert st.metric == "v_ll_kv" and st.agg == "avg" and st.threshold["op"] == "<" and st.threshold["value"] == 11 and st.time["kind"] == "last_n"
    st = plan("Identify transformers operating above 90% capacity").state
    assert st.entity == "transformer" and st.metric == "loading_pct" and st.threshold["value"] == 90


def test_event_counts_with_number_words():
    st = plan("Show distribution transformers with more than three outages this month").state
    assert st.intent == "count_events" and st.entity == "distribution_transformer" and st.min_count == 3 and st.time["kind"] == "this_month"
    st = plan("Which feeders experienced the maximum outages?").state
    assert st.intent == "count_events" and st.entity == "feeder" and st.limit == 10


def test_intents_for_the_brief_examples():
    assert plan("Find feeders with the highest technical losses").state.intent == "losses"
    assert plan("Show all smart meters that have not communicated in the last 24 hours").state.intent == "stale"
    assert plan("Display hourly load profile for substation SS01").state.intent == "profile"
    st = plan("Display hourly load profile for substation SS01").state
    assert st.filters[0] == {"field": "substation", "op": "in", "value": ["SS01"], "label": "substation SS01"}
    assert plan("Show the top 10 feeders by energy consumption").state.metric == "energy_kwh"
    cmp = plan("Compare today's energy consumption with yesterday").state
    assert cmp.intent == "compare" and cmp.entity == "network" and cmp.compare["kind"] == "yesterday"
    assert plan("Compare power consumption between yesterday and today").state.intent == "compare"
    assert plan("What is the current solar generation?").state.intent == "total"
    assert plan("Show today's peak demand").state.intent == "peak"
    assert plan("How many feeders are in Zone 2?").state.intent == "inventory"


def test_org_and_substation_resolution():
    st = plan("top 5 feeders in Zone 2 by loading").state
    assert st.filters[0]["field"] == "org" and st.filters[0]["value"] == "Z2" and st.limit == 5
    st = plan("loading of substation 12").state
    assert st.filters[0]["value"] == ["SS12"]
    r = plan("top feeders in zone 9")
    assert r.state is not None or r.clarification  # zone 9 does not exist → mentioned in the clarification/unresolved list


def test_followups_refine_previous_state():
    prev = plan("Show the top 10 overloaded feeders and generate a bar chart").state
    r = plan("Filter only Zone 1.", prev)
    assert r.is_followup and r.state.filters[0]["value"] == "Z1" and r.state.limit == 10 and r.state.chart == "bar" and r.state.metric == "loading_pct"
    assert "top 10" in r.refined_from
    r2 = plan("Filter only Zone 2", r.state)  # replaces the zone filter (same level), not stacks it
    assert [f["value"] for f in r2.state.filters if f["field"] == "org"] == ["Z2"]
    r3 = plan("Compare their loading with yesterday.", r.state, ["FDR-1", "FDR-2"])
    assert r3.state.intent == "compare" and r3.state.ids == ["FDR-1", "FDR-2"] and r3.state.compare["kind"] == "yesterday" and r3.state.limit is None
    r4 = plan("show top 5", prev)
    assert r4.state.limit == 5 and r4.is_followup
    r5 = plan("as a line chart", prev)
    assert r5.state.chart == "line" and r5.state.limit == 10
    r6 = plan("remove the filters", r.state)
    assert not r6.state.filters
    r7 = plan("Compare them with last month", prev)
    assert r7.state.compare["kind"] == "last_month"


def test_new_question_is_not_a_followup_even_with_history():
    prev = plan("top 10 feeders by loading").state
    r = plan("List feeders having average voltage below 11 kV", prev)
    assert not r.is_followup and r.state.metric == "v_ll_kv"
    r = plan("Show all smart meters that have not communicated in the last 24 hours", prev)
    assert not r.is_followup and r.state.intent == "stale"


def test_gibberish_is_not_understood():
    for q in ("banana pancake recipe", "   ", "hello there"):
        r = plan(q)
        assert not r.understood and r.clarification and r.clarification["options"]


def test_state_roundtrip_and_summary():
    st = plan("Show the top 10 overloaded feeders").state
    st2 = QueryState.from_dict(st.to_dict())
    assert st2 == st and "top 10 feeders by loading" in st.summary()


# ------------------------------------------------------------------------------------------------ time windows
ANCHOR = datetime(2026, 11, 10, 6, 30, tzinfo=timezone.utc)  # 12:00 IST


@pytest.mark.parametrize("phrase,kind", [("today", "today"), ("yesterday", "yesterday"), ("last 7 days", "last_n"), ("this month", "this_month"), ("last month", "last_month"),
                                         ("in the last 24 hours", "last_n"), ("this week", "this_week"), ("right now", "latest")])
def test_parse_time_kinds(phrase, kind):
    assert timeparse.parse_time(f"show feeders {phrase}")["kind"] == kind


def test_windows_use_local_days_and_data_clock():
    w = timeparse.resolve({"kind": "today"}, ANCHOR, "Asia/Kolkata")
    assert w.start.astimezone(timezone.utc).isoformat() == "2026-11-09T18:30:00+00:00" and w.end == ANCHOR
    y = timeparse.resolve({"kind": "yesterday"}, ANCHOR, "Asia/Kolkata")
    assert y.start.astimezone(timezone.utc).isoformat() == "2026-11-08T18:30:00+00:00" and y.end.astimezone(timezone.utc).isoformat() == "2026-11-09T18:30:00+00:00"
    m = timeparse.resolve({"kind": "last_month"}, ANCHOR, "Asia/Kolkata")
    assert m.start.strftime("%Y-%m-%d") == "2026-10-01" and m.end.strftime("%Y-%m-%d") == "2026-11-01"
    n = timeparse.resolve({"kind": "last_n", "n": 7, "unit": "days"}, ANCHOR, "Asia/Kolkata")
    assert (n.end - n.start).days == 7
    s = timeparse.shift_window(w, "yesterday")
    assert (s.start.astimezone(timezone.utc).isoformat(), s.end.astimezone(timezone.utc).isoformat()) == ("2026-11-08T18:30:00+00:00", "2026-11-09T06:30:00+00:00")
    assert timeparse.resolve({"kind": "latest"}, ANCHOR) is None


# ------------------------------------------------------------------------------------------------ UI audit (X2.4a/c) regressions
def test_singular_superlative_asks_for_one_asset():
    st = plan("Show the transformer with the lowest voltage").state
    assert st.limit == 1 and st.order == "asc"
    assert plan("Which feeder has the highest loading?").state.limit == 1
    assert plan("Which feeders have the highest loading?").state.limit == 10  # plural: still a leaderboard


def test_how_many_consumers_lost_supply_is_an_outage_question_not_a_consumer_inventory():
    for q in ("How many consumers lost supply?", "How many customers are without power?", "How many consumers are affected by outages?"):
        st = plan(q).state
        assert st.intent == "affected_consumers" and st.entity == "consumer", q
    assert plan("How many consumers are there?").state.intent == "inventory"  # a plain count stays an inventory
    assert plan("How many consumers lost supply in the last 7 days").state.time["kind"] == "last_n"


def test_a_new_complete_request_with_a_different_metric_is_not_a_follow_up():
    prev = plan("Show the top 10 overloaded feeders").state
    st = plan("Show energy consumption of Zone 1 for the last 7 days", prev).state
    assert st.metric == "energy_kwh" and st.threshold is None and st.limit != 10
    # while short refinements still inherit the previous query
    keep = plan("Show top 5", prev).state
    assert keep.metric == prev.metric and keep.limit == 5


def test_typo_correction_only_touches_near_vocabulary_words():
    from app.modules.ai.nlq.typos import fix

    assert fix("Wich feders are overloded?")[0] == "Which feeders are overloaded?"
    assert fix("Show feeders in Rastapeth Urban Circle DT-0042")[1] == []      # names / ids are never rewritten
    assert fix("What is the weather today")[1] == []
