"""Deterministic intent router (no LLM needed).

`route(message, state)` maps a user message (plus the remembered conversation context) to an :class:`Intent` — a tool and its
arguments, or a built-in behaviour (help, refuse-an-action, explain-last, refine-last-list).  Rules are ordered; the first match wins.
The router understands utility vocabulary (DT, PTR, OLTC, tie/NOP, AT&C, SAIDI, PF …) and resolves pronouns against the last answer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.copilot.t_ops import match_report

ASSET_RE = re.compile(r"\b(DT-\d{3,5}|PTR-SS\d{2}-\d|FDR-SS\d{2}-\d{2}|SS\d{2}|MTR-\d{3,6}|SOL-\d{2}|BESS-\d{2})\b", re.I)
ZONE_RE = re.compile(r"\b(zone|region|circle)\s*[-:#]?\s*(\d+|one|two|three|four)\b", re.I)
_NUMW = {"one": "1", "two": "2", "three": "3", "four": "4"}
PCT_RE = re.compile(r"(?:above|over|exceed(?:ing|s|ed)?|more than|greater than|higher than|beyond|>=?)\s*(\d{2,3}(?:\.\d+)?)\b\s*(?:%|percent|per cent)?(?!\s*(?:kva|kw|mw|mva|kv|v|a|hz))", re.I)
TOPN_RE = re.compile(r"\b(?:top|first|bottom|worst|best)\s*(\d{1,3})\b", re.I)
PRONOUN_SINGULAR = re.compile(r"\b(it|this one|that one|this transformer|that transformer|this feeder|that feeder|this asset|that asset|the first one|the worst one|the top one)\b", re.I)
PRONOUN_PLURAL = re.compile(r"\b(them|those|these|their|the same ones?|the ones above)\b", re.I)


@dataclass
class Intent:
    name: str
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    focus_assumed: str | None = None  # asset id substituted for a pronoun
    refine: dict[str, Any] | None = None  # for refine_last


def asset_ids(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(1).upper() for m in ASSET_RE.finditer(text)))


_IDX_CACHE: dict[int, Any] = {}


def zone_of(text: str, orgs: list[dict[str, Any]] | None = None) -> str | None:
    """The org unit the user named: by name ("Pune Zone", "in Baramati", "Rastapeth Urban Circle"), by ordinal ("Zone 1", "Region 1",
    "Circle 3" = Nth unit of the level by unit_id) or unit id. With `orgs` (unit dicts) the mention is resolved against the live
    hierarchy; an unresolvable mention is passed on as typed so the tool can answer "not found" honestly."""
    if orgs:
        from app.modules.assets.orgref import OrgIndex

        key = hash(tuple((u["unit_id"], u["name"], u["level"]) for u in orgs))
        idx = _IDX_CACHE.get(key)
        if idx is None:
            _IDX_CACHE.clear()
            idx = _IDX_CACHE[key] = OrgIndex(orgs)
        found, problems = idx.find_in_text(text)
        if found:
            return idx.ref_for_filter(found[0].unit)
        if problems:
            return " ".join(w.capitalize() for w in problems[0].query.split())
        return None
    m = ZONE_RE.search(text)
    return (m.group(1).capitalize() + " " + _NUMW.get(m.group(2).lower(), m.group(2))) if m else None


def route(message: str, state: dict[str, Any] | None, orgs: list[dict[str, Any]] | None = None) -> Intent:  # noqa: C901 — one flat, ordered rule list is the clearest form
    state = state or {}
    text = " ".join((message or "").split())
    from app.modules.ai.nlq.typos import fix  # misspelt vocabulary words ("Wich feders are overloded") are corrected before routing

    text = fix(text, protect={w for o in (orgs or []) for w in re.findall(r"[a-z]+", str(o.get("name", "")).lower())})[0]
    low = text.lower()
    last = state.get("last") or {}
    ids = asset_ids(text)
    zone = zone_of(text, orgs)

    if not low:
        return Intent("clarify", reason="empty")

    # ---- 1. help / greeting
    if re.match(r"^(hi|hello|hey|good (morning|afternoon|evening)|help|what can you do|who are you|what do you do)\b", low):
        return Intent("help")

    # ---- 2. requests to ACT (approve / execute / operate) — the Copilot never does these
    if (re.search(r"\b(approve|reject|accept|confirm|execute|implement|apply|run)\b.*\b(proposals?|recommendations?|plans?|switching|actions?|restorations?|it all|everything|all of them|all)\b.*\b(proposals?|recommendations?|plans?|switching|actions?|now|all)\b|"
                  r"\b(approve|reject|accept|execute|implement)\b.*\b(proposals?|recommendations?|restorations?)\b", low)
            or re.search(r"\b(open|close|trip|operate|isolate|energi[sz]e|de-?energi[sz]e)\b\s+(the\s+)?(breaker|switch|isolator|feeder|tie|cb-|sw-|iso-)", low)
            or re.search(r"\bapr-[a-z0-9]+\b", low) or re.search(r"\bswitch(?:ing)? (?:off|on)\b", low)):
        return Intent("refuse_action", reason="operational action requested")

    # ---- 2b. an explicit calendar date: the data tools only know today / yesterday / last 24 h / N days. Never answer a dated question with "today".
    if _explicit_date(low):
        return Intent("unsupported_period", reason="explicit calendar date")

    # ---- 3. refinement of the previous answer (follow-up)
    fu = _followup(low, text, state, ids, zone)
    if fu is not None:
        return fu

    # ---- 4. reports (before the executive-summary rule: "generate a report for all critical grid events" is a report request)
    if (re.search(r"\b(generate|create|prepare|produce|make|build|export|give me|download)\b.*\breport\b", low) or re.search(r"\breport (?:for|on|of|about)\b", low)) \
            and not re.search(r"\b(investigate|executive summary|exec summary)\b", low):
        if re.search(r"\bcritical\b", low) and re.search(r"\b(events?|incidents?|issues?|alarms?|faults?)\b", low) or re.search(r"\ball critical\b", low):
            return Intent("report_critical_events", "report.critical_events", {"days": _days(low, 7)}, "critical grid events report")
        rid = match_report(low)
        if rid:
            return Intent("report_generate", "report.generate", {"report_id": rid, "range": _range(low), "format": _fmt(low)}, f"report {rid}")
        return Intent("report_generate", "report.generate", {}, "which report?")

    # ---- 5. investigate every critical issue / executive summary (D6)
    if re.search(r"\b(executive summary|exec summary|all critical|critical grid issues|critical issues|all grid issues|top issues|key issues)\b", low) or \
            (re.search(r"\b(investigate|analy[sz]e|review|assess)\b", low) and re.search(r"\b(all|every)\b.*\b(issues?|problems?|alarms?|events?)\b", low)):
        return Intent("investigate_critical", "ops.investigate", {"objective": text}, "executive summary / all critical issues")

    # ---- 6. investigations of a specific asset / problem (agents)
    pron_focus = None
    if not ids and PRONOUN_SINGULAR.search(low) and state.get("focus_asset"):
        pron_focus = state["focus_asset"]
    if re.search(r"\b(investigate|diagnose|root cause|look into|why is|why are|why did|what is wrong|what's wrong|troubleshoot|analy[sz]e the)\b", low) and \
            (ids or pron_focus or re.search(r"\b(overload|outage|voltage|loss|trip|fault)\w*", low)):
        aid = ids[0] if ids else pron_focus
        obj = text if ids or not aid else f"{text} ({aid})"
        args: dict[str, Any] = {"objective": obj}
        if aid:
            args["asset_id"] = aid
        return Intent("investigate", "ops.investigate", args, "asset investigation", focus_assumed=pron_focus if not ids else None)

    # ---- 7. load flow
    if re.search(r"\b(load ?flow|power ?flow)\b", low):
        scope_id = ids[0] if ids else pron_focus
        scope = "feeder" if scope_id and scope_id.startswith("FDR") else "substation" if scope_id and scope_id.startswith("SS") else "network"
        return Intent("loadflow", "ops.loadflow", {"scope": scope, **({"scope_id": scope_id} if scope in ("feeder", "substation") else {})}, "load flow")

    # ---- 8. approvals queue (read-only)
    if re.search(r"\b(pending|waiting|outstanding|open)\b.*\b(approvals?|proposals?|recommendations?)\b", low) or re.search(r"\bwhat (needs|requires) (my )?(approval|decision)\b", low) or \
            re.search(r"\b(show|list)\b.*\b(proposals?|approvals?)\b", low):
        return Intent("pending_proposals", "ops.pending_proposals", {}, "approvals queue")

    # ---- 9. knowledge / procedures / definitions
    if _is_knowledge(low):
        return Intent("knowledge", "kb.search", {"query": text}, "procedure / definition question")

    # ---- 10. outages & alerts
    if re.search(r"\b(active|current|ongoing|present)\b.*\boutages?\b", low) or re.search(r"\bwhich feeders? (are|is) (down|out|tripped|interrupted)\b", low):
        return Intent("outages_active", "outages.active", {}, "active outages")
    if re.search(r"\b(most|maximum|max|highest|top|worst|frequent|repeat)\b.*\b(outages?|interruptions?|faults?|trips?)\b", low) or re.search(r"\boutages?\b.*\b(by|per) feeder\b", low) or \
            re.search(r"\b(experienced|had|have)\b.*\b(outages?|interruptions?|faults?)\b", low):
        return Intent("outage_ranking", "outages.ranking", {"days": _days(low, 30)}, "outage ranking")
    if re.search(r"\b(alerts?|alarms?)\b", low) and re.search(r"\b(active|critical|open|recent|show|list|current|high|latest|any)\b", low):
        sev = "critical" if "critical" in low else None
        return Intent("alerts", "alerts.list", ({"severity": sev} if sev else {}), "alerts")

    # ---- 11. grid status
    if re.search(r"\b(status|state|health|overview|picture|situation)\b.*\b(of )?(the )?(grid|network|system|discom)\b", low) or re.search(r"\bhow (is|are) (the )?(grid|network|system)\b", low) or \
            re.search(r"\b(grid|network|system) (status|overview|health|summary)\b", low) or re.search(r"^(current )?status\b", low):
        return Intent("grid_status", "grid.status", {}, "grid status")

    # ---- 11b. a specific named asset ("loading of DT-0042", "voltage at FDR-SS01-02")
    if ids and re.search(r"\b(status|loading|loaded|voltage|load|how is|how's|what is|what's|show|current|health|temperature|temp|values|readings?|telemetry|power|state|doing)\b", low) \
            and not re.search(r"\b(top|bottom|worst|all|profile|hourly|daily|trend|history|historical|chart|graph|plot|compare|comparison|between|yesterday|last \d+|average|total|energy)\b", low):
        return Intent("asset_status", "asset.status", {"asset_id": ids[0]}, "named asset status")

    # ---- 12. transformers
    if re.search(r"\btransformers?\b|\bdts?\b|\bptrs?\b", low) and not re.search(r"\bsubstations?\b", low) and re.search(r"\b(overload\w*|above|over|exceed\w*|loading|loaded|capacity|operating|running hot)\b", low) and not re.search(r"\b(top|bottom|worst) \d+", low):
        m = PCT_RE.search(low)
        args = {}
        if m:
            args["threshold"] = float(m.group(1))
        if zone:
            args["zone"] = zone
        kind = "distribution" if re.search(r"\b(distribution|dts?)\b", low) else "power" if re.search(r"\b(power transformers?|ptrs?)\b", low) else None
        if kind:
            args["kind"] = kind
        return Intent("transformer_loading", "grid.transformer_loading", args, "transformer loading")

    # ---- 13. voltage
    if (re.search(r"\bvoltage\b", low) and re.search(r"\b(violations?|problems?|issues?|deviation|excursions?|out of (range|limits?|band)|abnormal)\b", low)) or \
            re.search(r"\b(under ?voltage|over ?voltage|low voltage|high voltage)\b", low) or re.search(r"\bfeeders?\b.*\bvoltage violations?\b", low):
        if not re.search(r"\b(average|avg|mean)\b", low):
            d = "low" if re.search(r"\b(low|under)\b", low) else "high" if re.search(r"\b(high|over ?voltage)\b", low) else "any"
            return Intent("voltage_violations", "grid.voltage_violations", {"direction": d, **({"zone": zone} if zone else {})}, "voltage violations")

    # ---- 14. losses
    if re.search(r"\bloss(es)?\b", low) and re.search(r"\b(abnormal|high|excess\w*|technical|commercial|substations?|power|energy|at&c|aggregate)\b", low) and not re.search(r"\bhourly|profile\b", low):
        level = "feeder" if re.search(r"\bfeeders?\b", low) and not re.search(r"\bsubstations?\b", low) else "substation"
        return Intent("losses", "grid.losses", {"level": level}, "loss ranking")

    # ---- 15. communication (assets silent); meters/time-windowed questions go to NLQ below
    if re.search(r"\b(communication|communicating|offline|silent|stale|comm(s)? (fail|loss|issue)|not reporting|lost contact|rtu)\b", low) and not re.search(r"\bmeters?\b", low) and not re.search(r"\blast \d+", low):
        return Intent("communication", "grid.communication", ({"zone": zone} if zone else {}), "communication failures")

    # ---- 16. solar
    if re.search(r"\b(solar|pv|photovoltaic|renewable|der) (generation|output|power)\b", low) or re.search(r"\b(solar|renewable)\b.*\b(generation|generating|output|producing|power|now|current)\b", low) or \
            re.search(r"\bhow much (solar|renewable)\b", low):
        return Intent("solar", "grid.solar", {}, "solar generation")

    # ---- 17. peak demand / comparison
    cmp = re.search(r"\b(compare|comparison|versus|vs\.?|against|difference)\b", low)
    if cmp and re.search(r"\b(consumption|energy|demand|power|load)\b", low) and re.search(r"\b(yesterday|today)\b", low) and not re.search(r"\b(feeders?|transformers?|substations?)\b", low):
        return Intent("compare_energy", "grid.compare_energy", {}, "today vs yesterday")
    if (re.search(r"\b(peak|maximum|max)\b.*\b(demand|load)\b", low) or re.search(r"\b(demand|load) peak\b", low)) and not _other_period(low):
        day = "yesterday" if "yesterday" in low else "last_24h" if re.search(r"\b(24 ?h(ours?)?|last day|past day)\b", low) else "today"
        return Intent("peak_demand", "grid.peak_demand", {"day": day}, "peak demand")

    # ---- 18. feeder loading (11 kV feeders) — ranked/top-N/threshold questions go to NLQ
    if re.search(r"\bfeeders?\b", low) and re.search(r"\b(loading|loaded|load|utili[sz]ation)\b", low) and not re.search(r"\b(top|bottom|worst|highest|lowest|rank\w*|compare|yesterday|last month|history|trend|hourly)\b", low) and not PCT_RE.search(low):
        return Intent("feeder_loading", "grid.feeder_loading", ({"zone": zone} if zone else {}), "feeder loading")

    # ---- 19. explain the previous result
    if re.search(r"\b(explain|how did you (get|calculate|compute|work)|how is that (calculated|computed)|what does (this|that) mean|show (me )?(the )?(method|sql|query|calculation|source)|where (does|did) (this|that) (data|number|come))\b", low) and last:
        return Intent("explain_last", reason="explain previous answer")

    # ---- 20. data questions → NLQ (Text-to-SQL); follow-ups of an NLQ answer stay in NLQ
    nlq_cue = re.search(r"\b(show|list|display|give|find|identify|which|what|how many|how much|count|top|bottom|compare|average|total|sum|rank|plot|chart|graph|trend|profile|hourly|daily|monthly|exceed\w*|below|above|more than|less than)\b", low)
    if nlq_cue or last.get("source") == "nlq":
        return Intent("nlq", "nlq.query", {"question": text}, "data question")

    # ---- 21. anything else: try the knowledge base, else say what I can do
    if re.search(r"\?$", text) or len(low.split()) >= 4:
        return Intent("knowledge", "kb.search", {"query": text}, "fallback to knowledge base")
    return Intent("clarify", reason="not understood")


def _explicit_date(low: str) -> bool:
    """A specific year / day-month ('3 March', 'march 3', '2026-11-05', '5/11/2026') — not a relative window."""
    return bool(re.search(r"\b(19|20)\d{2}\b(?!\s*(?:kva|kw|mw|mva|kv|v|a|hz|%|units|meters|consumers|feeders|transformers))|"
                          r"\b\d{1,2}(st|nd|rd|th)?\s+(of\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}(st|nd|rd|th)?\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b", low))


def _other_period(low: str) -> bool:
    """A specific date / week / month / N-day window — not something the 'today / yesterday / last 24 h' tools can answer (goes to the data-question engine)."""
    return bool(re.search(r"\b(19|20)\d{2}\b|\b\d{1,2}(st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\b|"
                          r"\b(last|this|previous|past) (week|month|year|\d+ (days|weeks|months)|(?!24 )\d+ hours)\b|\bon (monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", low))


def _is_knowledge(low: str) -> bool:
    if re.search(r"\b(uploaded|attached|the document|this document|the file|this file|the pdf|my document)\b", low):
        return True
    return bool(re.search(
        r"^(how (do|to|should|can|would) (i|we|you|an operator)|what (is|are) the (procedure|process|sop|steps|policy|rules?|guidelines?|protocol)|what should (i|we|the operator)|what to do|steps (to|for)|procedure (for|to)|"
        r"is it (safe|allowed|permitted)|can (i|we) (switch|open|close)|safe(ty)? (rules?|switching|procedure)|define\b|definition of|what does \w+ stand for|what does .{1,40} mean|"
        r"what (is|are|does) (a |an |the )?(saidi|saifi|caidi|at&c|aggregate technical|oltc|on-load tap|nop|normally open|tie switch|power factor|load factor|loss load factor|thd|ct ratio|dt|ptr|scada|ami|mdms|oms)\b|"
        r"explain (saidi|saifi|caidi|at&c|oltc|the procedure|the sop)|(recommended|standard|typical) (action|response|practice|procedure))", low))


def _days(low: str, default: int) -> int:
    m = re.search(r"(?:last|past|previous)\s+(\d{1,3})\s*(day|week|month)s?", low)
    if m:
        n = int(m.group(1))
        return n * {"day": 1, "week": 7, "month": 30}[m.group(2)]
    if re.search(r"\blast week\b|\bthis week\b", low):
        return 7
    if re.search(r"\b(last|this) month\b", low):
        return 30
    if re.search(r"\b(today|24 ?h|last day)\b", low):
        return 1
    return default


def _range(low: str) -> str:
    return "7d" if re.search(r"\b(week|7 ?d)\b", low) else "30d" if re.search(r"\b(month|30 ?d)\b", low) else "24h" if re.search(r"\b(today|24 ?h|day|daily)\b", low) else "7d"


def _fmt(low: str) -> str:
    return "xlsx" if re.search(r"\b(excel|xlsx)\b", low) else "csv" if re.search(r"\bcsv\b", low) else "pdf"


def _followup(low: str, text: str, state: dict[str, Any], ids: list[str], zone: str | None) -> Intent | None:
    """Short refinements of the previous answer: 'only those in Zone 2', 'top 5', 'as a pie chart', 'and yesterday?'."""
    last = state.get("last") or {}
    if not last:
        return None
    short = len(low.split()) <= 9
    # NLQ answers refine inside the NLQ session (it keeps its own query state)
    if last.get("source") == "nlq":
        if re.match(r"^\s*(and |also |now |then |ok |okay |please )*(filter|only|just|restrict|limit|narrow|exclude|except|what about|how about|instead|same|make it|change|switch|sort|order|rank|compare|break|group|split|show them|show it|for |in |within |at |top |bottom |with |remove|clear|reset|drill)\b", low) \
                or (PRONOUN_PLURAL.search(low) and not ids and short) or re.match(r"^(and|also)\b", low):
            return Intent("nlq", "nlq.query", {"question": text}, "follow-up of a data answer")
        return None
    # native lists: refine rows in place (zone / top-N / chart)
    if not last.get("rows"):
        return None
    refine: dict[str, Any] = {}
    if zone and re.search(r"\b(only|just|filter|restrict|limit|in|within|for)\b", low):
        refine["zone"] = zone
    m = TOPN_RE.search(low)
    if m and re.search(r"\b(top|first|show|only|limit)\b", low):
        refine["top_n"] = int(m.group(1))
    mc = re.search(r"\b(bar|line|pie)\s*(chart|graph)?\b|\bas a (table)\b", low)
    if mc and short:
        refine["chart"] = (mc.group(1) or mc.group(3) or "table").lower()
    if refine and short and not ids:
        return Intent("refine_last", refine=refine, reason="refine previous list")
    return None
