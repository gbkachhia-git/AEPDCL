"""Natural-language time expressions -> concrete [start, end) windows anchored on the DATA clock.

The anchor is the newest telemetry timestamp (so an accelerated or paused simulator still gives meaningful "today"/"yesterday").
Day boundaries use the configured time zone (default Asia/Kolkata).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NUM_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "hundred": 100,
}


def to_number(tok: str) -> float | None:
    tok = tok.lower().strip()
    if tok in NUM_WORDS:
        return float(NUM_WORDS[tok])
    try:
        return float(tok.replace(",", ""))
    except ValueError:
        return None


@dataclass
class Window:
    start: datetime
    end: datetime
    label: str

    def iso(self) -> tuple[str, str]:
        return self.start.astimezone(timezone.utc).isoformat(), self.end.astimezone(timezone.utc).isoformat()


_UNITS = {"minute": "minutes", "min": "minutes", "hour": "hours", "hr": "hours", "day": "days", "week": "weeks", "month": "months"}


_MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}
_MON_RE = "|".join(sorted(_MONTHS, key=len, reverse=True)) + "|" + "|".join(m[:3] for m in _MONTHS)


def explicit_date(t: str) -> str | None:
    """An explicit calendar date in the text -> 'YYYY-MM-DD' (or None): ISO 2026-03-03, '3 March 1999', 'March 3rd, 1999', day-first 03/03/1999."""
    from datetime import date

    def ok(y: int, m: int, d: int) -> str | None:
        try:
            return date(y, m, d).isoformat()
        except ValueError:
            return None

    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t)
    if m:
        return ok(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MON_RE})[a-z]*\.?,?\s+(\d{{4}})\b", t)
    if m:
        mon = _MONTHS.get(m.group(2)) or next(v for k, v in _MONTHS.items() if k.startswith(m.group(2)))
        return ok(int(m.group(3)), mon, int(m.group(1)))
    m = re.search(rf"\b({_MON_RE})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", t)
    if m:
        mon = _MONTHS.get(m.group(1)) or next(v for k, v in _MONTHS.items() if k.startswith(m.group(1)))
        return ok(int(m.group(3)), mon, int(m.group(2)))
    m = re.search(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b", t)  # day-first (Indian convention)
    if m:
        return ok(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def parse_time(text: str) -> dict | None:
    """Return a time spec dict or None. Specs: {kind: latest|today|yesterday|last_n|this_week|this_month|last_month|last_week|date, n, unit, date}."""
    t = text.lower()
    d = explicit_date(t)
    if d:  # an explicit calendar date always wins over relative words ("on 3 March 1999 ... now" must not mean "latest")
        return {"kind": "date", "date": d}
    if re.search(r"\b(right now|currently|at present|as of now|current|latest|now)\b", t):
        return {"kind": "latest"}
    if re.search(r"\byesterday\b", t) and not re.search(r"\b(compare|vs|versus|with|against)\b.{0,25}\byesterday\b|\byesterday\b.{0,20}\b(vs|versus)\b", t):
        return {"kind": "yesterday"}
    if re.search(r"\btoday('s)?\b", t) and not re.search(r"\b(vs|versus)\b", t):
        return {"kind": "today"}
    m = re.search(r"\b(?:last|past|previous)\s+(\d+|one|two|three|four|five|six|seven|ten|twelve|fifteen|thirty)?\s*(minute|min|hour|hr|day|week|month)s?\b", t)
    if m:
        n = to_number(m.group(1)) if m.group(1) else 1
        unit = _UNITS[m.group(2)]
        n = int(n or 1)
        if unit == "months" and n == 1 and not m.group(1):
            return {"kind": "last_month"}
        if unit == "weeks":
            return {"kind": "last_n", "n": n * 7, "unit": "days"}
        if unit == "months":
            return {"kind": "last_n", "n": n * 30, "unit": "days"}
        return {"kind": "last_n", "n": n, "unit": unit}
    if re.search(r"\bthis week\b", t):
        return {"kind": "this_week"}
    if re.search(r"\bthis month\b|\bmonth[- ]to[- ]date\b|\bmtd\b", t):
        return {"kind": "this_month"}
    if re.search(r"\blast month\b|\bprevious month\b", t):
        return {"kind": "last_month"}
    if re.search(r"\blast week\b", t):
        return {"kind": "last_week"}
    if re.search(r"\btoday\b", t):
        return {"kind": "today"}
    if re.search(r"\byesterday\b", t):
        return {"kind": "yesterday"}
    return None


def resolve(spec: dict | None, anchor: datetime, tz_name: str = "Asia/Kolkata") -> Window | None:
    """Concrete window for a spec. 'latest' -> None (point in time)."""
    if not spec or spec.get("kind") == "latest":
        return None
    tz = ZoneInfo(tz_name)
    a = anchor.astimezone(tz)
    midnight = a.replace(hour=0, minute=0, second=0, microsecond=0)
    k = spec["kind"]
    if k == "date":
        y, mo, d = (int(x) for x in spec["date"].split("-"))
        start = datetime(y, mo, d, tzinfo=tz)
        return Window(start, start + timedelta(days=1), f"on {spec['date']}")
    if k == "today":
        return Window(midnight, a, "today so far")
    if k == "yesterday":
        return Window(midnight - timedelta(days=1), midnight, "yesterday")
    if k == "last_n":
        n, unit = int(spec.get("n", 24)), spec.get("unit", "hours")
        return Window(a - timedelta(**{unit: n}), a, f"last {n} {unit}")
    if k == "this_week":
        return Window(midnight - timedelta(days=midnight.weekday()), a, "this week so far")
    if k == "last_week":
        this_mon = midnight - timedelta(days=midnight.weekday())
        return Window(this_mon - timedelta(days=7), this_mon, "last week")
    if k == "this_month":
        return Window(midnight.replace(day=1), a, "this month so far")
    if k == "last_month":
        first = midnight.replace(day=1)
        prev_last = first - timedelta(days=1)
        return Window(prev_last.replace(day=1), first, "last month")
    return None


def shift_window(w: Window, kind: str, tz_name: str = "Asia/Kolkata") -> Window:
    """The comparison window for 'yesterday' / 'previous_period' / 'last_week' / 'last_month'."""
    tz = ZoneInfo(tz_name)
    if kind == "yesterday":
        return Window(w.start - timedelta(days=1), w.end - timedelta(days=1), "same period yesterday")
    if kind == "last_week":
        return Window(w.start - timedelta(days=7), w.end - timedelta(days=7), "same period last week")
    if kind == "last_month":
        s = w.start.astimezone(tz)
        e = w.end.astimezone(tz)
        ps = (s.replace(day=1) - timedelta(days=1)).replace(day=1)
        span = e - s
        return Window(ps, ps + span, "same period last month")
    span = w.end - w.start  # previous_period
    return Window(w.start - span, w.start, "previous period")


def sql_ts(d: datetime) -> str:
    """Literal usable in generated SQL (always UTC, explicit type)."""
    return "TIMESTAMPTZ '" + d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S+00") + "'"
