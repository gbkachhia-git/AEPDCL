"""XLSX renderer (openpyxl): Summary sheet + one sheet per table + native charts (Sankey as image)."""
from __future__ import annotations

import io
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .charts import render_chart_png
from .spec import ChartSection, ReportSpec, TableSection, excel_value, format_value

HEAD_FILL = PatternFill("solid", fgColor="1F3A5F")
HEAD_FONT = Font(bold=True, color="FFFFFF")
ZEBRA = PatternFill("solid", fgColor="F3F6FA")
THIN = Side(style="thin", color="C9D2DE")
_BAD = re.compile(r"[\[\]\*\?/\\:]")


def _sheet_name(title: str, used: set[str]) -> str:
    base = _BAD.sub("-", title).strip("' ")[:31] or "Sheet"
    name, i = base, 2
    while name.lower() in used:
        suffix = f" ({i})"
        name = base[: 31 - len(suffix)] + suffix
        i += 1
    used.add(name.lower())
    return name


def _width(values: list[str], title: str) -> float:
    return float(min(60, max(8, len(title) + 2, *(len(v) + 2 for v in values[:300]) if values else [0])))


def _prov_text(spec: ReportSpec, sec: Any) -> str:
    p = spec.prov(sec)
    return p.line() if p else ""


def _write_table(ws: Any, spec: ReportSpec, sec: TableSection, start_row: int = 1) -> int:
    cols = sec.cols()
    m = sec.matrix()
    ws.cell(row=start_row, column=1, value=sec.title).font = Font(bold=True, size=13, color="1F3A5F")
    ws.cell(row=start_row + 1, column=1, value=_prov_text(spec, sec)).font = Font(italic=True, size=8, color="6B7280")
    hr = start_row + 3
    for j, c in enumerate(cols, 1):
        cell = ws.cell(row=hr, column=j, value=c.title)
        cell.fill, cell.font = HEAD_FILL, HEAD_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    widths = [[c.title] for c in cols]
    for i, row in enumerate(m):
        for j, (v, c) in enumerate(zip(row, cols), 1):
            val, nf = excel_value(v, c.format)
            cell = ws.cell(row=hr + 1 + i, column=j, value=val)
            if nf:
                cell.number_format = nf
            if c.align:
                cell.alignment = Alignment(horizontal=c.align)
            if i % 2 == 1:
                cell.fill = ZEBRA
            widths[j - 1].append(format_value(v, c.format))
    last = hr + len(m)
    tot = sec.totals_row()
    if tot is not None:
        last += 1
        for j, (v, c) in enumerate(zip(tot, cols), 1):
            val, nf = excel_value(v, c.format)
            cell = ws.cell(row=last, column=j, value=val)
            cell.font = Font(bold=True)
            cell.border = Border(top=Side(style="medium", color="1F3A5F"))
            if nf:
                cell.number_format = nf
    for j, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(j)].width = _width(w[1:], w[0])
    ws.freeze_panes = ws.cell(row=hr + 1, column=1)
    if cols:
        ws.auto_filter.ref = f"A{hr}:{get_column_letter(len(cols))}{hr + max(len(m), 1)}"
    return last


def _write_chart(ws: Any, spec: ReportSpec, c: ChartSection) -> None:
    ws.cell(row=1, column=1, value=c.title).font = Font(bold=True, size=13, color="1F3A5F")
    ws.cell(row=2, column=1, value=_prov_text(spec, c)).font = Font(italic=True, size=8, color="6B7280")
    has_data = bool((c.sankey or {}).get("links")) if c.chart_type == "sankey" else bool(c.series and any(len(s.x) for s in c.series))
    if not has_data:
        ws.cell(row=4, column=1, value="(no data)").font = Font(italic=True, color="6B7280")
        return
    if c.chart_type == "sankey":
        links = (c.sankey or {}).get("links", [])
        nodes = {n["id"]: n.get("label", n["id"]) for n in (c.sankey or {}).get("nodes", [])}
        for j, h in enumerate(["Source", "Target", "Value", "Kind"], 1):
            cell = ws.cell(row=4, column=j, value=h)
            cell.fill, cell.font = HEAD_FILL, HEAD_FONT
        for i, l in enumerate(links, 5):
            ws.cell(row=i, column=1, value=nodes.get(l["source"], l["source"]))
            ws.cell(row=i, column=2, value=nodes.get(l["target"], l["target"]))
            ws.cell(row=i, column=3, value=l["value"]).number_format = "#,##0.0"
            ws.cell(row=i, column=4, value=l.get("kind"))
        img = XLImage(io.BytesIO(render_chart_png(c, width_in=8.0, dpi=110)))
        ws.add_image(img, "F4")
        for j, w in enumerate((34, 34, 14, 18), 1):
            ws.column_dimensions[get_column_letter(j)].width = w
        return
    series = c.series
    cats = [str(x) for x in series[0].x]
    ws.cell(row=4, column=1, value=c.x_label or "Category").font = Font(bold=True)
    for j, s in enumerate(series, 2):
        ws.cell(row=4, column=j, value=s.name).font = Font(bold=True)
    for i, x in enumerate(cats):
        ws.cell(row=5 + i, column=1, value=x)
        for j, s in enumerate(series, 2):
            v = s.y[i] if i < len(s.y) else None
            ws.cell(row=5 + i, column=j, value=None if v is None else float(v))
    n = len(cats)
    if c.chart_type == "line":
        ch: Any = LineChart()
    elif c.chart_type == "pie":
        ch = PieChart()
    else:
        ch = BarChart()
        ch.type = "bar" if c.chart_type == "hbar" else "col"
        if c.chart_type == "stacked_bar":
            ch.grouping, ch.overlap = "stacked", 100
    ch.title = c.title
    ch.height, ch.width = 9.0, 18.0
    data = Reference(ws, min_col=2, max_col=1 + (1 if c.chart_type == "pie" else len(series)), min_row=4, max_row=4 + n)
    refs = Reference(ws, min_col=1, min_row=5, max_row=4 + n)
    ch.add_data(data, titles_from_data=True)
    ch.set_categories(refs)
    if c.chart_type != "pie":
        ch.x_axis.title, ch.y_axis.title = c.x_label or None, c.y_label or None
        ch.x_axis.delete = ch.y_axis.delete = False
    ws.add_chart(ch, f"{get_column_letter(len(series) + 3)}4")
    ws.column_dimensions["A"].width = max(14, min(40, max((len(x) for x in cats), default=10) + 2))


