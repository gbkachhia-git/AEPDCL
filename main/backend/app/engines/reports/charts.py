"""Matplotlib chart rendering (PNG bytes) for report sections - object-oriented API, no pyplot global state."""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any

import matplotlib

matplotlib.use("Agg", force=False)
import matplotlib.dates as mdates  # noqa: E402
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.patches import PathPatch  # noqa: E402
from matplotlib.path import Path  # noqa: E402

from .spec import ChartSection, _parse_dt  # noqa: E402

PALETTE = ["#2563eb", "#f59e0b", "#16a34a", "#dc2626", "#7c3aed", "#0891b2", "#db2777", "#65a30d", "#6b7280", "#ea580c"]
SANKEY_COLORS = {"technical_loss": "#f59e0b", "commercial_loss": "#dc2626", "billed": "#16a34a", "delivered": "#16a34a", "energy": "#93c5fd", "node": "#2563eb"}


def _style(ax: Any, c: ChartSection) -> None:
    ax.set_title(c.title, fontsize=10, loc="left", fontweight="bold")
    if c.x_label:
        ax.set_xlabel(c.x_label, fontsize=8)
    if c.y_label:
        ax.set_ylabel(c.y_label, fontsize=8)
    ax.tick_params(labelsize=7)
    ax.grid(True, alpha=0.25, linewidth=0.5)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)


def _xs(vals: list) -> tuple[list, bool]:
    """Try to interpret x values as datetimes."""
    dts = [_parse_dt(v) if isinstance(v, (str, datetime)) else None for v in vals]
    if vals and all(d is not None for d in dts) and all(isinstance(v, (str, datetime)) for v in vals):
        return [d.replace(tzinfo=None) if d.tzinfo is None else d for d in dts], True
    return list(vals), False


def _sankey(ax: Any, c: ChartSection) -> None:
    data = c.sankey or {"nodes": [], "links": []}
    nodes = {n["id"]: n for n in data["nodes"]}
    links = [l for l in data["links"] if l["value"] > 0 and l["source"] in nodes and l["target"] in nodes]
    ax.set_axis_off()
    ax.set_title(c.title, fontsize=10, loc="left", fontweight="bold")
    if not links:
        ax.text(0.5, 0.5, "no flow data", ha="center", va="center", fontsize=9)
        return
    inflow, outflow = {}, {}
    for l in links:
        outflow[l["source"]] = outflow.get(l["source"], 0.0) + l["value"]
        inflow[l["target"]] = inflow.get(l["target"], 0.0) + l["value"]
    depth: dict[str, int] = {n: 0 for n in nodes}
    for _ in range(len(nodes) + 1):  # longest-path layering
        ch = False
        for l in links:
            if depth[l["target"]] < depth[l["source"]] + 1:
                depth[l["target"]] = depth[l["source"]] + 1
                ch = True
        if not ch:
            break
    cols: dict[int, list[str]] = {}
    for n in nodes:
        if n in inflow or n in outflow:
            cols.setdefault(depth[n], []).append(n)
    maxd = max(cols)
    size = {n: max(inflow.get(n, 0.0), outflow.get(n, 0.0)) for n in nodes}
    total = max(sum(size[n] for n in col) for col in cols.values())
    gap = 0.03 * total
    scale_h = 1.0 / (total + gap * max(len(col) for col in cols.values()))
    xw = 0.02
    pos: dict[str, tuple[float, float]] = {}
    for d, col in cols.items():
        col.sort(key=lambda n: -size[n])
        y = 0.0
        x = d / max(maxd, 1) * (1 - xw)
        for n in col:
            pos[n] = (x, y)
            y += size[n] * scale_h + gap * scale_h
    used_out = {n: 0.0 for n in nodes}
    used_in = {n: 0.0 for n in nodes}
    for l in sorted(links, key=lambda l: (depth[l["source"]], -l["value"])):
        s, t, v = l["source"], l["target"], l["value"]
        x0 = pos[s][0] + xw
        x1 = pos[t][0]
        y0 = pos[s][1] + used_out[s] * scale_h
        y1 = pos[t][1] + used_in[t] * scale_h
        h = v * scale_h
        used_out[s] += v
        used_in[t] += v
        xm = (x0 + x1) / 2
        verts = [(x0, y0), (xm, y0), (xm, y1), (x1, y1), (x1, y1 + h), (xm, y1 + h), (xm, y0 + h), (x0, y0 + h), (x0, y0)]
        codes = [Path.MOVETO, Path.CURVE4, Path.CURVE4, Path.CURVE4, Path.LINETO, Path.CURVE4, Path.CURVE4, Path.CURVE4, Path.CLOSEPOLY]
        color = SANKEY_COLORS.get(l.get("kind") or nodes[t].get("kind") or "energy", "#93c5fd")
        ax.add_patch(PathPatch(Path(verts, codes), facecolor=color, edgecolor="none", alpha=0.55))
    for n, (x, y) in pos.items():
        h = size[n] * scale_h
        ax.add_patch(PathPatch(Path([(x, y), (x + xw, y), (x + xw, y + h), (x, y + h), (x, y)], [Path.MOVETO, Path.LINETO, Path.LINETO, Path.LINETO, Path.CLOSEPOLY]),
                               facecolor="#1f2937", edgecolor="none"))
        label = f"{nodes[n].get('label', n)}  ({size[n]:,.0f})"
        ax.text(x + xw + 0.008, y + h / 2, label, ha="left", va="center", fontsize=6)
    ax.set_xlim(-0.02, 1.34)  # room for the labels of the last column
    ax.set_ylim(0, 1.02)


