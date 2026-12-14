"""Copilot resolves org units by NAME and ORDINAL ALIAS over the MSEDCL-style hierarchy (Region > Zone > ...): the dashboard fixture's
units are renamed to Pune Region / Pune Zone (= "Zone 1") / Baramati Zone (= "Zone 2"); membership is derived from the fixture arrays
(`zone_of`, code based), never from the service."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.db import get_engine
from tests.copilot.helpers import card, expected_above, table_ids, zone_of


@pytest.fixture()
def msedcl_names(net):
    with get_engine().begin() as c:
        c.execute(text("UPDATE org_units SET name = CASE unit_id WHEN 'R1' THEN 'Pune Region' WHEN 'Z1' THEN 'Pune Zone' WHEN 'Z2' THEN 'Baramati Zone' "
                       "WHEN 'Z1S' THEN 'Shivajinagar Sub-division' WHEN 'Z2S' THEN 'Baramati Urban Sub-division' ELSE name END"))
    yield net


def _above80(net):
    return expected_above(net, 80.0)


@pytest.mark.parametrize("ref", ["Pune Zone", "pune zone", "Zone 1", "zone one", "Z1"])
def test_native_list_refinement_by_name_and_ordinal(ask, msedcl_names, ref):
    net = msedcl_names
    a = ask("Identify transformers operating above 80% capacity")
    ids = table_ids(a, "asset_id")
    assert ids == _above80(net)
    r = ask(f"Show only those in {ref}", session_id=a["session_id"])
    assert r["intent"] == "refine_last"
    assert table_ids(r, "asset_id") == [i for i in ids if zone_of(net, i) == "Zone 1"] and table_ids(r, "asset_id")


def test_second_zone_and_bare_name_and_region(ask, msedcl_names):
    net = msedcl_names
    z2 = [i for i in expected_above(net, 80.0) if zone_of(net, i) == "Zone 2"]
    for ref in ("Baramati Zone", "Baramati", "Zone 2"):
        a = ask("Identify transformers operating above 80% capacity")   # fresh conversation: an empty refinement ends the list context
        r = ask(f"Show only those in {ref}", session_id=a["session_id"])
        if z2:
            assert table_ids(r, "asset_id") == z2, ref
        else:
            assert r["status"] == "empty", (ref, r["answer"])
    a = ask("Identify transformers operating above 80% capacity")
    r = ask("Show only those in Region 1", session_id=a["session_id"])   # the region holds both zones: nothing is dropped
    assert table_ids(r, "asset_id") == table_ids(a, "asset_id")


def test_direct_question_with_zone_name(ask, msedcl_names):
    net = msedcl_names
    exp = [i for i in expected_above(net, 80.0) if zone_of(net, i) == "Zone 1"]
    m = ask("Identify transformers operating above 80% capacity in Pune Zone")
    assert m["intent"] == "transformer_loading" and table_ids(m, "asset_id") == exp and "Pune Zone" in m["answer"]
    m2 = ask("Identify transformers operating above 80% capacity in Zone 1")
    assert table_ids(m2, "asset_id") == exp and "Pune Zone" in m2["answer"]          # the alias is shown as the real unit
    m3 = ask("Identify transformers operating above 80% capacity in Region 1")
    assert table_ids(m3, "asset_id") == expected_above(net, 80.0)


def test_unknown_unit_is_not_found_not_an_empty_success(ask, msedcl_names):
    for q in ("Identify transformers operating above 80% capacity in Zone 9", "Identify transformers operating above 80% capacity in Nagpur Zone"):
        m = ask(q)
        assert m["intent"] == "transformer_loading" and m["status"] == "empty"
        assert "could not find" in m["answer"].lower() and not [c for c in m["cards"] if c["type"] == "table"], m["answer"]
    a = ask("Identify transformers operating above 80% capacity")
    r = ask("Show only those in Zone 9", session_id=a["session_id"])
    assert r["status"] == "empty" and "could not find" in r["answer"].lower() and "Pune Zone" in r["answer"]