def render_xlsx(spec: ReportSpec) -> bytes:
    """Render ``spec`` to an XLSX workbook (bytes)."""
    wb = Workbook()
    summ = wb.active
    summ.title = "Summary"
    used = {"summary"}
    wb.properties.title = spec.title
    wb.properties.creator = spec.generated_by or spec.org_name or "DISCOM Grid Intelligence Platform"
    wb.properties.subject = spec.subtitle or ""
    r = 1
    summ.cell(row=r, column=1, value=spec.org_name or "").font = Font(size=9, color="6B7280")
    summ.cell(row=r + 1, column=1, value=spec.title).font = Font(bold=True, size=16, color="1F3A5F")
    r += 2
    if spec.subtitle:
        summ.cell(row=r, column=1, value=spec.subtitle).font = Font(size=11)
        r += 1
    summ.cell(row=r, column=1, value=f"Generated {spec.generated_at}" + (f" by {spec.generated_by}" if spec.generated_by else "")).font = Font(size=9, color="6B7280")
    r += 1
    if spec.provenance:
        summ.cell(row=r, column=1, value=spec.provenance.line()).font = Font(italic=True, size=8, color="6B7280")
        r += 1
    if spec.disclaimer:
        summ.cell(row=r, column=1, value=spec.disclaimer).font = Font(size=8, color="92400E")
        r += 1
    r += 1
    if spec.filters:
        summ.cell(row=r, column=1, value="Filters / parameters").font = Font(bold=True, color="1F3A5F")
        r += 1
        for k, v in spec.filters.items():
            summ.cell(row=r, column=1, value=str(k)).font = Font(bold=True)
            summ.cell(row=r, column=2, value=str(v))
            r += 1
        r += 1
    contents: list[tuple[str, str, str]] = []
    for sec in spec.sections:
        t = getattr(sec, "type", "")
        if t == "kv":
            summ.cell(row=r, column=1, value=sec.title).font = Font(bold=True, size=12, color="1F3A5F")
            pl = _prov_text(spec, sec)
            if pl:
                summ.cell(row=r + 1, column=1, value=pl).font = Font(italic=True, size=8, color="6B7280")
            r += 2
            for k, v in sec.pairs():
                summ.cell(row=r, column=1, value=str(k)).font = Font(bold=True)
                val, nf = excel_value(v)
                c = summ.cell(row=r, column=2, value=val)
                if nf:
                    c.number_format = nf
                r += 1
            r += 1
        elif t == "text":
            summ.cell(row=r, column=1, value=sec.title).font = Font(bold=True, size=12, color="1F3A5F")
            r += 1
            for p in sec.paras():
                c = summ.cell(row=r, column=1, value=p.replace("**", ""))
                c.alignment = Alignment(wrap_text=True, vertical="top")
                summ.merge_cells(start_row=r, start_column=1, end_row=r, end_column=6)
                summ.row_dimensions[r].height = max(15, 15 * (len(p) // 110 + 1))
                r += 1
            r += 1
        elif t == "table":
            name = _sheet_name(sec.title, used)
            _write_table(wb.create_sheet(name), spec, sec)
            contents.append((sec.title, name, f"table, {len(sec.rows)} rows"))
        elif t == "chart":
            name = _sheet_name(sec.title, used)
            _write_chart(wb.create_sheet(name), spec, sec)
            contents.append((sec.title, name, f"chart ({sec.chart_type})"))
        elif t == "page_break":
            continue
        else:
            raise ValueError(f"unknown section type {t!r}")
    if contents:
        summ.cell(row=r, column=1, value="Contents").font = Font(bold=True, size=12, color="1F3A5F")
        r += 1
        for title, name, kind in contents:
            c = summ.cell(row=r, column=1, value=title)
            c.hyperlink = f"#'{name}'!A1"
            c.font = Font(color="0563C1", underline="single")
            summ.cell(row=r, column=2, value=f"{name} - {kind}")
            r += 1
    classes = spec.data_classes()
    if classes:
        r += 1
        summ.cell(row=r, column=1, value="Data classes in this report: " + ", ".join(classes)).font = Font(italic=True, size=8, color="6B7280")
    summ.column_dimensions["A"].width = 42
    summ.column_dimensions["B"].width = 60
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
