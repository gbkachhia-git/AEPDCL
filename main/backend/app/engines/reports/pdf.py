"""PDF renderer (reportlab platypus + matplotlib chart images)."""
from __future__ import annotations

import io
import re
from pathlib import Path
from xml.sax.saxutils import escape

import matplotlib
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .charts import render_chart_png
from .spec import ReportSpec, TableSection, format_value

_FONTS_DONE = False
NAVY = colors.HexColor("#1f3a5f")
ZEBRA = colors.HexColor("#f3f6fa")
GRID = colors.HexColor("#c9d2de")
GRAY = colors.HexColor("#6b7280")
NUMERIC_FORMATS = ("int", "float", "pct", "frac_pct")


def _register_fonts() -> None:
    global _FONTS_DONE
    if _FONTS_DONE:
        return
    d = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    pdfmetrics.registerFont(TTFont("DejaVu", str(d / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(d / "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFont(TTFont("DejaVu-Oblique", str(d / "DejaVuSans-Oblique.ttf")))
    pdfmetrics.registerFont(TTFont("DejaVu-BoldOblique", str(d / "DejaVuSans-BoldOblique.ttf")))
    pdfmetrics.registerFontFamily("DejaVu", normal="DejaVu", bold="DejaVu-Bold", italic="DejaVu-Oblique", boldItalic="DejaVu-BoldOblique")
    _FONTS_DONE = True


def _styles() -> dict:
    base = getSampleStyleSheet()
    mk = lambda name, **kw: ParagraphStyle(name, parent=base["Normal"], fontName=kw.pop("fontName", "DejaVu"), **kw)
    return {
        "org": mk("org", fontSize=8, textColor=GRAY),
        "h1": mk("h1", fontSize=19, leading=23, fontName="DejaVu-Bold", textColor=NAVY, spaceAfter=2),
        "sub": mk("sub", fontSize=10.5, leading=14, textColor=colors.HexColor("#374151")),
        "meta": mk("meta", fontSize=8, leading=11, textColor=GRAY),
        "h2": mk("h2", fontSize=12.5, leading=16, fontName="DejaVu-Bold", textColor=NAVY, spaceBefore=10, spaceAfter=1),
        "prov": mk("prov", fontSize=7, leading=9, textColor=GRAY, fontName="DejaVu-Oblique", spaceAfter=4),
        "body": mk("body", fontSize=9, leading=12.5, spaceAfter=4),
        "cell": mk("cell", fontSize=7.5, leading=9.5),
        "cellr": mk("cellr", fontSize=7.5, leading=9.5, alignment=2),
        "cellc": mk("cellc", fontSize=7.5, leading=9.5, alignment=1),
        "head": mk("head", fontSize=7.5, leading=9.5, fontName="DejaVu-Bold", textColor=colors.white),
        "headr": mk("headr", fontSize=7.5, leading=9.5, fontName="DejaVu-Bold", textColor=colors.white, alignment=2),
        "note": mk("note", fontSize=7.5, leading=10, textColor=GRAY, fontName="DejaVu-Oblique"),
        "disc": mk("disc", fontSize=7.5, leading=10, textColor=colors.HexColor("#92400e")),
    }


def _md(text: str) -> str:
    """Escape XML and convert **bold** to <b>."""
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escape(str(text)))


class _Canvas(canvas.Canvas):
    def __init__(self, *a, spec: ReportSpec, **kw):
        super().__init__(*a, **kw)
        self._spec = spec
        self._saved: list[dict] = []

    def showPage(self) -> None:  # noqa: N802
        self._saved.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._saved)
        for st in self._saved:
            self.__dict__.update(st)
            self._decorate(total)
            super().showPage()
        super().save()

    def _decorate(self, total: int) -> None:
        w, h = self._pagesize
        s = self._spec
        self.setFont("DejaVu", 7)
        self.setFillColor(GRAY)
        self.drawString(15 * mm, h - 9 * mm, (s.org_name or "")[:80])
        self.drawRightString(w - 15 * mm, h - 9 * mm, s.title[:90])
        self.setStrokeColor(GRID)
        self.setLineWidth(0.4)
        self.line(15 * mm, h - 11 * mm, w - 15 * mm, h - 11 * mm)
        self.line(15 * mm, 15 * mm, w - 15 * mm, 15 * mm)
        by = f" by {s.generated_by}" if s.generated_by else ""
        self.drawString(15 * mm, 11.5 * mm, f"Generated {s.generated_at}{by}")
        self.drawRightString(w - 15 * mm, 11.5 * mm, f"Page {self._pageNumber} of {total}")
        classes = s.data_classes()
        self.drawString(15 * mm, 7.5 * mm, ("Data classes in this report: " + ", ".join(classes)) if classes else "Data class: not specified")


def _table(sec: TableSection, avail: float, st: dict, max_rows: int) -> list:
    cols = sec.cols()
    m = sec.matrix()
    notes = []
    if len(m) > max_rows:
        notes.append(Paragraph(f"Showing the first {max_rows:,} of {len(m):,} rows; the complete table is available in the XLSX / CSV export.", st["note"]))
        m = m[:max_rows]
    numeric = []
    for i, c in enumerate(cols):
        name = (c.format or "").partition(":")[0]
        vals = [r[i] for r in m if r[i] is not None]
        is_num = name in NUMERIC_FORMATS or (name == "" and vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals))
        numeric.append(is_num if c.align is None else c.align == "right")
    head = [Paragraph(escape(c.title), st["headr"] if numeric[i] else st["head"]) for i, c in enumerate(cols)]
    data = [head]
    for r in m:
        row = []
        for i, c in enumerate(cols):
            txt = format_value(r[i], c.format)
            row.append(Paragraph(escape(txt), st["cellr"] if numeric[i] else st["cell"]))
        data.append(row)
    tot = sec.totals_row()
    if tot is not None:
        data.append([Paragraph("<b>" + escape(format_value(v, c.format)) + "</b>", st["cellr"] if numeric[i] else st["cell"]) for i, (v, c) in enumerate(zip(tot, cols))])
    if len(data) == 1:
        data.append([Paragraph("(no rows)", st["note"])] + [""] * (len(cols) - 1))
    weights = []
    for i, c in enumerate(cols):
        if c.width:
            weights.append(float(c.width))
            continue
        longest = max([len(c.title)] + [len(format_value(r[i], c.format)) for r in m[:200]])
        # +padding and a 10 % allowance for the bold header font so short titles do not wrap mid-word
        weights.append(max(6.5, min(longest * 1.1 + 2.0, 38.0)))
    tw = sum(weights)
    widths = [avail * w / tw for w in weights]
    t = Table(data, colWidths=widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ZEBRA]), ("LINEBELOW", (0, 0), (-1, -1), 0.25, GRID), ("BOX", (0, 0), (-1, -1), 0.5, GRID),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 2.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
    ]
    if tot is not None:
        style.append(("LINEABOVE", (0, -1), (-1, -1), 1.0, NAVY))
    t.setStyle(TableStyle(style))
    return notes + [t]


