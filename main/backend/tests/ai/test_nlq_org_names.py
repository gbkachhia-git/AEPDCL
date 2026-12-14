"""NLQ understands org units by NAME and by ORDINAL ALIAS over the MSEDCL-style hierarchy (Region > Zone > Circle > Division > Sub-division):
"Zone 1" = Pune Zone, "Zone 2" = Baramati Zone, "Region 1" = Pune Region, "in Baramati", "Rastapeth Urban Circle".
Seed: SS01-03 under Z1 (Pune Zone), SS04-06 under Z2 (Baramati Zone); both zones under R1."""
from __future__ import annotations

import pandas as pd
from sqlalchemy import text

from app.core.db import get_engine
from tests.ai.conftest import ask
from tests.ai.seed_data import ANCHOR

Z1 = ("SS01", "SS02", "SS03")
Z2 = ("SS04", "SS05", "SS06")


def rows(res: dict) -> pd.DataFrame:
    return pd.DataFrame(res["rows"], columns=[c["name"] for c in res["columns"]])


def feeders_of(subs) -> set[str]:
    with get_engine().connect() as c:
        return {r[0] for r in c.execute(text("SELECT asset_id FROM assets WHERE asset_type = 'feeder' AND substation_id = ANY(:s)"), {"s": list(subs)})}


def inventory(client, h, q) -> int:
    r = ask(client, h, q)
    assert r["status"] == "ok", r
    return int(rows(r).iloc[0, 0])


def test_ordinal_aliases_equal_names(client, auth):
    h = auth["operator"]
    assert inventory(client, h, "How many feeders are in Zone 1?") == len(feeders_of(Z1)) == 9
    assert inventory(client, h, "How many feeders are in Pune Zone?") == 9
    assert inventory(client, h, "how many feeders are in pune zone") == 9          # case-insensitive
    assert inventory(client, h, "How many feeders are in zone 2?") == 9
    assert inventory(client, h, "How many feeders are in Baramati Zone?") == 9
    assert inventory(client, h, "How many feeders are in Baramati?") == 9           # name without the level word -> the zone
    assert inventory(client, h, "How many feeders are in Zone two?") == 9


def test_region_level_includes_both_zones(client, auth):
    h = auth["operator"]
    assert inventory(client, h, "How many feeders are in Region 1?") == 18
    assert inventory(client, h, "How many feeders are in Pune Region?") == 18
    assert inventory(client, h, "How many feeders in Pune?") == 18   # bare "Pune" = Pune Region (highest level), the Zone is reported as an alternative


def test_lower_levels_by_name_and_ordinal(client, auth):
    h = auth["operator"]
    assert inventory(client, h, "How many feeders are in Rastapeth Urban Circle?") == 9   # Z1-C1 holds SS01-03
    assert inventory(client, h, "How many feeders are in Circle 1?") == 9
    assert inventory(client, h, "How many feeders are in Circle 2?") == 9                 # 2nd circle by unit_id = Z2-C1 = Baramati Circle
    assert inventory(client, h, "How many feeders are in Baramati Circle?") == 9
    assert inventory(client, h, "How many feeders are in Shivajinagar Sub-division?") == 9


def test_answer_states_which_unit_an_alias_was_taken_for(client, auth):
    r = ask(client, auth["operator"], "Show the top 5 feeders by loading in Zone 1")
    assert r["status"] == "ok"
    assert any("Zone 1 = Pune Zone" in n for n in r["notes"]), r["notes"]
    assert set(rows(r).zone) == {"Pune Zone"}


def test_unknown_unit_is_an_honest_not_found(client, auth):
    h = auth["operator"]
    for q, needle in (("How many feeders are in Zone 9?", "zone 9"), ("How many feeders are in Region 4?", "region 4"),
                      ("Show the top 5 feeders by loading in Nagpur Zone", "nagpur")):
        r = ask(client, h, q)
        assert r["status"] == "clarify" and needle in r["explanation"].lower() and "could not find" in r["explanation"].lower(), (q, r["explanation"])
        assert not r.get("rows")  # no data answer was fabricated
    r = ask(client, h, "How many feeders are in Zone 9?")
    assert "2 zones" in r["explanation"] and "Pune Zone" in r["explanation"]   # says what does exist


