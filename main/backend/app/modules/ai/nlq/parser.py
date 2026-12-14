"""Deterministic natural-language -> QueryState planner (no LLM needed).

Pipeline:  text --extract slots--> Slots --(new query | follow-up merge)--> QueryState
A follow-up ("Filter only Zone 1", "Compare their loading with yesterday", "make it a line chart") refines the PREVIOUS state
stored in the chat session instead of starting a new query.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from .semantic import ENTITIES, ENTITY_PHRASES, METRIC_PHRASES, METRICS, default_metric, find_top_n, voltage_metric_for
from .state import QueryState
from .timeparse import NUM_WORDS, parse_time, to_number


class Resolver(Protocol):
    def org_unit(self, level: str, token: str) -> dict[str, Any] | None: ...
    def org_by_name(self, text: str) -> list[dict[str, Any]]: ...
    def substations(self) -> list[tuple[str, str]]: ...


@dataclass
class ParseResult:
    state: QueryState | None
    understood: bool = True
    is_followup: bool = False
    refined_from: str | None = None
    changes: list[str] = field(default_factory=list)
    clarification: dict[str, Any] | None = None


_NUMW = "|".join(NUM_WORDS)
_ID_RE = re.compile(r"\b(ss\d+|fdr-[a-z0-9-]+|dt-\d+|mtr-\d+|ptr-[a-z0-9-]+|sol-\d+|bess-\d+)\b", re.I)
_ORG_RE = re.compile(rf"\b(region|zone|circle|division|subdivision|sub-division)s?\s*[-:#]?\s*(\d+|{_NUMW})\b", re.I)
_ZCODE_RE = re.compile(r"\b(z\d+(?:-c\d+(?:-d\d+(?:-s\d+)?)?)?)\b", re.I)
_SUBST_NUM_RE = re.compile(rf"\b(?:substation|sub-station|sub station|ss)s?\s*(?:no\.?|number|#)?\s*(\d+|{_NUMW})\b", re.I)
_CHART_RE = re.compile(r"\b(bar|line|pie|donut|doughnut|area|column)\s*(?:chart|graph|plot)?\b|\b(chart|graph|plot|visuali[sz]e|visuali[sz]ation)\b|\b(as a table|in a table|table)\b", re.I)
_GROUP_RE = re.compile(r"\b(?:by|per|each|wise|group(?:ed)? by|broken down by|split by)\s+(?:the\s+)?(substation|region|zone|feeder|hour|day|category|severity|state|status|type|tariff)s?\b|\b(substation|region|zone|feeder|category|severity)[- ]wise\b", re.I)
_CMP_RE = re.compile(r"\b(compare|comparison|versus|vs\.?|against|relative to|difference|change)\b", re.I)
_BASE_RE = re.compile(r"\b(?:with|to|against|vs\.?|versus|and|than)\s+(?:the\s+)?(yesterday|last week|last month|previous month|previous period|previous day|same time yesterday|the day before)\b", re.I)
_FOLLOW_CUE = re.compile(
    r"^\s*(?:and |also |now |then |ok |okay |please )*(filter|only|just|restrict|limit|narrow|exclude|except|what about|how about|instead|same|make it|"
    r"change|switch|sort|order|rank|compare|break|group|split|show them|show it|for |in |within |at |top |bottom |with |remove|clear|reset|drill)\b", re.I)
_PRONOUN = re.compile(r"\b(them|those|these|their|they|it|its|same)\b", re.I)
_STALE_RE = re.compile(r"(not|no|never|hasn'?t|haven'?t|without|stopped)\s+(?:been\s+)?(?:communicat|report|respon|send|sent|seen|updat)|communication\s+(?:failure|loss|fail|issue)|\boffline\b|\bsilent\b|\bstale\b|not reachable|lost communication|no data", re.I)
_EVENT_WORDS = r"(?:outages?|interruptions?|failures?|trips?|faults?|power cuts?)"
_AVG_RE = re.compile(r"\b(average|avg|mean)\b", re.I)
_MAX_RE = re.compile(r"\b(peak|maximum|max)\b", re.I)
_MIN_RE = re.compile(r"\b(minimum|min)\b", re.I)
_SUM_RE = re.compile(r"\b(total|sum|combined)\b", re.I)
_LIST_RE = re.compile(r"\b(list|show|display|give|find|identify|which|what)\b", re.I)
_COUNT_RE = re.compile(r"\b(how many|number of|count(?: of)?|total number)\b", re.I)
# "How many consumers lost supply?" / "customers without power" / "affected consumers": consumers behind de-energised transformers (outage records)
_LOST_RE = re.compile(r"\b(?:lost|lose|losing|without|no|out of|cut off from|deprived of)\s+(?:the\s+|their\s+)?(?:power|supply|electricity)\b|\b(?:affected|interrupted|de-?energi[sz]ed)\b|\bin the dark\b|\bpower cuts?\b", re.I)
# singular superlative ("the transformer with the lowest voltage", "which feeder has the highest loading") asks for ONE asset
_SINGULAR_RE = re.compile(r"\b(?:the|which|what(?:'s| is)(?: the)?)\s+(?:\w+\s+)?(?:feeder|transformer|dt|substation|meter|asset|bus)\s+(?:with|having|that has|has|is)\s+(?:the\s+)?(?:highest|lowest|maximum|minimum|most|least|worst|best|greatest|smallest|largest|biggest)\b", re.I)
_CONSUMER_WORD_RE = re.compile(r"\b(consumers?|customers?|households?|homes?|connections?)\b", re.I)


def _norm(t: str) -> str:
    t = t.strip().replace("’", "'")
    return re.sub(r"\s+", " ", t)


def _num(tok: str) -> float | None:
    return to_number(tok)


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for a, b in spans:
        for i in range(a, b):
            chars[i] = " "
    return "".join(chars)


@dataclass
class Slots:
    entity: str | None = None
    entities: list[str] = field(default_factory=list)
    metric: str | None = None
    metric_word: str | None = None
    threshold: dict[str, Any] | None = None
    limit: int | None = None
    order: str | None = None
    agg: str | None = None
    time: dict[str, Any] | None = None
    org: list[dict[str, Any]] = field(default_factory=list)
    substations: list[str] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)
    chart: str | None = None
    group_by: str | None = None
    compare_kind: str | None = None
    min_count: int | None = None
    overload_word: bool = False
    violation: bool = False
    pronoun: bool = False
    event_word: bool = False
    clear_filters: bool = False
    unresolved: list[str] = field(default_factory=list)  # things the user named that do not exist
    unresolved_msgs: list[str] = field(default_factory=list)  # human explanation of what exists instead
    ambiguous: list[dict[str, Any]] = field(default_factory=list)  # [{message, options}] org names matching several units


def extract_slots(text: str, resolver: Resolver | None) -> Slots:
    s = Slots()
    t = _norm(text).lower()
    spans: list[tuple[int, int]] = []

    # explicit ids
    for m in _ID_RE.finditer(t):
        i = m.group(1).upper()
        (s.substations if i.startswith("SS") else s.ids).append(i)  # substation ids are filters, not pinned rows
        spans.append(m.span())
    # org units
    for m in _ORG_RE.finditer(t):
        level = m.group(1).lower().replace("sub-division", "subdivision")
        n = _num(m.group(2))
        spans.append(m.span())
        if n is None:
            continue
        found = resolver.org_unit(level, str(int(n))) if resolver else None
        if found:
            s.org.append({**found, "level": found.get("level") or level})
        else:
            s.unresolved.append(f"{level} {int(n)}")
            msg = getattr(resolver, "org_message", None)
            if callable(msg):
                s.unresolved_msgs.append(msg(level, str(int(n))))
    for m in _ZCODE_RE.finditer(t):
        code = m.group(1).upper()
        found = resolver.org_unit("code", code) if resolver else None
        if found and all(o["unit_id"] != found["unit_id"] for o in s.org):
            s.org.append({**found, "level": found.get("level")})
            spans.append(m.span())
    if resolver:  # names ("Pune Zone", "in Baramati", "Rastapeth Urban Circle") — merged with ordinals/codes found above
        for o in resolver.org_by_name(t):
            if all(x["unit_id"] != o["unit_id"] for x in s.org):
                s.org.append(o)
        probs = getattr(resolver, "org_problems", None)
        for p in (probs() if callable(probs) else []):
            if p.get("status") == "ambiguous":
                s.ambiguous.append({"message": p["message"], "options": p.get("options") or []})
            else:
                s.unresolved.append(p["query"])
                s.unresolved_msgs.append(p["message"])
    # substation numbers ("substation 3")
    for m in _SUBST_NUM_RE.finditer(t):
        spans.append(m.span())
        n = _num(m.group(1))
        if n is None or not resolver:
            continue
        cands = [a for a, nm in resolver.substations() if int(re.sub(r"\D", "", a) or -1) == int(n) or re.search(rf"\b0*{int(n)}\b", nm)]
        if cands:
            s.substations.extend(c for c in cands[:1] if c not in s.substations)
        else:
            s.unresolved.append(f"substation {int(n)}")
    masked = _mask(t, spans)

    # entities (first mention is the subject)
    pos: list[tuple[int, str]] = []
    work = masked
    for phrase, key in ENTITY_PHRASES:
        for m in re.finditer(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", work):
            pos.append((m.start(), key))
            work = _mask(work, [m.span()])
    pos.sort()
    s.entities = [k for _, k in pos]
    s.entity = s.entities[0] if s.entities else None
    if re.search(r"\b(grid|network|system|whole|entire)\b", masked) and not s.entity:
        s.entity = "network"
    ent_masked = work  # entity phrases blanked out

    # chart
    cm = _CHART_RE.search(t)
    if cm:
        word = (cm.group(1) or "").lower()
        if cm.group(3):
            s.chart = "table"
        elif word in ("bar", "column"):
            s.chart = "bar"
        elif word in ("line", "area"):
            s.chart = "line"
        elif word in ("pie", "donut", "doughnut"):
            s.chart = "pie"
        else:
            s.chart = "auto"

    # group by
    gm = _GROUP_RE.search(t)
    if gm:
        s.group_by = (gm.group(1) or gm.group(2) or gm.group(3) or "").lower() or None
    if re.search(r"\bhourly|per hour|hour[- ]wise|each hour\b", t):
        s.group_by = "hour"
    elif re.search(r"\bdaily|per day|day[- ]wise|each day\b", t):
        s.group_by = "day"
    if re.search(r"\bhour of (the )?day|typical day|average day\b", t):
        s.group_by = "hour_of_day"

    # compare baseline
    bm = _BASE_RE.search(t)
    t_for_time = t
    if _CMP_RE.search(t) or bm:
        if bm:
            b = bm.group(1).lower()
            s.compare_kind = {"yesterday": "yesterday", "same time yesterday": "yesterday", "previous day": "yesterday", "the day before": "yesterday",
                              "last week": "last_week", "last month": "last_month", "previous month": "last_month", "previous period": "previous_period"}[b]
            t_for_time = t[:bm.start()] + " " + t[bm.end():]
        elif _CMP_RE.search(t) and re.search(r"\bvs\.?|versus|compare|comparison\b", t):
            s.compare_kind = "yesterday" if re.search(r"\btoday|now|current\b", t) else None
    s.time = parse_time(t_for_time)
    if s.compare_kind is None and re.search(r"\b(compare|comparison)\b", t) and not s.time:
        s.compare_kind = "yesterday"

    # top-N / order
    s.limit, s.order = find_top_n(t)

    # threshold (metric) or min_count (events)
    thr_re = re.compile(rf"\b(?:(exceed(?:s|ing)?|above|over|greater than|more than|higher than|beyond|at least|>=?)|(below|under|less than|lower than|fewer than|at most|<=?))\s*(\d+(?:\.\d+)?|{_NUMW})\s*(%|percent|kv|kw|mw|kva|mva|pu|volts?|v|hz|a|amps?)?(?=[\s\.,;)]|$)\s*(outages?|interruptions?|times|events?|alerts?|alarms?|faults?|failures?|trips?)?", re.I)
    for m in thr_re.finditer(t):
        val = _num(m.group(3))
        if val is None:
            continue
        op = ">" if m.group(1) else "<"
        if m.group(1) and m.group(1).lower() in ("at least", ">="):
            op = ">="
        if m.group(2) and m.group(2).lower() in ("at most", "<="):
            op = "<="
        count_word = m.group(5)
        if count_word or (re.search(rf"{_EVENT_WORDS}", t) and not m.group(4)):
            s.min_count = int(val) if op in (">",) else int(val) - 1 if op == ">=" else None
            if op == "<":
                s.min_count = None
            continue
        unit = (m.group(4) or "").lower() or None
        if unit == "percent":
            unit = "%"
        if unit and unit.startswith("volt"):
            unit = "v"
        if unit in ("amp", "amps"):
            unit = "a"
        s.threshold = {"op": op, "value": val, "unit": unit}

    # aggregation
    if _AVG_RE.search(t):
        s.agg = "avg"
    elif _MAX_RE.search(t):
        s.agg = "max"
    elif _MIN_RE.search(t):
        s.agg = "min"
    elif _SUM_RE.search(t) and not re.search(r"\btotal number\b", t):
        s.agg = "sum"
    if re.search(r"\b(right now|currently|current|latest|now|at the moment)\b", t_for_time) and not s.time:
        s.time = {"kind": "latest"}
        s.agg = s.agg or "latest"

    # metric (search in text with entity phrases + ids + org masked)
    mt = ent_masked
    s.overload_word = bool(re.search(r"\boverload(?:ed|ing)?\b", t))
    for phrase, key in METRIC_PHRASES:
        m = re.search(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", mt)
        if m:
            s.metric, s.metric_word = key, phrase
            break
    if re.search(r"\b(technical loss(?:es)?|losses|loss)\b", t) and not re.search(r"\bload shedding\b", t):
        s.metric = "loss_pct"
        s.metric_word = "loss"
    if s.metric in ("v_ll_kv", "v_pu", "v_r"):
        unit = s.threshold.get("unit") if s.threshold else None
        s.metric = voltage_metric_for(s.entity or "feeder", unit)
    s.violation = bool(re.search(r"\b(voltage )?(violation|violations|violating|out of (?:limits|range|band))\b", t)) and (s.metric in ("v_ll_kv", "v_pu", "v_r") or "voltage" in t)
    if s.violation:
        s.metric = "v_pu"
    if re.search(r"\byesterday\b", t) and re.search(r"\btoday\b", t) and re.search(r"\b(compare|comparison|between|versus|vs\.?|difference)\b", t):
        s.compare_kind, s.time = "yesterday", None
    s.pronoun = bool(_PRONOUN.search(t))
    s.event_word = bool(re.search(_EVENT_WORDS, t))
    s.clear_filters = bool(re.search(r"\b(remove|clear|reset|drop)\b.{0,20}\bfilters?\b|\ball (?:zones|regions|circles|divisions)\b|\bwithout (?:the )?filter", t))
    return s


# ------------------------------------------------------------------------------------------------ planner
HELP_EXAMPLES = [
    "Show all substations where transformer loading exceeds 80%",
    "List feeders having average voltage below 11 kV",
    "Show the top 10 feeders by energy consumption",
    "Compare today's energy consumption with yesterday",
    "Show distribution transformers with more than three outages this month",
    "Find feeders with the highest technical losses",
    "Display hourly load profile for substation SS01",
    "Show all smart meters that have not communicated in the last 24 hours",
]


def _org_filter(o: dict[str, Any]) -> dict[str, Any]:
    f = {"field": "org", "op": "=", "value": o["unit_id"], "level": o.get("level"), "label": f"in {o.get('name') or o['unit_id']}"}
    if o.get("covers_scope"):
        f["covers_scope"] = True
    return f


def _org_note(o: dict[str, Any]) -> str | None:
    """"Zone 1 = Pune Zone": show which real unit an ordinal alias was taken for."""
    a = o.get("alias")
    return f"{a} = {o.get('name') or o['unit_id']}" if a and a.lower() != (o.get("name") or "").lower() else None


def _filters_from(s: Slots) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for o in s.org:
        out.append(_org_filter(o))
    if s.substations:
        out.append({"field": "substation", "op": "in", "value": s.substations, "label": "substation " + ", ".join(s.substations)})
    return out


def _intent(s: Slots, entity: str) -> str:
    if s.compare_kind:
        return "compare"
    if _STALE_RE.search(s.metric_word or "") or s._text_stale:  # type: ignore[attr-defined]
        return "stale"
    return "rank"


def plan(text: str, prev: QueryState | None, resolver: Resolver | None, prev_ids: list[str] | None = None) -> ParseResult:
    """Plan a question; a clearly misspelt vocabulary word ("feders", "overloded") is corrected first and the correction is shown in the notes."""
    from .typos import fix, note

    fixed, fixes = fix(_norm(text))
    pr = _plan(fixed if fixes else text, prev, resolver, prev_ids)
    if fixes and pr.state is not None:
        pr.state.notes.insert(0, note(fixes))
    return pr


def _plan(text: str, prev: QueryState | None, resolver: Resolver | None, prev_ids: list[str] | None = None) -> ParseResult:
    t = _norm(text)
    if not t:
        return ParseResult(None, False, clarification={"message": "Please type a question.", "options": HELP_EXAMPLES[:4]})
    s = extract_slots(t, resolver)
    if s.ambiguous:
        return ParseResult(None, False, clarification={"message": " ".join(a["message"] for a in s.ambiguous),
                                                       "options": [o for a in s.ambiguous for o in a["options"]][:6] or HELP_EXAMPLES[:4]})
    if s.unresolved and not (s.org or s.substations or s.ids):
        return ParseResult(None, False, clarification={"message": " ".join(dict.fromkeys(s.unresolved_msgs)) if s.unresolved_msgs else f"I could not find {', '.join(s.unresolved)} in the network.",
                                                       "options": HELP_EXAMPLES[:4]})
    low = t.lower()
    stale_q = bool(_STALE_RE.search(low))
    s._text_stale = stale_q  # type: ignore[attr-defined]

    # ---- is it a follow-up?
    followup = False
    if prev is not None:
        has_cue = bool(_FOLLOW_CUE.match(low)) or bool(s.pronoun and not s.entity)
        same_entity = s.entity is None or s.entity == prev.entity or (s.entity in ("transformer",) and prev.entity in ("distribution_transformer", "power_transformer"))
        fresh_markers = bool(_COUNT_RE.search(low)) or bool(re.search(r"\b(show|list|display|find|identify)\s+(me\s+)?(all|the)\s+\w+", low) and s.entity and s.entity != prev.entity)
        # a complete new request that names a DIFFERENT measurement ("Show energy consumption of Zone 1 for the last 7 days" after a loading
        # ranking) starts a fresh query instead of inheriting the previous limit / threshold / chart
        fresh_metric = bool(re.match(r"^(?:please\s+)?(?:show|list|display|give|find|what|which|how)\b", low)) and bool(s.metric) and s.metric != prev.metric \
            and not s.pronoun and not has_cue
        if s.entity is None and not fresh_metric and (has_cue or s.org or s.chart or s.limit or s.threshold or s.metric or s.compare_kind or s.time or s.group_by or s.substations):
            followup = True
        elif has_cue and same_entity and not fresh_markers:
            followup = True
    if followup and prev is not None:
        return _merge(prev, s, prev_ids or [], resolver)

    pr = _new_state(s, low, stale_q, resolver)
    if pr.state is not None:  # some builders return early: always say which unit an alias / bare name was taken for
        for o in s.org:
            for n in (_org_note(o), o.get("note")):
                if n and n not in pr.state.notes:
                    pr.state.notes.append(n)
    return pr


def _new_state(s: Slots, low: str, stale_q: bool, resolver: Resolver | None) -> ParseResult:
    st = QueryState()
    if _LOST_RE.search(low) and _CONSUMER_WORD_RE.search(low) and not s.ids:
        st.intent, st.entity = "affected_consumers", "consumer"
        st.filters = _filters_from(s)
        st.time = s.time or {"kind": "latest"}
        st.limit = s.limit
        st.chart = s.chart if s.chart not in (None, "auto") else None
        return ParseResult(st, True)
    entity = s.entity
    notes: list[str] = []
    # explicit ids imply the entity type when none was named
    if s.ids and not entity:
        pref = s.ids[0].split("-")[0].rstrip("0123456789")
        entity = {"SS": "substation", "FDR": "feeder", "DT": "distribution_transformer", "MTR": "smart_meter", "PTR": "power_transformer",
                  "SOL": "solar_pv", "BESS": "bess"}.get(pref, "feeder")
    event_intent = (s.min_count is not None) or (s.event_word and entity not in ("alert", "outage") and bool(re.search(r"\b(most|maximum|highest|more than|count|number|experienced|had|having|with)\b", low)))
    if entity == "outage" or (entity in (None, "network") and s.event_word):
        entity = "feeder" if entity != "distribution_transformer" else entity
        event_intent = True
    if entity is None and (s.compare_kind or s.metric == "energy_kwh") and not s.ids:
        entity = "network" if (s.compare_kind or s.agg == "sum" or re.search(r"\b(total|overall|whole|entire)\b", low)) else "feeder"
    if entity is None and s.substations and not s.org and not s.metric:
        entity = "substation"
    if entity is None and s.metric in ("p_kw", "energy_kwh") and not s.ids and not stale_q:
        entity = "network"
    if entity is None:
        if stale_q:
            entity = "smart_meter"
        elif s.metric in ("loss_pct",):
            entity = "feeder"
        elif s.org or s.substations:
            entity = "feeder"
        else:
            return ParseResult(None, False, clarification={"message": "I couldn't tell which kind of asset you mean (substations, feeders, transformers, meters …).", "options": HELP_EXAMPLES[:5]})
    st.entity = entity
    st.filters = _filters_from(s)
    if s.ids:
        if entity == "feeder" and any(i.startswith("FDR") for i in s.ids) and not _COUNT_RE.search(low):
            st.ids = s.ids
        elif entity == "substation" and any(i.startswith("SS") for i in s.ids):
            st.filters.append({"field": "substation", "op": "in", "value": s.ids, "label": "substation " + ", ".join(s.ids)})
        else:
            st.ids = s.ids
    st.chart = s.chart if s.chart not in (None, "auto") else None
    st.order = s.order or "desc"
    st.limit = s.limit
    st.time = s.time or {"kind": "latest"}
    st.group_by = s.group_by
    if s.threshold:
        st.threshold = {k: s.threshold[k] for k in ("op", "value", "unit")}
    st.min_count = s.min_count

    metric = s.metric
    if s.overload_word and not metric:
        metric = "loading_pct"
    if s.metric_word in ("capacity",) and not s.overload_word:
        metric = "loading_pct"
    st.metric = metric

    # ---- intent routing ---------------------------------------------------------------------------
    if stale_q and entity not in ("alert",):
        st.intent, st.entity = "stale", (entity if ENTITIES[entity].types else "smart_meter")
        if not s.time:
            st.time = {"kind": "latest"}
        return ParseResult(st, True)
    if entity == "alert":
        st.intent = "alerts"
        sev = re.findall(r"\b(critical|high|medium|low)\b", low)
        if sev:
            st.filters.append({"field": "severity", "op": "in", "value": sev, "label": f"severity {'/'.join(sev)}"})
        cat = re.search(r"\b(overvoltage|undervoltage|overload(?:ing)?|outage|communication|frequency|power factor|loss|health)\b", low)
        if cat:
            st.filters.append({"field": "category", "op": "like", "value": [cat.group(1).replace("overloading", "overload")], "label": f"category ~ {cat.group(1)}"})
        stt = re.findall(r"\b(open|acknowledged|assigned|resolved|closed)\b", low)
        if stt:
            st.filters.append({"field": "state", "op": "in", "value": stt, "label": f"state {'/'.join(stt)}"})
        if st.group_by not in ("category", "severity", "state"):
            st.group_by = st.group_by if st.group_by in ("category", "severity", "state") else (None if not re.search(r"\b(how many|count|number)\b", low) else "severity")
        return ParseResult(st, True)
    if event_intent and ENTITIES[entity].types:
        st.intent = "count_events"
        st.entity = entity if entity in ("distribution_transformer", "feeder", "power_transformer", "substation") else "distribution_transformer"
        if st.min_count is None and st.limit is None:
            st.limit = 10
        if not s.time:
            st.time = {"kind": "this_month"} if re.search(r"\bmonth\b", low) else {"kind": "this_month"}
            st.defaulted.append("time")
        return ParseResult(st, True)
    if metric == "loss_pct":
        st.intent = "losses"
        st.entity = "substation" if entity == "substation" else "feeder"
        st.metric = "loss_kwh" if re.search(r"\b(kwh|energy)\b", low) and re.search(r"\bhighest|most\b", low) and False else "loss_pct"
        st.limit = st.limit or 10
        if not s.time:
            st.time = {"kind": "last_n", "n": 24, "unit": "hours"}
            st.defaulted.append("time")
        return ParseResult(st, True)
    if _COUNT_RE.search(low) and not s.metric:
        st.intent = "inventory"
        return ParseResult(st, True)
    if s.compare_kind or (_CMP_RE.search(low) and s.compare_kind):
        st.intent = "compare"
        st.compare = {"kind": s.compare_kind or "yesterday"}
        st.metric = metric or default_metric(st.entity if st.entity != "network" else "feeder")
        _compare_defaults(st, s)
        return ParseResult(st, True)
    if re.search(r"\b(profile|trend|time series|timeline|over time|history of|curve)\b", low) or (s.group_by in ("hour", "day", "hour_of_day") and not re.search(r"\btop\b", low)):
        st.intent = "profile"
        st.metric = metric if metric in ("p_kw", "v_ll_kv", "v_pu", "loading_pct", "q_kvar", "pf", "temp_c", "i_avg_a", "energy_kwh") else "p_kw"
        if st.entity == "network":
            st.entity = "substation"
        return ParseResult(st, True)
    if s.agg == "max" and st.metric == "p_kw" and re.search(r"\bpeak\b", low) and st.entity in ("network", "substation") and not s.limit:
        st.intent, st.agg = "peak", "max"
        st.time = s.time or {"kind": "today"}
        return ParseResult(st, True)
    if entity in ("solar_pv", "bess") and (metric in (None, "p_kw")) and not s.limit and not s.threshold and not s.org:
        st.intent, st.metric = "total", "p_kw"
        return ParseResult(st, True)
    if entity == "network" and metric == "energy_kwh":
        st.intent, st.metric, st.agg = "energy_total", "energy_kwh", "delta"
        if not s.time or s.time.get("kind") == "latest":
            st.time = {"kind": "today"}
        return ParseResult(st, True)
    if entity in ("network",) or (s.agg == "sum" and metric == "p_kw" and not s.limit):
        st.intent = "total"
        st.metric = metric or "p_kw"
        st.entity = "substation" if entity == "network" else entity
        return ParseResult(st, True)

    # ---- ranking / listing ------------------------------------------------------------------------
    st.intent = "rank"
    if s.violation:
        st.metric, st.agg = "v_pu", "latest"
        st.threshold = {"op": "outside", "lo": 0.95, "hi": 1.05, "unit": "pu"}  # defaults; overwritten from settings in the builder
        st.notes = ["Voltage violation = outside the configured normal band (default 0.95–1.05 pu)."]
        if not st.limit:
            st.intent = "list"
        return ParseResult(st, True)
    if entity == "consumer":
        st.intent = "inventory"
        return ParseResult(st, True)
    if entity == "substation" and ("transformer" in s.entities[1:] or (s.entities[:1] == ["substation"] and "transformer" in s.entities)) and (metric in (None, "loading_pct") or s.overload_word):
        st.metric, st.agg = "transformer_loading", "latest"
        if not st.threshold:
            st.threshold = {"op": ">", "value": 80.0, "unit": "%"}
        return ParseResult(st, True)
    if st.metric is None:
        if s.threshold and s.threshold.get("unit") in ("%",):
            st.metric = "loading_pct"
        elif s.threshold and s.threshold.get("unit") in ("kv", "pu", "v"):
            st.metric = voltage_metric_for(st.entity, s.threshold.get("unit"))
        else:
            st.metric = default_metric(st.entity)
            st.defaulted.append("metric")
    m = METRICS.get(st.metric)
    if m is None:
        return ParseResult(None, False, clarification={"message": f"I don't know the measurement '{st.metric}'.", "options": HELP_EXAMPLES[:4]})
    if st.threshold and st.threshold.get("unit") == "kv" and st.metric != "v_ll_kv":
        st.metric = "v_ll_kv"
    # aggregation + window
    agg = s.agg
    if m.cumulative:
        agg = "delta"
        if not s.time or s.time.get("kind") == "latest":
            st.time = {"kind": "last_n", "n": 24, "unit": "hours"}
            st.defaulted.append("time")
            notes.append("No period given — used the last 24 hours.")
    elif st.metric in ("v_ll_kv", "v_pu") and not agg and (not s.time or s.time.get("kind") == "latest") and s.metric_word and re.search(r"\baverage|avg|mean\b", low):
        agg = "avg"
    if agg is None:
        agg = "latest" if (not s.time or s.time.get("kind") == "latest") else ("max" if re.search(r"\b(peak|highest)\b", low) else "avg")
    if agg in ("avg", "max", "min", "sum") and (not s.time or s.time.get("kind") == "latest"):
        st.time = {"kind": "last_n", "n": 24, "unit": "hours"}
        st.defaulted.append("time")
        notes.append("No period given — used the last 24 hours.")
    st.agg = agg
    # an explicit ordering word that means "lowest"
    if s.order == "asc":
        st.order = "asc"
    # "overloaded" semantics
    if s.overload_word and not s.threshold:
        if s.limit:
            notes.append("'Overloaded' is read as 'highest loading' (ranked by loading %); rows above 100 % are genuinely overloaded.")
        else:
            st.threshold = {"op": ">", "value": 100.0, "unit": "%"}
            notes.append("'Overloaded' means loading above 100 % of rating.")
    if st.intent == "rank" and not st.limit and s.order is not None and _SINGULAR_RE.search(low):
        st.limit = 1
    if st.intent == "rank" and not st.limit:
        if st.threshold or s.org or s.substations:
            st.intent = "list"
        elif s.order is not None:  # "highest/worst/lowest …" without a number -> short leaderboard
            st.limit = 10
        else:  # "what is the loading of the feeders" -> the whole list (capped)
            st.intent, st.limit = "list", 50
    for o in s.org:
        for n in (_org_note(o), o.get("note")):
            if n and n not in notes:
                notes.append(n)
    st.notes = notes
    return ParseResult(st, True)


def _compare_defaults(st: QueryState, s: Slots) -> None:
    m = METRICS.get(st.metric or "loading_pct")
    kind = st.compare["kind"] if st.compare else "yesterday"
    if m and m.cumulative:
        st.agg = "delta"
        if not s.time or s.time.get("kind") == "latest":
            st.time = {"kind": {"yesterday": "today", "last_week": "this_week", "last_month": "this_month", "previous_period": "today"}.get(kind, "today")}
        if st.entity in ("network",) or (not s.limit and not st.ids and st.entity in ("feeder", "substation") and not s.org and not s.substations and not s.group_by and re.search(r"\b(total|overall|network|grid|energy consumption)\b", "energy consumption" if True else "")):
            pass
    else:
        st.agg = s.agg or ("avg" if st.time.get("kind") not in ("latest", None) else "latest")
        if st.agg == "latest":
            st.time = {"kind": "latest"}


def _merge(prev: QueryState, s: Slots, prev_ids: list[str], resolver: Resolver | None) -> ParseResult:
    st = prev.copy()
    st.notes, st.defaulted = [], []
    changes: list[str] = []
    st.chart = prev.chart
    if s.clear_filters:
        st.filters, st.ids = [], []
        changes.append("removed all filters")
    for o in s.org:
        st.set_filter(_org_filter(o))
        changes.append(f"added filter: {_org_note(o) or o.get('name') or o['unit_id']}")
        for n in (_org_note(o), o.get("note")):
            if n and n not in st.notes:
                st.notes.append(n)
    if s.substations:
        st.set_filter({"field": "substation", "op": "in", "value": s.substations, "label": "substation " + ", ".join(s.substations)})
        changes.append("filtered to substation " + ", ".join(s.substations))
    if s.ids:
        if st.entity == "feeder" and any(i.startswith("FDR") for i in s.ids):
            st.ids = s.ids
        else:
            st.ids = s.ids
        changes.append("selected " + ", ".join(s.ids))
    if s.metric and s.metric not in ("loss_pct",) and s.metric != st.metric:
        st.metric = s.metric
        if s.metric in ("v_ll_kv", "v_pu"):
            st.metric = voltage_metric_for(st.entity, s.threshold.get("unit") if s.threshold else None)
        if not s.threshold:
            st.threshold = None
        changes.append(f"changed measurement to {METRICS[st.metric].label.lower()}")
    elif s.metric == "loss_pct":
        st.intent, st.entity = "losses", "feeder"
        changes.append("switched to technical losses")
    if s.threshold:
        st.threshold = {k: s.threshold[k] for k in ("op", "value", "unit")}
        changes.append("changed threshold")
    if s.min_count is not None:
        st.min_count = s.min_count
        changes.append("changed the outage count limit")
    if s.limit:
        st.limit = s.limit
        changes.append(f"limit {s.limit}")
    if s.order:
        st.order = s.order
    if s.group_by:
        st.group_by = s.group_by
        changes.append(f"grouped by {s.group_by}")
    if s.chart:
        st.chart = None if s.chart == "auto" else s.chart
        changes.append(f"chart: {s.chart}")
    if s.agg:
        st.agg = s.agg
        changes.append(f"aggregation: {s.agg}")
    if s.time and (s.time != prev.time):
        st.time = s.time
        if s.time.get("kind") != "latest" and st.agg == "latest":
            st.agg = "avg" if not METRICS.get(st.metric or "") or not METRICS[st.metric or ""].cumulative else "delta"
        if s.time.get("kind") == "latest":
            st.agg = "latest" if not (METRICS.get(st.metric or "") and METRICS[st.metric or ""].cumulative) else st.agg
        changes.append("time range changed")
    if s.compare_kind:
        st.intent = "compare"
        st.compare = {"kind": s.compare_kind}
        changes.append(f"compare with {s.compare_kind.replace('_', ' ')}")
        if s.pronoun and prev_ids:
            st.ids = prev_ids[:500]
            st.limit = None
            changes.append(f"kept the same {len(prev_ids)} assets")
        m = METRICS.get(st.metric or "loading_pct")
        if m and m.cumulative:
            st.agg = "delta"
            if st.time.get("kind") in ("latest", None):
                st.time = {"kind": {"yesterday": "today", "last_week": "this_week", "last_month": "this_month"}.get(s.compare_kind, "today")}
        elif st.time.get("kind") in ("latest", None):
            st.agg = "latest"
    elif s.pronoun and prev_ids and prev.intent == "compare":
        st.ids = prev_ids[:500]
    if not changes:
        return ParseResult(None, False, clarification={"message": "I'm not sure how that changes the previous question. Try e.g. “only Zone 1”, “top 5”, “as a line chart” or “compare with yesterday”.",
                                                       "options": ["Filter only Zone 1", "Show top 5", "Show as a line chart", "Compare with yesterday"]})
    if st.intent == "rank" and st.limit is None and not st.ids:
        st.limit = 10
    if st.intent == "list" and s.limit:
        st.intent = "rank"
    return ParseResult(st, True, True, prev.summary(), changes)
