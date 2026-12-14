"""Spelling tolerance for the deterministic planner / Copilot router ("Wich feders are overloded?").

Every word the planners understand is in the vocabulary built from `semantic.py` + a list of common question words. A word of >= 5 letters
that is NOT in the vocabulary but is a close match (difflib ratio >= 0.82) of exactly one vocabulary word is replaced; the caller reports the
replacements to the user ("'feders' read as 'feeders'") so nothing is silently rewritten. Names of org units / substations are protected,
ids (anything with a digit or '-') and short words are never touched.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher, get_close_matches

from .semantic import ENTITY_PHRASES, METRIC_PHRASES

_COMMON = """show list display give find identify which what whats how many much top bottom highest lowest worst best average mean maximum minimum total
overloaded overloading overload yesterday today tomorrow compare comparison versus against change chart graph table last days hours minutes week weeks month months
zone zones region regions circle circles division divisions substation substations feeder feeders transformer transformers meter meters consumption energy voltage
voltages loading outage outages alert alerts alarms losses loss technical commercial generation solar battery status report reports generate investigate violations
violation consumers consumer customers customer supply power demand peak daily hourly yearly weekly monthly please where there their these those between within
exceeds exceeding above below under over more less than with without having which feeders loaded current latest history historical forecast health summary
critical grid network overall lost reporting communicated communicate communication since during across every each""".split()

VOCAB: frozenset[str] = frozenset(
    {w for phrase, _ in [*ENTITY_PHRASES, *METRIC_PHRASES] for w in re.findall(r"[a-z]+", phrase)} | set(_COMMON))
_SHORT = {"wich": "which", "whihc": "which", "shwo": "show", "lsit": "list", "whta": "what", "hwo": "how"}
_WORD = re.compile(r"[A-Za-z]+")


def fix(text: str, protect: set[str] | frozenset[str] = frozenset()) -> tuple[str, list[tuple[str, str]]]:
    """Return (corrected text, [(typed, corrected)...]). Text without a correctable typo is returned unchanged."""
    fixes: list[tuple[str, str]] = []

    def repl(m: re.Match[str]) -> str:
        w = m.group(0)
        lw = w.lower()
        if lw in VOCAB or lw in protect:
            return w
        if lw in _SHORT:
            fixes.append((w, _SHORT[lw]))
            return _SHORT[lw].capitalize() if w[0].isupper() else _SHORT[lw]
        if len(lw) < 5:
            return w
        cands = get_close_matches(lw, VOCAB, n=2, cutoff=0.82)
        same_stem = len(cands) == 2 and cands[0].rstrip("s") == cands[1].rstrip("s")  # feeder / feeders: either is fine, the best one is first
        if len(cands) == 1 or same_stem or (len(cands) == 2 and SequenceMatcher(None, lw, cands[0]).ratio() - SequenceMatcher(None, lw, cands[1]).ratio() > 0.05):
            fixes.append((w, cands[0]))
            return cands[0].capitalize() if w[0].isupper() else cands[0]
        return w

    out = re.sub(r"(?<![\w-])[A-Za-z]{4,}(?![\w-])", repl, text)
    return (out, fixes) if fixes else (text, [])


def note(fixes: list[tuple[str, str]]) -> str:
    return "Spelling: " + ", ".join(f"'{a}' read as '{b}'" for a, b in fixes[:4]) + "."
