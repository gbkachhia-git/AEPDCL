"""Result presentation: column metadata, chart recommendation (+ ECharts option), plain-English explanation, provenance."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any

from .executor import ExecResult
from .sqlbuild import Built
from .state import QueryState

PALETTE = ["#2f80ed", "#f2994a", "#27ae60", "#9b51e0", "#eb5757", "#56ccf2", "#bb6bd9", "#219653", "#f2c94c", "#6fcf97"]
_TIME_HINT = ("hour", "day", "bucket", "time", "ts", "date", "at", "period_start")


def column_meta(cols: list[str], built: Built | None, rows: list[list[Any]]) -> list[dict[str, Any]]:
    meta = []
    for i, c in enumerate(cols):
        label, unit = (built.labels.get(c) if built else None) or (c.replace("_", " ").capitalize(), "")
        sample = next((r[i] for r in rows if r[i] is not None), None)
        kind = "number" if isinstance(sample, (int, float)) and not isinstance(sample, bool) else ("time" if isinstance(sample, str) and len(sample) >= 10 and sample[4:5] == "-" and sample[:4].isdigit() else "text")
        meta.append({"name": c, "label": label, "unit": unit, "kind": kind})
    return meta


def recommend_chart(built: Built | None, st: QueryState | None, cols: list[dict[str, Any]], rows: list[list[Any]], requested: str | None) -> dict[str, Any]:
    """Descriptor: {type, x, y[], series, x_label, y_label, alternatives[], reason}. `requested` (user's words) always wins."""
    names = [c["name"] for c in cols]
    nums = [c["name"] for c in cols if c["kind"] == "number"]
    hint = dict(built.chart) if built else {}
    if not rows or not nums:
        return {"type": "table", "alternatives": ["table"], "reason": "no numeric data to chart"}
    ctype = hint.get("type", "bar")
    x = hint.get("x") if hint.get("x") in names else next((n for n in names if n not in nums), names[0])
    ys = [y for y in hint.get("y", []) if y in names] or nums[:1]
    series = hint.get("series") if hint.get("series") in names else None
    if built is None:  # free-form SQL (LLM / user): infer from the shape of the result
        time_cols = [c["name"] for c in cols if c["kind"] == "time"]
        if time_cols and len(rows) > 1:
            ctype, x = "line", time_cols[0]
            texts = [c["name"] for c in cols if c["kind"] == "text"]
            series = texts[0] if texts and len(nums) == 1 and len({r[names.index(texts[0])] for r in rows}) > 1 else None
    reason = "auto"
    if ctype == "line" and len(rows) < 2:
        ctype = "bar"
    if requested and requested != "auto":
        reason = "requested"
        ctype = requested
        if ctype == "line" and hint.get("type") != "line":
            # a line over unordered categories is allowed but flagged
            reason = "requested (categorical x-axis)"
    # sensible limits
    if ctype == "pie" and (len(ys) > 1 or len(rows) > 12):
        ys = ys[:1]
    if ctype == "table":
        return {"type": "table", "alternatives": ["table"], "reason": reason}
    alts = ["bar", "line", "pie", "table"] if len(rows) <= 40 else ["bar", "line", "table"]
    if hint.get("type") == "line" and series:
        alts = ["line", "bar", "table"]
    ylab = hint.get("y_label")
    xlab = next((c["label"] for c in cols if c["name"] == x), x)
    return {"type": ctype, "x": x, "y": ys, "series": series, "x_label": xlab, "y_label": ylab or ", ".join(next((c["label"] for c in cols if c["name"] == y), y) for y in ys),
            "grouped": bool(hint.get("grouped")), "time_axis": bool(hint.get("time_axis")), "alternatives": alts, "reason": reason}


def echarts_option(desc: dict[str, Any], cols: list[dict[str, Any]], rows: list[list[Any]], title: str | None = None) -> dict[str, Any] | None:
    """ECharts option for the descriptor (same logic is mirrored in the UI so the user can switch chart type client-side)."""
    if desc.get("type") in (None, "table"):
        return None
    names = [c["name"] for c in cols]
    xi = names.index(desc["x"])
    ys = desc["y"]
    yi = [names.index(y) for y in ys]
    lab = {c["name"]: c["label"] for c in cols}
    t = desc["type"]
    base: dict[str, Any] = {"title": {"text": title or "", "left": "center", "textStyle": {"fontSize": 13}}, "tooltip": {"trigger": "axis" if t != "pie" else "item"},
                            "color": PALETTE, "grid": {"left": 56, "right": 24, "top": 56, "bottom": 70, "containLabel": True}, "legend": {"top": 28, "type": "scroll"}}
    if t == "pie":
        base["tooltip"] = {"trigger": "item", "formatter": "{b}: {c} ({d}%)"}
        base["series"] = [{"type": "pie", "radius": ["35%", "65%"], "data": [{"name": str(r[xi]), "value": r[yi[0]]} for r in rows if r[yi[0]] is not None]}]
        return base
    series_i = names.index(desc["series"]) if desc.get("series") in names else None
    if series_i is not None:
        xs = list(dict.fromkeys(r[xi] for r in rows))
        groups: dict[Any, dict[Any, Any]] = {}
        for r in rows:
            groups.setdefault(r[series_i], {})[r[xi]] = r[yi[0]]
        base["xAxis"] = {"type": "category", "data": xs, "axisLabel": {"rotate": 0 if len(xs) < 12 else 45}}
        base["yAxis"] = {"type": "value", "name": desc.get("y_label", "")}
        base["series"] = [{"name": str(k), "type": "line" if t == "line" else "bar", "showSymbol": False, "smooth": False, "data": [g.get(x) for x in xs]} for k, g in groups.items()]
        base["dataZoom"] = [{"type": "inside"}, {"type": "slider", "height": 16, "bottom": 8}] if len(xs) > 24 else []
        return base
    xs = [r[xi] for r in rows]
    base["xAxis"] = {"type": "category", "data": xs, "axisLabel": {"rotate": 0 if len(xs) <= 8 else 40, "interval": 0 if len(xs) <= 20 else "auto"}}
    base["yAxis"] = {"type": "value", "name": desc.get("y_label", "")}
    base["series"] = [{"name": lab.get(y, y), "type": "line" if t == "line" else "bar", "showSymbol": len(xs) < 30, "data": [r[i] for r in rows]} for y, i in zip(ys, yi)]
    if len(xs) > 24:
        base["dataZoom"] = [{"type": "inside"}, {"type": "slider", "height": 16, "bottom": 8}]
    return base


# ------------------------------------------------------------------------------------------------ explanation
def _fmt(v: Any, unit: str = "") -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float):
        s = f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) < 1000 else f"{v:,.0f}"
    else:
        s = f"{v:,}" if isinstance(v, int) else str(v)
    return f"{s} {unit}".strip() if unit else s


