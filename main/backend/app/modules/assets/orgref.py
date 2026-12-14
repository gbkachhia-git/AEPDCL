"""Resolve a user's reference to an organisation unit — by NAME or by ORDINAL ALIAS.

The utility follows ``DISCOM → Region → Zone → Circle → Division → Sub-division`` and its units carry real (or MSEDCL-style placeholder)
names such as "Pune Zone", "Baramati Zone" or "Rastapeth Urban Circle". Operators, however, say "Zone 1", "in Baramati" or
"Rastapeth Urban Circle". This module accepts all of them, pure-python over a list of unit dicts so the NLQ planner, the Copilot and the
tests share ONE resolution rule:

* **unit id**            ``Z1``, ``z1-c2``                        (case-insensitive)
* **exact name**         ``Pune Zone`` / ``pune zone``            (case-insensitive, "Sub-division" == "subdivision")
* **ordinal alias**      ``Zone 1``, ``zone two``, ``Region 1``, ``Circle 3``  = the Nth unit of that level ordered by unit_id (natural order)
* **name with or without the level word**   ``Pune``, ``in Baramati``, ``Rastapeth Urban``, ``Kothrud Division``
  - a level word restricts the match to that level; without it the HIGHEST level that matches wins and the other levels are reported
    as alternatives (so "Baramati" = Baramati Zone, not Baramati Circle) — unless several units of that level match → ``ambiguous``.

Never guesses silently: an unknown name/ordinal returns ``not_found`` (with the units that do exist), several equal matches ``ambiguous``.
The DISCOM root is never a filter target (filtering to the whole utility is "no filter").
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.modules.assets.constants import ORG_LEVEL_LABELS, ORG_LEVEL_RANK

LEVELS = ("region", "zone", "circle", "division", "subdivision")  # filterable levels, broadest first
NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
             "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
_LEVEL_WORD = r"(?:region|zone|circle|division|subdivision)"
_NUMW = "|".join(sorted(NUM_WORDS, key=len, reverse=True))
ORDINAL_RE = re.compile(rf"\b({_LEVEL_WORD})s?\s*(?:no\.?|number|#|[-:])?\s*(\d+|{_NUMW})\b", re.I)
_STOP = {"the", "this", "that", "each", "every", "a", "an", "any", "all", "which", "same", "my", "our", "its", "their", "whole", "entire",
         "one", "other", "another", "particular", "following", "respective", "given", "selected", "current", "last", "first"}
_TRIGGER = r"(?:in|within|for|at|of|only|just|from|inside|under|across|around)"
# words that can never be part of a unit NAME in a question ("number of feeders per zone", "in each circle"): such phrases are not name mentions
_GENERIC = _STOP | {"per", "by", "in", "of", "at", "for", "on", "to", "from", "within", "and", "or", "with", "vs", "versus", "than", "number", "count", "total",
                    "top", "bottom", "average", "avg", "loading", "voltage", "energy", "feeder", "feeders", "dt", "dts", "transformer", "transformers",
                    "substation", "substations", "meter", "meters", "consumer", "consumers", "alert", "alerts", "outage", "outages", "asset", "assets",
                    "ptr", "ptrs", "solar", "bess", "losses", "loss", "power", "demand", "load", "wise", "overloaded", "highest", "lowest", "most", "least"}


def norm(t: str) -> str:
    """Lower-case, "Sub-division"/"sub division" -> "subdivision", punctuation (except inner hyphen/digits) -> space."""
    t = (t or "").lower().replace("’", "'")
    t = re.sub(r"sub[\s-]+division", "subdivision", t)
    t = re.sub(r"[^a-z0-9\- ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def natural_key(s: str) -> list[Any]:
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", (s or "").upper())]


def level_label(level: str, labels: dict[str, str] | None = None) -> str:
    return (labels or ORG_LEVEL_LABELS).get(level, level.title())


def _core_words(name_norm: str) -> list[str]:
    return [w for w in name_norm.split() if not re.fullmatch(rf"{_LEVEL_WORD}s?", w)]


def _level_hint(name_norm: str) -> str | None:
    for w in name_norm.split():
        m = re.fullmatch(rf"({_LEVEL_WORD})s?", w)
        if m:
            return m.group(1)
    return None


@dataclass
class OrgRef:
    status: str  # found | ambiguous | not_found
    query: str
    unit: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)  # ambiguous: the equal matches; found: lower-priority alternatives
    how: str = ""  # unit_id | name | ordinal | core | partial
    alias: str | None = None  # "Zone 1" when the unit was reached through (or can be described by) its ordinal alias
    message: str = ""


class OrgIndex:
    """Index over the org units (list of dicts with id, unit_id, name, level)."""

    def __init__(self, units: Iterable[dict[str, Any]], labels: dict[str, str] | None = None):
        self.labels = labels or ORG_LEVEL_LABELS
        self.units = [u for u in units if u.get("level") != "discom"]
        self.by_level: dict[str, list[dict[str, Any]]] = {}
        for u in sorted(self.units, key=lambda x: natural_key(x["unit_id"])):
            self.by_level.setdefault(u["level"], []).append(u)
        self._norm = {u["unit_id"]: norm(u["name"]) for u in self.units}
        self._core = {u["unit_id"]: _core_words(self._norm[u["unit_id"]]) for u in self.units}
        dup: dict[str, int] = {}
        for n in self._norm.values():
            dup[n] = dup.get(n, 0) + 1
        self._dup_names = {n for n, c in dup.items() if c > 1}

    # ------------------------------------------------------------------ aliases
    def ordinal_of(self, unit: dict[str, Any]) -> int | None:
        lst = self.by_level.get(unit.get("level"), [])
        for i, u in enumerate(lst):
            if u["unit_id"] == unit["unit_id"]:
                return i + 1
        return None

    def alias_of(self, unit: dict[str, Any]) -> str | None:
        n = self.ordinal_of(unit)
        return f"{level_label(unit['level'], self.labels)} {n}" if n else None

    def describe(self, unit: dict[str, Any]) -> str:
        """"Zone 1 = Pune Zone" (the ordinal alias plus the real name)."""
        a = self.alias_of(unit)
        return f"{a} = {unit['name']}" if a and norm(a) != norm(unit["name"]) else unit["name"]

    def summary_of_level(self, level: str) -> str:
        lst = self.by_level.get(level, [])
        lab = level_label(level, self.labels)
        if not lst:
            return f"this network has no {lab.lower()} level"
        return f"this network has {len(lst)} {lab.lower()}{'' if len(lst) == 1 else 's'}: " + ", ".join(f"{self.alias_of(u)} = {u['name']}" for u in lst[:8]) + (" …" if len(lst) > 8 else "")

    def ref_for_filter(self, unit: dict[str, Any]) -> str:
        """The string to hand to name-based matchers (unit name unless it is not unique)."""
        n = self._norm.get(unit["unit_id"])
        return unit["unit_id"] if n in self._dup_names else unit["name"]

    # ------------------------------------------------------------------ resolution
    def resolve(self, ref: str) -> OrgRef:
        raw = (ref or "").strip()
        q = norm(raw)
        if not q:
            return OrgRef("not_found", raw, message="No organisation unit given.")
        # 1. unit id
        for u in self.units:
            if u["unit_id"].lower() == raw.lower():
                return OrgRef("found", raw, u, how="unit_id", alias=self.alias_of(u))
        # 2. exact (normalised) full name
        exact = [u for u in self.units if self._norm[u["unit_id"]] == q]
        if exact:
            return self._pick(raw, exact, "name")
        # 3. ordinal alias
        m = ORDINAL_RE.fullmatch(raw.strip().lower().replace("sub-division", "subdivision").replace("sub division", "subdivision"))
        if m:
            level = m.group(1).lower()
            tok = m.group(2).lower()
            n = int(tok) if tok.isdigit() else NUM_WORDS.get(tok)
            lst = self.by_level.get(level, [])
            if n and 1 <= n <= len(lst):
                u = lst[n - 1]
                return OrgRef("found", raw, u, how="ordinal", alias=f"{level_label(level, self.labels)} {n}")
            return OrgRef("not_found", raw, message=f"I could not find {level_label(level, self.labels)} {n or tok}: {self.summary_of_level(level)}.")
        # 4. name with / without the level word
        hint = _level_hint(q)
        core = _core_words(q)
        if not core:
            return OrgRef("not_found", raw, message=f"'{raw}' does not name an organisation unit.")
        pool = [u for u in self.units if hint is None or u["level"] == hint]
        tier_a = [u for u in pool if self._core[u["unit_id"]] == core]
        if tier_a:
            return self._pick(raw, tier_a, "core", others=[u for u in self.units if u not in tier_a and self._core[u["unit_id"]] == core])
        tier_b = [u for u in pool if _contains_seq(self._core[u["unit_id"]], core)]
        if tier_b:
            return self._pick(raw, tier_b, "partial")
        known = ", ".join(u["name"] for u in self.units[:6])
        return OrgRef("not_found", raw, message=f"I could not find an organisation unit named '{raw}' (e.g. {known}).")

    def _pick(self, raw: str, cands: list[dict[str, Any]], how: str, others: list[dict[str, Any]] | None = None) -> OrgRef:
        best_rank = min(ORG_LEVEL_RANK.get(u["level"], 99) for u in cands)
        top = [u for u in cands if ORG_LEVEL_RANK.get(u["level"], 99) == best_rank]
        rest = [u for u in cands if u not in top] + [u for u in (others or []) if u not in top]
        if len(top) > 1:
            names = ", ".join(f"{u['name']} ({u['unit_id']})" for u in top[:6])
            return OrgRef("ambiguous", raw, candidates=top, how=how,
                          message=f"'{raw}' matches several {level_label(top[0]['level'], self.labels).lower()} units: {names}. Which one do you mean?")
        u = top[0]
        msg = ""
        if rest and how != "name":
            msg = f"Taking '{raw}' as {u['name']}" + (f" (it also matches {', '.join(x['name'] for x in rest[:4])})" if rest else "") + "."
        return OrgRef("found", raw, u, candidates=rest, how=how, alias=self.alias_of(u), message=msg)

    # ------------------------------------------------------------------ free text
    def find_in_text(self, text: str) -> tuple[list[OrgRef], list[OrgRef]]:
        """(resolved, problems): every unit mentioned in a sentence + the mentions that could not be resolved.

        Recognised: full unit names ("Pune Zone"), ordinals ("Zone 1", "circle three"), unit ids ("Z1-C2"), and — after
        in/within/for/at/of/only/just — the bare name with or without a level word ("in Baramati", "for Pune Zone")."""
        t = " " + norm(text) + " "
        found: list[OrgRef] = []
        problems: list[OrgRef] = []
        seen: set[str] = set()

        def add(r: OrgRef) -> None:
            if r.status == "found" and r.unit["unit_id"] not in seen:
                seen.add(r.unit["unit_id"])
                found.append(r)
            elif r.status != "found":
                problems.append(r)

        used: list[tuple[int, int]] = []

        def free(a: int, b: int) -> bool:
            return all(b <= x or a >= y for x, y in used)

        # unit ids ("z1-c2")
        for m in re.finditer(r"(?<![\w-])(z\d+(?:-c\d+(?:-d\d+(?:-s\d+)?)?)?|r\d+)(?![\w-])", t):
            r = self.resolve(m.group(1))
            if r.status == "found":
                used.append(m.span())
                add(r)
        # ordinals
        for m in ORDINAL_RE.finditer(t):
            if not free(*m.span()):
                continue
            used.append(m.span())
            add(self.resolve(f"{m.group(1)} {m.group(2)}"))
        # full names, longest first
        for u in sorted(self.units, key=lambda x: -len(self._norm[x["unit_id"]])):
            n = self._norm[u["unit_id"]]
            if len(n) < 4:
                continue
            for m in re.finditer(rf"(?<![\w-]){re.escape(n)}(?![\w-])", t):
                if free(*m.span()) and not re.match(r"\s+(?:substation|s/s|ss)\b", t[m.end():m.end() + 14]):
                    used.append(m.span())
                    add(self.resolve(u["name"]) if n not in self._dup_names else OrgRef("found", u["name"], u, how="name", alias=self.alias_of(u)))
        # trigger + core name (+ optional level word):  "in Baramati", "for Rastapeth Urban circle"
        cores = sorted({" ".join(c) for c in self._core.values() if c}, key=lambda c: -len(c))
        for c in cores:
            for m in re.finditer(rf"(?<![\w-]){_TRIGGER}\s+(?:the\s+)?({re.escape(c)})(?:\s+({_LEVEL_WORD}))?(?![\w-])", t):
                if not free(m.start(1), m.end()):
                    continue
                if re.match(r"\s+(?:substation|s/s|ss)\b", t[m.end():m.end() + 14]):
                    continue
                used.append((m.start(1), m.end()))
                add(self.resolve(f"{m.group(1)} {m.group(2)}" if m.group(2) else m.group(1)))
        # unknown "<name> <level word>" after a trigger ("in Nagpur Zone") → honest not-found
        for m in re.finditer(rf"(?<![\w-]){_TRIGGER}\s+(?:the\s+)?([a-z][a-z-]*(?:\s+[a-z][a-z-]*){{0,2}}?)\s+({_LEVEL_WORD})(?![\w-])", t):
            if not free(m.start(1), m.end()):
                continue
            words = [w for w in m.group(1).split() if w not in _STOP]
            if not words or any(w in _GENERIC for w in words):
                continue
            ref = f"{' '.join(words)} {m.group(2)}"
            r = self.resolve(ref)
            if r.status != "found":
                used.append((m.start(1), m.end()))
                add(r)
            elif r.unit["unit_id"] not in seen:
                used.append((m.start(1), m.end()))
                add(r)
        return found, problems


def _contains_seq(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return n > 0 and any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def load_index(db) -> OrgIndex:
    from sqlalchemy import select

    from app.models.assets import OrgUnit
    from app.modules.assets import service as svc

    units = [{"id": u.id, "unit_id": u.unit_id, "name": u.name, "level": u.level} for u in db.scalars(select(OrgUnit))]
    return OrgIndex(units, svc.level_labels(db))
