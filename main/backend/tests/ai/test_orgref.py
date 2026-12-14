"""Pure unit tests (no DB) of the shared org-unit reference resolver used by the NLQ planner and the Copilot:
names (with/without the level word, case-insensitive) AND ordinal aliases ("Zone 1", "Circle 3") over the MSEDCL-style hierarchy."""
from __future__ import annotations

import pytest

from app.modules.assets.orgref import OrgIndex

ROWS = """DISCOM-01|discom|MSEDCL (synthetic demo)
R1|region|Pune Region
Z1|zone|Pune Zone
Z1-C1|circle|Rastapeth Urban Circle
Z1-C1-D1|division|Rastapeth Division
Z1-C1-D1-S1|subdivision|Shivajinagar Sub-division
Z1-C1-D1-S2|subdivision|Camp Sub-division
Z1-C2|circle|Ganeshkhind Urban Circle
Z1-C2-D2|division|Kothrud Division
Z1-C2-D2-S1|subdivision|Kothrud Sub-division
Z2|zone|Baramati Zone
Z2-C1|circle|Baramati Circle
Z2-C1-D1|division|Baramati Division
Z2-C2|circle|Solapur Circle"""
UNITS = [dict(zip(("unit_id", "level", "name"), r.split("|"))) | {"id": i} for i, r in enumerate(ROWS.splitlines(), 1)]
IX = OrgIndex(UNITS)


@pytest.mark.parametrize("q,uid", [
    ("Pune Zone", "Z1"), ("pune zone", "Z1"), ("PUNE ZONE", "Z1"), ("Baramati Zone", "Z2"), ("Rastapeth Urban Circle", "Z1-C1"),
    ("rastapeth urban circle", "Z1-C1"), ("Kothrud Division", "Z1-C2-D2"), ("Kothrud Sub-division", "Z1-C2-D2-S1"),
    ("Kothrud Subdivision", "Z1-C2-D2-S1"), ("Pune Region", "R1"), ("Solapur", "Z2-C2"), ("Z1-C2", "Z1-C2"), ("z2", "Z2"),
])
def test_names_and_ids_resolve(q, uid):
    r = IX.resolve(q)
    assert r.status == "found" and r.unit["unit_id"] == uid, (q, r)


@pytest.mark.parametrize("q,uid", [
    ("Zone 1", "Z1"), ("zone 2", "Z2"), ("Zone two", "Z2"), ("Region 1", "R1"), ("Circle 1", "Z1-C1"), ("Circle 3", "Z2-C1"), ("circle 4", "Z2-C2"),
    ("Division 3", "Z2-C1-D1"), ("Sub-division 2", "Z1-C1-D1-S2"), ("subdivision 3", "Z1-C2-D2-S1"),
])
def test_ordinal_alias_is_nth_unit_of_level_by_unit_id(q, uid):
    r = IX.resolve(q)
    assert r.status == "found" and r.unit["unit_id"] == uid and r.how == "ordinal", (q, r)


def test_alias_and_description_wording():
    z1 = IX.resolve("Pune Zone").unit
    assert IX.alias_of(z1) == "Zone 1" and IX.describe(z1) == "Zone 1 = Pune Zone"
    assert IX.describe(IX.resolve("Region 1").unit) == "Region 1 = Pune Region"


def test_bare_name_prefers_highest_level_and_reports_alternatives():
    r = IX.resolve("Baramati")  # zone, circle and division all carry the name
    assert r.status == "found" and r.unit["unit_id"] == "Z2" and {c["unit_id"] for c in r.candidates} >= {"Z2-C1", "Z2-C1-D1"}
    assert "Baramati Zone" in r.message
    assert IX.resolve("Baramati Circle").unit["unit_id"] == "Z2-C1"  # the level word restricts the match


def test_unknown_and_ambiguous_are_honest():
    assert IX.resolve("Zone 7").status == "not_found" and "2 zones" in IX.resolve("Zone 7").message
    assert IX.resolve("Region 2").status == "not_found"
    assert IX.resolve("Nagpur Zone").status == "not_found"
    assert IX.resolve("Pune Circle").status == "not_found"  # the name exists, but not at that level
    amb = IX.resolve("Urban")
    assert amb.status == "ambiguous" and {c["unit_id"] for c in amb.candidates} == {"Z1-C1", "Z1-C2"}
    assert IX.resolve("MSEDCL").status == "not_found"  # the DISCOM root is never a filter target


def test_find_in_text():
    f = lambda t: ([r.unit["unit_id"] for r in IX.find_in_text(t)[0]], [(p.status, p.query) for p in IX.find_in_text(t)[1]])  # noqa: E731
    assert f("Filter only Zone 1.") == (["Z1"], [])
    assert f("top 10 overloaded feeders in Baramati") == (["Z2"], [])
    assert f("show feeders in Pune Zone") == (["Z1"], [])
    assert f("loading in Rastapeth Urban Circle today") == (["Z1-C1"], [])
    assert f("Compare Zone 1 and Baramati Zone")[0] == ["Z1", "Z2"]
    assert f("feeders for region 1") == (["R1"], [])
    assert f("in Nagpur Zone") == ([], [("not_found", "nagpur zone")])
    assert f("zone 9")[1] == [("not_found", "zone 9")]
    for neutral in ("in the last 24 hours", "per zone", "feeders in each zone", "by zone", "in this circle", "Show the number of feeders per region as a pie chart",
                    "number of feeders in each zone", "top transformers of every circle", "count of feeders per division"):
        assert f(neutral) == ([], []), neutral
    assert f("feeders in Kothrud substation") == ([], [])  # a substation named like a sub-division is not an org filter
