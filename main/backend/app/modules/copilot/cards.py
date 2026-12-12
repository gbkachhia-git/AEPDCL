"""Rich-message card builders (JSON the UI renders): table · chart (ECharts option) · kpis · assets · citations · …"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

COLORS = {"normal": "#2e9e5b", "warning": "#e6c229", "high": "#f08a24", "critical": "#d64545", "grey": "#8b95a1", "info": "#4c8dff"}


def jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [jsonable(x) for x in v]
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, float):
        return None if v != v or v in (float("inf"), float("-inf")) else v
    if isinstance(v, (str, int, bool)) or v is None:
        return v
    try:
        return float(v)  # Decimal / numpy scalars
    except Exception:  # noqa: BLE001
        return str(v)


def col(key: str, label: str | None = None, fmt: str | None = None, link: str | None = None) -> dict[str, Any]:
    """Table column. `fmt`: text|int|float:N|pct:N|datetime ; `link`: 'asset' renders the cell as an asset chip."""
    return {"key": key, "label": label or key, "format": fmt or "text", "link": link}


def table_card(title: str, columns: list[dict[str, Any]], rows: list[dict[str, Any]], *, note: str | None = None, export_name: str | None = None, limit: int = 200) -> dict[str, Any]:
    shown = rows[:limit]
    return {"type": "table", "title": title, "columns": columns, "rows": jsonable(shown), "total_rows": len(rows), "truncated": len(rows) > limit, "note": note,
            "export_name": export_name or title.lower().replace(" ", "_")}


def chart_card(title: str, option: dict[str, Any], chart_type: str = "bar", note: str | None = None) -> dict[str, Any]:
    return {"type": "chart", "title": title, "chart_type": chart_type, "option": jsonable(option), "note": note}


def kpi_card(title: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """items: {label, value, unit?, status?, hint?, route?, query?}"""
    return {"type": "kpis", "title": title, "items": jsonable(items)}


def assets_card(assets: Iterable[dict[str, Any]], title: str = "Assets mentioned") -> dict[str, Any]:
    seen: dict[str, dict[str, Any]] = {}
    for a in assets:
        if a.get("asset_id") and a["asset_id"] not in seen:
            seen[a["asset_id"]] = {"asset_id": a["asset_id"], "asset_type": a.get("asset_type"), "name": a.get("name")}
    return {"type": "assets", "title": title, "items": list(seen.values())[:60]}


def citations_card(citations: list[dict[str, Any]], title: str = "Sources") -> dict[str, Any]:
    return {"type": "citations", "title": title, "items": jsonable(citations)}


def text_card(title: str, text: str) -> dict[str, Any]:
    return {"type": "text", "title": title, "text": text}


def bar_option(categories: list[str], values: list[float | None], *, name: str, unit: str = "", colors: list[str] | None = None,
               limit_lines: list[tuple[str, float, str]] | None = None, horizontal: bool = False) -> dict[str, Any]:
    data = []
    for i, v in enumerate(values):
        d: dict[str, Any] = {"value": v}
        if colors and i < len(colors):
            d["itemStyle"] = {"color": colors[i]}
        data.append(d)
    cat_axis = {"type": "category", "data": categories, "axisLabel": {"rotate": 0 if horizontal else 35, "interval": 0}}
    val_axis = {"type": "value", "name": unit}
    series: dict[str, Any] = {"type": "bar", "name": name, "data": data, "barMaxWidth": 36}
    if limit_lines:
        series["markLine"] = {"symbol": "none", "silent": True, "data": [{"yAxis" if not horizontal else "xAxis": v, "name": n, "lineStyle": {"color": c, "type": "dashed"},
                                                                          "label": {"formatter": f"{n} {v:g}"}} for n, v, c in limit_lines]}
    return {"tooltip": {"trigger": "axis"}, "grid": {"left": 56, "right": 24, "top": 36, "bottom": 70 if not horizontal else 30, "containLabel": True},
            "xAxis": val_axis if horizontal else cat_axis, "yAxis": cat_axis if horizontal else val_axis, "series": [series]}


def line_option(series: list[dict[str, Any]], *, unit: str = "", x_type: str = "time") -> dict[str, Any]:
    """series: [{name, points:[[iso_ts, value], …]}]"""
    return {"tooltip": {"trigger": "axis"}, "legend": {"top": 0}, "grid": {"left": 56, "right": 24, "top": 36, "bottom": 40, "containLabel": True},
            "xAxis": {"type": x_type}, "yAxis": {"type": "value", "name": unit, "scale": True},
            "series": [{"type": "line", "name": s["name"], "showSymbol": False, "smooth": False, "data": s["points"]} for s in series]}


def class_color(cls: str | None) -> str:
    return COLORS.get(cls or "", COLORS["grey"])
