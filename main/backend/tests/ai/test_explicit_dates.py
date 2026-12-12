"""Regression (found by the E2E run): an explicit date such as "3 March 1999" was answered as 'today so far'.
Explicit calendar dates are parsed (ISO, '3 March 1999', 'March 3rd, 1999', day-first 03/03/1999) and, when the database holds no data
for them, the answer says so and states the real data range instead of silently answering about a different period."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.modules.ai.nlq.timeparse import explicit_date, parse_time, resolve


@pytest.mark.parametrize("text,expected", [
    ("show feeder loading on 3 March 1999", "1999-03-03"),
    ("energy for March 3rd, 1999", "1999-03-03"),
    ("loading on 1999-03-03", "1999-03-03"),
    ("loading on 03/03/1999", "1999-03-03"),
    ("peak demand on 25 Dec 2025", "2025-12-25"),
    ("demand on 31 February 2026", None),   # invalid calendar date is ignored, not guessed
    ("top 10 feeders right now", None),
])
def test_explicit_date_parsing(text, expected):
    assert explicit_date(text.lower()) == expected


def test_explicit_date_beats_relative_words_and_resolves_to_that_ist_day():
    spec = parse_time("what was the loading on 3 march 1999, not now")
    assert spec == {"kind": "date", "date": "1999-03-03"}
    w = resolve(spec, datetime(2026, 11, 12, 6, 0, tzinfo=timezone.utc))
    assert w.label == "on 1999-03-03" and (w.end - w.start).days == 1 and w.start.year == 1999


def test_relative_expressions_unchanged():
    assert parse_time("compare today's energy with yesterday") is not None
    assert parse_time("last 7 days") == {"kind": "last_n", "n": 7, "unit": "days"}