def test_ambiguous_name_asks_which_one(client, auth):
    # a second circle named alike makes the bare name ambiguous within the same level
    with get_engine().begin() as c:
        c.execute(text("INSERT INTO org_units (unit_id, name, level, parent_id) SELECT 'Z2-C9', 'Rastapeth Rural Circle', 'circle', id FROM org_units WHERE unit_id = 'Z2'"))
    try:
        r = ask(client, auth["operator"], "How many feeders are in Rastapeth Circle?")
        assert r["status"] == "clarify" and "Rastapeth Urban Circle" in r["explanation"] and "Rastapeth Rural Circle" in r["explanation"]
    finally:
        with get_engine().begin() as c:
            c.execute(text("DELETE FROM org_units WHERE unit_id = 'Z2-C9'"))


def test_group_by_region(client, auth):
    r = ask(client, auth["operator"], "Count feeders by region")
    assert r["status"] == "ok"
    d = rows(r)
    assert list(d.iloc[:, 0]) == ["Pune Region"] and int(d.iloc[0, 1]) == 18


def test_d5_chain_with_names_and_ordinals(client, auth):
    """The BRIEF demo chain, once with the ordinal alias and once by name."""
    h = auth["operator"]
    s1 = ask(client, h, "Show the top 10 overloaded feeders and generate a bar chart")
    assert s1["status"] == "ok" and s1["chart"]["type"] == "bar" and s1["row_count"] == 10
    s2 = ask(client, h, "Filter only Zone 1.", s1["session_id"])
    assert s2["status"] == "ok" and set(rows(s2).zone) == {"Pune Zone"} and set(rows(s2).asset_id) <= feeders_of(Z1)
    assert any("Zone 1 = Pune Zone" in c for c in s2["changes"]), s2["changes"]
    s3 = ask(client, h, "Compare their loading with yesterday.", s2["session_id"])
    assert s3["status"] == "ok" and list(rows(s3).asset_id) == list(rows(s2).asset_id)
    # same chain, name instead of ordinal; then switch zone by a bare name (same level replaces the filter)
    t1 = ask(client, h, "Show the top 10 overloaded feeders and generate a bar chart")
    t2 = ask(client, h, "Filter only Pune Zone", t1["session_id"])
    assert set(rows(t2).zone) == {"Pune Zone"} and list(rows(t2).asset_id) == list(rows(s2).asset_id)
    t3 = ask(client, h, "Now only Baramati", t2["session_id"])
    assert t3["status"] == "ok" and set(rows(t3).zone) == {"Baramati Zone"} and set(rows(t3).asset_id) <= feeders_of(Z2)
    t4 = ask(client, h, "Filter only Zone 9", t3["session_id"])
    assert t4["status"] == "clarify" and "zone 9" in t4["explanation"].lower()


def test_region_filter_follow_up_and_scope_injection(client, auth, zone1_user):
    h = auth["operator"]
    s1 = ask(client, h, "Show the top 10 feeders by loading")
    s2 = ask(client, h, "Filter only Region 1", s1["session_id"])
    assert s2["status"] == "ok" and s2["state"]["filters"][0]["level"] == "region" and s2["state"]["filters"][0]["value"] == "R1"
    # a user scoped to Zone 1 cannot widen their view by naming the region or the other zone: the scope is injected on top of the filter
    r = client.post("/api/v1/nlq/ask", json={"question": "How many feeders are in Region 1?"}, headers=zone1_user).json()
    assert r["status"] == "ok" and int(rows(r).iloc[0, 0]) == 9           # the region contains the user's whole scope: no narrowing, no widening
    assert any("contains your whole data scope" in n for n in r["notes"]), r["notes"]
    r = client.post("/api/v1/nlq/ask", json={"question": "How many feeders are in Baramati Zone?"}, headers=zone1_user).json()
    assert int(rows(r).iloc[0, 0]) == 0