def render_chart_png(c: ChartSection, width_in: float = 6.8, dpi: int = 160) -> bytes:
    """Render a chart section to PNG bytes. Raises ``ValueError`` when the chart has no data."""
    if c.chart_type == "sankey":
        if not (c.sankey and c.sankey.get("links")):
            raise ValueError("chart has no data")
    elif not c.series or not any(len(s.x) for s in c.series):
        raise ValueError("chart has no data")
    fig = Figure(figsize=(width_in, width_in * c.height_ratio), dpi=dpi)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    t = c.chart_type
    if t == "sankey":
        _sankey(ax, c)
    elif t == "pie":
        s = c.series[0]
        vals = [float(v) for v in s.y]
        ax.pie(vals, labels=[str(x) for x in s.x], autopct=lambda p: f"{p:.1f}%" if p >= 3 else "", colors=PALETTE[: len(vals)], startangle=90,
               textprops={"fontsize": 7}, wedgeprops={"linewidth": 0.5, "edgecolor": "white"})
        ax.set_title(c.title, fontsize=10, loc="left", fontweight="bold")
        ax.axis("equal")
    elif t == "line":
        _style(ax, c)
        is_dt = False
        for i, s in enumerate(c.series):
            xs, is_dt = _xs(list(s.x))
            ax.plot(xs, [None if v is None else float(v) for v in s.y], label=s.name, color=PALETTE[i % len(PALETTE)], linewidth=1.4)
        if is_dt:
            ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(ax.xaxis.get_major_locator()))
        if len(c.series) > 1:
            ax.legend(fontsize=7, frameon=False)
    elif t in ("bar", "hbar", "stacked_bar"):
        _style(ax, c)
        cats = [str(x) for x in c.series[0].x]
        n = len(c.series)
        idx = list(range(len(cats)))
        w = 0.8 / (1 if t == "stacked_bar" else n)
        bottom = [0.0] * len(cats)
        for i, s in enumerate(c.series):
            ys = [0.0 if v is None else float(v) for v in s.y]
            pos = idx if t == "stacked_bar" else [k - 0.4 + w * (i + 0.5) for k in idx]
            if t == "hbar":
                ax.barh(pos, ys, height=w, label=s.name, color=PALETTE[i % len(PALETTE)])
            else:
                ax.bar(pos, ys, width=w, label=s.name, color=PALETTE[i % len(PALETTE)], bottom=bottom if t == "stacked_bar" else None)
            if t == "stacked_bar":
                bottom = [b + y for b, y in zip(bottom, ys)]
        if t == "hbar":
            ax.set_yticks(idx)
            ax.set_yticklabels(cats, fontsize=7)
            ax.invert_yaxis()
        else:
            ax.set_xticks(idx)
            ax.set_xticklabels(cats, fontsize=7, rotation=30 if max((len(x) for x in cats), default=0) > 8 else 0, ha="right" if max((len(x) for x in cats), default=0) > 8 else "center")
        if n > 1:
            ax.legend(fontsize=7, frameon=False)
    else:
        raise ValueError(f"unknown chart type {t!r}")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    return buf.getvalue()
