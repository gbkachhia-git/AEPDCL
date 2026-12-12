"""Pure unit tests: mapping/transform engine and sequence tracker (no DB, no simulator)."""
from __future__ import annotations

import pytest

from app.modules.ingestion.pipeline import SeqTracker
from app.modules.integration import mapping as mp
from app.modules.integration.mapping import MappingRule, apply_rules, validate_rule


def R(src, tgt, t="none", **p):
    return MappingRule(src, tgt, t, p)


# ------------------------------------------------------------------ mapping engine
def test_rename_moves_and_dotted_targets():
    out, errs = apply_rules([R("meter_id", "asset_id", "rename"), R("kw", "values.p_kw")], {"meter_id": "MTR-1", "kw": 12.5})
    assert not errs and out["asset_id"] == "MTR-1" and "meter_id" not in out and out["values"]["p_kw"] == 12.5


@pytest.mark.parametrize("conv,inp,expected", [("w_to_kw", 1500, 1.5), ("v_to_kv", 11000, 11.0), ("wh_to_kwh", 2500, 2.5), ("pct_to_pu", 95, 0.95),
                                               ("c_to_f", 100, 212.0), ("a_to_ka", 250, 0.25), ("mw_to_kw", 1.2, 1200.0)])
def test_unit_conversions(conv, inp, expected):
    out, errs = apply_rules([R("x", "y", "unit", conversion=conv)], {"x": inp})
    assert not errs and out["y"] == pytest.approx(expected)


def test_scale_offset_round_clamp_cast():
    out, errs = apply_rules([R("a", "a1", "scale", factor=0.001), R("b", "b1", "offset", offset=-273.15), R("c", "c1", "round", digits=1),
                             R("d", "d1", "clamp", min=0, max=1), R("e", "e1", "cast", to="int")], {"a": 2500, "b": 300, "c": 3.14159, "d": 7, "e": "42.0"})
    assert not errs
    assert out["a1"] == pytest.approx(2.5) and out["b1"] == pytest.approx(26.85) and out["c1"] == 3.1 and out["d1"] == 1.0 and out["e1"] == 42


def test_enum_default_template_and_datetime_cast():
    rec = {"state": "ON", "site": "SS01", "n": 3, "t": 1_700_000_000}
    out, errs = apply_rules([R("state", "closed", "enum", map={"ON": "closed", "OFF": "open"}), R("missing", "asset_type", "default", value="smart_meter"),
                             R("x", "label", "template", template="{site}-{n}"), R("t", "ts", "cast", to="datetime")], rec)
    assert not errs and out["closed"] == "closed" and out["asset_type"] == "smart_meter" and out["label"] == "SS01-3"
    assert out["ts"].endswith("Z") and out["ts"].startswith("2023-11-14")


def test_errors_never_raise_and_required_missing_reported():
    out, errs = apply_rules([R("x", "y", "scale", factor=2), R("nope", "z", "none")], {"x": "not-a-number"})
    assert len(errs) == 1 and "x→y" in errs[0]
    r = MappingRule("must", "t", "none", {}, required=True)
    _, errs2 = apply_rules([r], {"other": 1})
    assert errs2 == ["required source field 'must' missing"]
    _, errs3 = apply_rules([R("v", "w", "enum", map={"a": 1})], {"v": "zzz"})
    assert errs3 and "not in enum map" in errs3[0]


def test_input_record_not_mutated():
    rec = {"a": {"b": 1}}
    out, _ = apply_rules([R("a.b", "a.c", "scale", factor=3)], rec)
    assert rec == {"a": {"b": 1}} and out["a"]["c"] == 3.0


@pytest.mark.parametrize("t,p,bad", [("scale", {}, True), ("scale", {"factor": 2}, False), ("unit", {"conversion": "nope"}, True), ("enum", {}, True),
                                     ("cast", {"to": "uuid"}, True), ("bogus", {}, True), ("default", {}, True), ("template", {"template": "{x}"}, False)])
def test_validate_rule(t, p, bad):
    assert (validate_rule(t, p) is not None) is bad


# ------------------------------------------------------------------ sequence tracker
def test_seq_in_order_no_gaps_no_dups():
    gaps = []
    t = SeqTracker(lag=10, on_gap=gaps.append)
    assert all(t.observe(s) == "new" for s in range(100, 200))
    t.finalize()
    assert t.gaps == 0 and not gaps


def test_seq_duplicate_detected():
    t = SeqTracker(lag=10)
    for s in (1, 2, 3, 3):
        v = t.observe(s)
    assert v == "duplicate"
    assert t.observe(2) == "duplicate"  # even after the contiguous prefix was compacted, a re-delivered seq is still recognised


def test_seq_late_arrival_after_gap_was_declared():
    t = SeqTracker(lag=3)
    for s in (1, 2, 3, 6, 7, 8, 9, 10):  # 4 and 5 missing → declared as gaps once 3 newer seqs were seen
        t.observe(s)
    assert t.gaps == 2
    assert t.observe(4) == "late"  # arrives after being declared lost: accepted (data is still valid) but counted as late, not a duplicate


def test_seq_gap_declared_after_lag_and_finalize():
    got = []
    t = SeqTracker(lag=5, on_gap=got.append)
    for s in [1, 2, 3, 5, 6, 7, 8, 9, 10, 11]:  # 4 missing
        t.observe(s)
    assert t.gaps == 1 and sum(got) == 1  # declared once lag (5) newer seqs were seen
    t2 = SeqTracker(lag=1000)
    for s in [1, 2, 4, 5, 8]:
        t2.observe(s)
    assert t2.gaps == 0  # still within reorder tolerance
    assert t2.finalize() == 3  # 3, 6, 7


def test_seq_reorder_within_lag_is_not_a_gap():
    t = SeqTracker(lag=50)
    order = [1, 2, 4, 3, 6, 5, 7, 9, 8, 10]
    assert all(t.observe(s) == "new" for s in order)
    assert t.finalize() == 0


def test_seq_restart_detection():
    restarts = []
    t = SeqTracker(lag=10, restart_jump=100, on_restart=lambda: restarts.append(1))
    for s in range(5000, 5050):
        t.observe(s)
    assert t.observe(3) == "new" and t.restarts == 1 and restarts == [1]  # simulator regenerated: seq went far backwards
    assert t.observe(5000 + 20, retained=True) in ("new", "late")  # retained messages never trigger a restart


def test_first_message_being_a_retained_old_seq_does_not_fake_a_huge_gap():
    """Regression: after (re)subscribing, the broker first delivers RETAINED switch status messages carrying old `seq`
    values. Starting tracking from one of them used to declare ~80 000 phantom gaps once live traffic (seq ≈ 79 000) arrived."""
    t = SeqTracker(lag=10)
    assert t.observe(5, retained=True) == "late"  # no tracking started
    for s in range(79_000, 79_050):
        assert t.observe(s) == "new"
    assert t.observe(12, retained=True) == "late"
    t.finalize()
    assert t.gaps == 0 and t.restarts == 0
