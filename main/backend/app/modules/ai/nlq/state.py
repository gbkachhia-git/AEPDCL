"""Structured query state persisted per chat session — what makes follow-up questions refine the previous query.

Example (D5):  "Show the top 10 overloaded feeders and generate a bar chart"
   -> {intent: rank, entity: feeder, metric: loading_pct, agg: latest, order: desc, limit: 10, chart: bar}
               "Filter only Zone 1."          -> filters += {field: org, value: Z1}
               "Compare their loading with yesterday" -> ids pinned to the previous result, compare: {kind: yesterday}
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class QueryState:
    intent: str = "rank"  # rank | profile | compare | count_events | losses | stale | inventory | alerts | total | trend
    entity: str = "feeder"  # feeder | substation | distribution_transformer | power_transformer | transformer | smart_meter |
    #                         solar_pv | bess | consumer | alert | outage | network
    metric: str | None = None  # key of semantic.METRICS
    agg: str = "latest"  # latest | avg | max | min | sum | delta (energy in window) | count
    time: dict[str, Any] = field(default_factory=lambda: {"kind": "latest"})
    filters: list[dict[str, Any]] = field(default_factory=list)  # {field: org|substation|feeder|metric|category|severity|state|type, op, value, label}
    ids: list[str] = field(default_factory=list)  # pinned asset ids ("their", "those")
    order: str = "desc"
    limit: int | None = None
    group_by: str | None = None  # substation | zone | feeder | hour | day | category | severity | state | type | status | hour_of_day
    compare: dict[str, Any] | None = None  # {kind: yesterday | previous_period | last_week | last_month}
    chart: str | None = None  # bar | line | pie | table | None (auto)
    threshold: dict[str, Any] | None = None  # {op: > | < | >= | <=, value: float, unit}
    min_count: int | None = None  # for count_events: more than N
    notes: list[str] = field(default_factory=list)  # interpretation notes surfaced to the user
    defaulted: list[str] = field(default_factory=list)  # which slots were defaulted (for transparency)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "QueryState":
        if not d:
            return cls()
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def copy(self) -> "QueryState":
        return QueryState.from_dict(self.to_dict())

    # ---- helpers
    def org_filters(self) -> list[dict[str, Any]]:
        return [f for f in self.filters if f.get("field") == "org"]

    def set_filter(self, f: dict[str, Any]) -> None:
        """Replace an existing filter of the same field (+ same org level) else append."""
        key = (f.get("field"), f.get("level"))
        self.filters = [x for x in self.filters if (x.get("field"), x.get("level")) != key] + [f]

    def summary(self) -> str:
        """Human-readable one-liner used in the 'refining previous query' banner."""
        from .semantic import ENTITY_LABEL, METRICS  # local import (avoid cycle)

        ent = ENTITY_LABEL.get(self.entity, self.entity)
        m = METRICS.get(self.metric or "")
        parts: list[str] = []
        if self.intent == "rank":
            lim = f"top {self.limit} " if self.limit else ""
            parts.append(f"{lim}{ent} by {m.label.lower() if m else (self.metric or '')}")
        elif self.intent == "profile":
            parts.append(f"{(m.label if m else 'load').lower()} profile of {ent}")
        elif self.intent == "compare":
            parts.append(f"comparison of {(m.label if m else 'values').lower()} for {ent}")
        else:
            parts.append(f"{self.intent.replace('_', ' ')} for {ent}")
        for f in self.filters:
            parts.append(f.get("label") or f"{f.get('field')} {f.get('op', '=')} {f.get('value')}")
        if self.ids:
            parts.append(f"{len(self.ids)} selected assets")
        return ", ".join(parts)