def render_pdf(spec: ReportSpec) -> bytes:
    """Render ``spec`` to a PDF document (bytes)."""
    _register_fonts()
    st = _styles()
    wide = any(len(t.columns) > 7 for t in spec.tables())
    land = spec.orientation == "landscape" or (spec.orientation == "auto" and wide)
    page = landscape(A4) if land else A4
    margins = dict(leftMargin=15 * mm, rightMargin=15 * mm, topMargin=17 * mm, bottomMargin=20 * mm)
    avail = page[0] - 30 * mm
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=page, title=spec.title, author=spec.generated_by or spec.org_name or "", subject=spec.subtitle or "",
                            creator="DISCOM Grid Intelligence Platform - report engine", **margins)
    story: list = []
    if spec.org_name:
        story.append(Paragraph(escape(spec.org_name), st["org"]))
    story.append(Paragraph(escape(spec.title), st["h1"]))
    if spec.subtitle:
        story.append(Paragraph(escape(spec.subtitle), st["sub"]))
    meta = f"Generated {escape(spec.generated_at or '')}" + (f" by {escape(spec.generated_by)}" if spec.generated_by else "")
    story.append(Paragraph(meta, st["meta"]))
    if spec.provenance:
        story.append(Paragraph(escape(spec.provenance.line()), st["prov"]))
    if spec.filters:
        rows = [[Paragraph(f"<b>{escape(str(k))}</b>", st["cell"]), Paragraph(escape(str(v)), st["cell"])] for k, v in spec.filters.items()]
        ft = Table(rows, colWidths=[avail * 0.22, avail * 0.78])
        ft.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.4, GRID), ("LINEBELOW", (0, 0), (-1, -2), 0.25, GRID), ("BACKGROUND", (0, 0), (0, -1), ZEBRA), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        story += [Spacer(1, 4), Paragraph("Filters / parameters", st["h2"]), ft]
    if spec.disclaimer:
        story += [Spacer(1, 4), Paragraph(escape(spec.disclaimer), st["disc"])]

    for sec in spec.sections:
        t = getattr(sec, "type", "")
        if t == "page_break":
            story.append(PageBreak())
            continue
        head: list = [Paragraph(escape(sec.title), st["h2"])]
        p = spec.prov(sec)
        if p:
            head.append(Paragraph(escape(p.line()), st["prov"]))
        if getattr(sec, "description", None):
            head.append(Paragraph(escape(sec.description), st["body"]))
        if t == "kv":
            rows = [[Paragraph(f"<b>{escape(str(k))}</b>", st["cell"]), Paragraph(escape(format_value(v) if not isinstance(v, str) else v), st["cell"])] for k, v in sec.pairs()]
            kt = Table(rows or [["", ""]], colWidths=[avail * 0.32, avail * 0.68])
            kt.setStyle(TableStyle([("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, ZEBRA]), ("BOX", (0, 0), (-1, -1), 0.5, GRID), ("LINEBELOW", (0, 0), (-1, -1), 0.25, GRID),
                                    ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]))
            story.append(KeepTogether(head + [kt]))
        elif t == "table":
            story += head + _table(sec, avail, st, spec.max_pdf_rows)
        elif t == "chart":
            try:
                png = render_chart_png(sec, width_in=avail / 72.0)
                img = Image(io.BytesIO(png), width=avail, height=avail * sec.height_ratio)
                story.append(KeepTogether(head + [img]))
            except Exception as ex:  # a broken chart must not kill the whole report
                story += head + [Paragraph(f"Chart could not be rendered: {escape(str(ex))}", st["note"])]
        elif t == "text":
            story += head + [Paragraph(_md(x), st["body"]) for x in sec.paras()]
        else:
            raise ValueError(f"unknown section type {t!r}")
    if not story:
        story.append(Spacer(1, 1))
    doc.build(story, canvasmaker=lambda *a, **k: _Canvas(*a, spec=spec, **k))
    return buf.getvalue()