def explain(built: Built | None, st: QueryState | None, cols: list[dict[str, Any]], rows: list[list[Any]], result: ExecResult | None, anchor: datetime | None, tz: str) -> str:
    if built is None:
        return ""
    n = len(rows)
    names = [c["name"] for c in cols]
    kind = built.kind
    parts: list[str] = [built.title + "."]
    if n == 0 and kind == "affected_consumers":
        return (f"{built.title}. 0 consumers - no outage is currently active, every transformer is energised." if not (built.window)
                else f"{built.title}. 0 consumers - no outage started in that period.")
    if n == 0:
        parts.append("No rows matched.")
        if st and st.threshold and st.threshold.get("op") == "outside":
            parts.append("Good news: nothing is currently outside the configured normal voltage band.")
        elif st and st.threshold:
            parts.append("Try a lower threshold, a longer period, or remove a filter.")
        elif st and st.filters:
            parts.append("Try removing a filter (for example “all zones”).")
        return " ".join(parts)

    def col(name: str) -> int | None:
        return names.index(name) if name in names else None

    def label(name: str) -> str:
        c = next((c for c in cols if c["name"] == name), None)
        return f"{c['label']}" if c else name

    def unit(name: str) -> str:
        c = next((c for c in cols if c["name"] == name), None)
        return c["unit"] if c else ""

    if kind in ("rank",) and built.chart.get("y"):
        y = built.chart["y"][0]
        yi, ni, ai = col(y), col("name"), col("asset_id")
        if yi is not None and ni is not None:
            top = rows[0]
            asc = bool(st and st.order == "asc")  # ascending order: the first row is the LOWEST value
            first_w, last_w = ("Lowest", "Highest shown") if asc else ("Highest", "Lowest shown")
            parts.append(f"{n} row{'s' if n != 1 else ''}. {first_w}: {top[ni]}" + (f" ({top[ai]})" if ai is not None else "") + f" at {_fmt(top[yi], unit(y))}.")
            if len(rows) > 1:
                last = rows[-1]
                parts.append(f"{last_w}: {last[ni]} at {_fmt(last[yi], unit(y))}.")
            if y == "loading_pct" or y.endswith("_loading_pct"):
                over = sum(1 for r in rows if isinstance(r[yi], (int, float)) and r[yi] > 100)
                hi = sum(1 for r in rows if isinstance(r[yi], (int, float)) and 90 < r[yi] <= 100)
                parts.append(f"{over} of {n} exceed 100 % (overloaded)" + (f" and {hi} are between 90 % and 100 %." if hi else "."))
    elif kind == "compare":
        names_set = set(names)
        if "period" in names_set and "energy_kwh" in names_set:
            vals = {r[names.index("period")]: r[names.index("energy_kwh")] for r in rows}
            t, ys, yf = vals.get("Today (so far)"), vals.get("Yesterday (same period)"), vals.get("Yesterday (full day)")
            if t is not None and ys:
                ch = (t - ys) / ys * 100 if ys else None
                parts.append(f"Today so far {_fmt(t, 'kWh')} vs {_fmt(ys, 'kWh')} for the same period yesterday" + (f" ({ch:+.1f} %)." if ch is not None else ".")
                             + (f" Yesterday's full day was {_fmt(yf, 'kWh')}." if yf is not None else ""))
        else:
            chg = next((c for c in ("change_pct", "change") if c in names_set), None)
            if chg:
                ci = names.index(chg)
                vals = [(r[names.index("name")], r[ci]) for r in rows if r[ci] is not None]
                if vals:
                    up = max(vals, key=lambda x: x[1])
                    dn = min(vals, key=lambda x: x[1])
                    parts.append(f"{n} assets compared. Largest increase: {up[0]} ({_fmt(up[1], unit(chg))}); largest decrease: {dn[0]} ({_fmt(dn[1], unit(chg))}).")
    elif kind == "profile":
        y = built.chart["y"][0]
        yi = col(y)
        if yi is not None:
            vals = [r[yi] for r in rows if isinstance(r[yi], (int, float))]
            if vals:
                hi = max(range(len(rows)), key=lambda i: rows[i][yi] if isinstance(rows[i][yi], (int, float)) else float("-inf"))
                parts.append(f"{n} points. Peak {_fmt(rows[hi][yi], unit(y))} at {rows[hi][0]}; minimum {_fmt(min(vals), unit(y))}.")
    elif kind == "count_events":
        ci = col("outages")
        if ci is not None:
            parts.append(f"{n} asset{'s' if n != 1 else ''} listed; the most affected has {rows[0][ci]} outage{'s' if rows[0][ci] != 1 else ''} ({rows[0][col('name') or 0]}).")
    elif kind == "losses":
        li, ni = col("loss_pct"), col("name")
        if li is not None and ni is not None:
            parts.append(f"Highest technical loss: {rows[0][ni]} at {_fmt(rows[0][li], '%')} ({_fmt(rows[0][col('loss_kwh')], 'kWh')}).")
    elif kind == "stale":
        parts.append(f"{n} asset{'s' if n != 1 else ''} have not communicated within the period" + (" (list truncated)." if result and result.truncated else "."))
    elif kind == "affected_consumers":
        ci, ti = col("consumers"), col("transformers")
        total = sum(r[ci] for r in rows if isinstance(r[ci], (int, float))) if ci is not None else 0
        tr = sum(r[ti] for r in rows if isinstance(r[ti], (int, float))) if ti is not None else 0
        parts.append(f"{_fmt(total)} consumers behind {_fmt(tr)} transformer(s) across {n} outage{'s' if n != 1 else ''}"
                     + (f"; the largest is {rows[0][col('name') or 0]} ({_fmt(rows[0][ci])} consumers)." if n > 0 and ci is not None else "."))
    elif kind == "inventory" and n == 1 and built.chart.get("type") == "table" and isinstance(rows[0][0], (int, float)):
        extra = f" with a total rated capacity of {_fmt(rows[0][1], 'kVA')}" if len(rows[0]) > 1 and isinstance(rows[0][1], (int, float)) and rows[0][1] else ""
        parts.append(f"There are {_fmt(rows[0][0])} {label(names[0]).lower()}{extra}.")
    elif kind in ("inventory", "total", "peak", "alerts"):
        parts.append(f"{n} row{'s' if n != 1 else ''}.")
        if kind == "total" and rows and rows[0]:
            parts.append(" ".join(f"{label(c)}: {_fmt(rows[0][i], unit(c))}." for i, c in enumerate(names) if c.startswith("total_")))
    else:
        parts.append(f"{n} row{'s' if n != 1 else ''}.")
    if result and result.truncated:
        parts.append("Result truncated to the row limit.")
    return " ".join(parts)


