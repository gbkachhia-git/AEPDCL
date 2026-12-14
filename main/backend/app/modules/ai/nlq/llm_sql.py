"""LLM-backed Text-to-SQL (used only when a provider is configured). The output is UNTRUSTED: it goes through exactly the same
validator / scope injection / read-only executor as planner SQL, and the deterministic planner is the fallback."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.modules.ai.llm import ChatMessage, LLMError, LLMProvider

from .catalog import Catalog

SYSTEM = """You are a senior PostgreSQL analyst for an electricity distribution utility (DISCOM).
Translate the user's question into ONE read-only PostgreSQL SELECT statement over the schema below.

Rules:
- Output JSON only: {{"sql": "...", "chart": "bar|line|pie|table|null", "explanation": "one or two plain sentences"}}.
- Use ONLY the tables and columns listed. Never write INSERT/UPDATE/DELETE/DDL, never call functions that are not standard SQL aggregates/date/math/string functions.
- Current values come from telemetry_latest; history from telemetry (UTC timestamps) or the hourly/daily rollups. Join assets for names.
- Energy used in a window = MAX(energy_kwh) - MIN(energy_kwh) of the cumulative register inside the window.
- "Today"/"yesterday" are calendar days in time zone {tz}; the data clock is {anchor} (UTC) — use it instead of now() for relative periods.
- Org filters: walk org_units.parent_id (levels: discom > region > zone > circle > division > subdivision; level is a string; names like 'Pune Zone', and 'Zone 1' means the 1st zone by unit_id); assets.org_unit_id may be NULL for feeders — fall back to the substation's org_unit_id.
- Add ORDER BY and a LIMIT (max 1000). Prefer readable aliases (asset_id, name, value columns).
- Follow-up questions refine the PREVIOUS query: keep its meaning and apply the change.

SCHEMA:
{schema}
"""

FEW_SHOT = [
    ("Top 5 feeders by current loading",
     "SELECT a.asset_id, a.name, ROUND(CAST(tl.loading_pct AS DECIMAL), 1) AS loading_pct FROM assets a JOIN telemetry_latest tl ON tl.asset_id = a.asset_id "
     "WHERE a.asset_type = 'feeder' AND a.deleted_at IS NULL AND tl.loading_pct IS NOT NULL ORDER BY tl.loading_pct DESC LIMIT 5", "bar"),
    ("Hourly average load of substation SS01 over the last 24 hours",
     "SELECT date_trunc('hour', t.ts AT TIME ZONE 'Asia/Kolkata') AS hour_local, ROUND(CAST(AVG(t.p_kw) AS DECIMAL), 1) AS avg_p_kw FROM telemetry t "
     "WHERE t.asset_id = 'SS01' AND t.ts >= TIMESTAMPTZ '{anchor}' - INTERVAL '24 hours' GROUP BY 1 ORDER BY 1", "line"),
]


@dataclass
class LlmSql:
    sql: str
    chart: str | None
    explanation: str | None
    raw: str


def _parse(text: str) -> LlmSql:
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.S)
    if m:
        t = m.group(1)
    else:
        a, b = t.find("{"), t.rfind("}")
        if a != -1 and b > a:
            t = t[a:b + 1]
    try:
        d = json.loads(t)
        sql = str(d.get("sql") or "").strip()
        chart = d.get("chart")
        return LlmSql(sql, chart if chart in ("bar", "line", "pie", "table") else None, (d.get("explanation") or None), text)
    except ValueError:
        m2 = re.search(r"```sql\s*(.*?)```", text, re.S | re.I)
        if m2:
            return LlmSql(m2.group(1).strip(), None, None, text)
        raise LLMError("The model did not return valid JSON with an 'sql' field.")


def generate(provider: LLMProvider, catalog: Catalog, question: str, anchor: datetime, tz: str, prev: dict[str, Any] | None = None,
             error: str | None = None, bad_sql: str | None = None) -> LlmSql:
    a = anchor.strftime("%Y-%m-%d %H:%M:%S")
    msgs = [ChatMessage("system", SYSTEM.format(schema=catalog.describe_for_prompt(), tz=tz, anchor=a))]
    for q, sql, chart in FEW_SHOT:
        msgs.append(ChatMessage("user", q))
        msgs.append(ChatMessage("assistant", json.dumps({"sql": sql.replace("{anchor}", a), "chart": chart, "explanation": ""})))
    if prev and prev.get("question") and prev.get("sql"):
        msgs.append(ChatMessage("user", prev["question"]))
        msgs.append(ChatMessage("assistant", json.dumps({"sql": prev["sql"], "chart": prev.get("chart"), "explanation": ""})))
    if error and bad_sql:
        msgs.append(ChatMessage("user", question))
        msgs.append(ChatMessage("assistant", json.dumps({"sql": bad_sql, "chart": None, "explanation": ""})))
        msgs.append(ChatMessage("user", f"That query failed: {error}\nReturn a corrected JSON answer for the same question."))
    else:
        msgs.append(ChatMessage("user", question))
    res = provider.chat(msgs, json_mode=True, temperature=0.0, max_tokens=900, purpose="nlq_sql")
    return _parse(res.text)