def provenance(built: Built | None, anchor: datetime | None, tz: str, mode: str, scope_applied: bool) -> dict[str, Any]:
    return {
        "data_class": (built.data_class if built else "measured"),
        "origin": "simulator",
        "sources": (built.tables if built else []),
        "as_of": anchor.astimezone(timezone.utc).isoformat() if anchor else None,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "time_zone": tz,
        "mode": mode,
        "scope_restricted": scope_applied,
    }


def suggestions_for(st: QueryState | None, kind: str, has_rows: bool) -> list[str]:
    if st is None:
        return []
    out: list[str] = []
    if kind == "rank":
        out = ["Filter only Zone 1", "Compare their " + ("loading" if (st.metric or "") == "loading_pct" else "values") + " with yesterday", "Show as a line chart", "Show top 5"]
    elif kind == "compare":
        out = ["Show as a table", "Compare with last month", "Filter only Zone 2"]
    elif kind == "profile":
        out = ["Show as a bar chart", "Show for the last 7 days", "Show voltage profile"]
    elif kind in ("count_events", "losses", "stale"):
        out = ["Filter only Zone 2", "Show as a pie chart", "Show top 5"]
    else:
        out = ["Show top 10 feeders by loading", "Show as a table"]
    return out


# ------------------------------------------------------------------------------------------------ exports
def to_csv(columns: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(columns)
    w.writerows(rows)
    return ("﻿" + buf.getvalue()).encode("utf-8")


def to_xlsx(columns: list[str], rows: list[list[Any]], sql: str | None = None, title: str | None = None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Result"
    ws.append(columns)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3A5F")
    for r in rows:
        ws.append([("" if v is None else v) for v in r])
    for i, name in enumerate(columns, 1):
        width = max(len(str(name)), *(len(str(r[i - 1])) for r in rows[:200])) if rows else len(str(name))
        ws.column_dimensions[ws.cell(1, i).column_letter].width = min(max(10, width + 2), 48)
    ws.freeze_panes = "A2"
    if sql:
        w2 = wb.create_sheet("Query")
        w2.append(["Title", title or ""])
        w2.append(["Generated at (UTC)", datetime.now(timezone.utc).isoformat()])
        w2.append(["SQL", sql])
        w2.column_dimensions["A"].width = 22
        w2.column_dimensions["B"].width = 120
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
