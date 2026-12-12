"""Generic report specification shared by the PDF / XLSX / CSV renderers.

A report is a title block plus an ordered list of sections:
  KVSection      key/value facts                       (``items`` = dict or list of (label, value))
  TableSection   columns + rows                        (rows are lists or dicts keyed by column key)
  ChartSection   line | bar | hbar | stacked_bar | pie | sankey
  TextSection    paragraphs (supports a simple ``**bold**`` marker)
  PageBreak
Every section can carry a :class:`Provenance` (``data_class`` in measured | calculated | forecast | ai_inferred |
simulator, source, as_of, note).  Renderers print it under the section title and summarise all data classes of the report
in the page footer, so exported documents always say what kind of numbers they contain.

Column ``format`` mini-language:  text (default) | int | float[:N] | pct[:N] (value already in percent points) |
frac_pct[:N] (fraction, shown x100) | datetime | date | bool.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Optional, Union

DATA_CLASSES = ("measured", "calculated", "forecast", "ai_inferred", "simulator")


@dataclass
class Provenance:
    data_class: str = "calculated"
    source: str = ""
    as_of: Optional[str] = None
    note: Optional[str] = None

    def line(self) -> str:
        parts = [f"Data class: {self.data_class}"]
        if self.source:
            parts.append(f"Source: {self.source}")
        if self.as_of:
            parts.append(f"As of: {self.as_of}")
        if self.note:
            parts.append(self.note)
        return " | ".join(parts)


@dataclass
class Column:
    key: str
    label: Optional[str] = None
    format: Optional[str] = None
    align: Optional[str] = None      # left | right | center
    width: Optional[float] = None    # relative weight

    @property
    def title(self) -> str:
        return self.label if self.label is not None else self.key


@dataclass
class Series:
    name: str
    x: list
    y: list


@dataclass
class KVSection:
    title: str
    items: Union[dict, list]
    provenance: Optional[Provenance] = None
    type: str = "kv"

    def pairs(self) -> list[tuple[str, Any]]:
        return list(self.items.items()) if isinstance(self.items, dict) else [(k, v) for k, v in self.items]


@dataclass
class TableSection:
    title: str
    columns: list
    rows: list
    provenance: Optional[Provenance] = None
    description: Optional[str] = None
    totals: Optional[dict] = None          # {column key: value or "sum"} rendered as a bold last row
    type: str = "table"

    def cols(self) -> list[Column]:
        return [c if isinstance(c, Column) else Column(key=str(c)) for c in self.columns]

    def matrix(self) -> list[list]:
        cols = self.cols()
        out = []
        for r in self.rows:
            if isinstance(r, dict):
                out.append([r.get(c.key) for c in cols])
            else:
                out.append(list(r) + [None] * (len(cols) - len(r)))
        return out

    def totals_row(self) -> Optional[list]:
        if not self.totals:
            return None
        cols = self.cols()
        m = self.matrix()
        row: list = []
        for i, c in enumerate(cols):
            t = self.totals.get(c.key)
            if t == "sum":
                vals = [r[i] for r in m if isinstance(r[i], (int, float)) and not isinstance(r[i], bool)]
                row.append(sum(vals) if vals else None)
            else:
                row.append(t)
        return row


@dataclass
class ChartSection:
    title: str
    chart_type: str                         # line | bar | hbar | stacked_bar | pie | sankey
    series: list = field(default_factory=list)
    x_label: str = ""
    y_label: str = ""
    sankey: Optional[dict] = None           # {"nodes":[{"id","label"}], "links":[{"source","target","value"}]}
    provenance: Optional[Provenance] = None
    description: Optional[str] = None
    height_ratio: float = 0.5               # chart height / width in PDF
    type: str = "chart"


@dataclass
class TextSection:
    title: str
    paragraphs: Union[str, list] = field(default_factory=list)
    provenance: Optional[Provenance] = None
    type: str = "text"

    def paras(self) -> list[str]:
        return [self.paragraphs] if isinstance(self.paragraphs, str) else list(self.paragraphs)


@dataclass
class PageBreak:
    type: str = "page_break"


@dataclass
class ReportSpec:
    title: str
    sections: list = field(default_factory=list)
    subtitle: Optional[str] = None
    generated_at: Optional[str] = None
    generated_by: Optional[str] = None
    org_name: Optional[str] = "DISCOM Grid Intelligence Platform"
    filters: dict = field(default_factory=dict)
    provenance: Optional[Provenance] = None      # default for sections without their own
    orientation: str = "auto"                    # auto | portrait | landscape
    disclaimer: Optional[str] = None
    max_pdf_rows: int = 1500                     # PDF tables are truncated beyond this (full data in XLSX/CSV)

    def __post_init__(self) -> None:
        if not self.generated_at:
            self.generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def prov(self, s: Any) -> Optional[Provenance]:
        return getattr(s, "provenance", None) or self.provenance

    def data_classes(self) -> list[str]:
        out: list[str] = []
        for p in [self.provenance] + [getattr(s, "provenance", None) for s in self.sections]:
            if p and p.data_class not in out:
                out.append(p.data_class)
        return out

    def tables(self) -> list[TableSection]:
        return [s for s in self.sections if getattr(s, "type", "") == "table"]

    @classmethod
    def from_dict(cls, d: dict) -> "ReportSpec":
        def prov(x):
            return Provenance(**x) if isinstance(x, dict) else x

        secs = []
        for s in d.get("sections", []):
            t = s.get("type")
            s = dict(s)
            if "provenance" in s:
                s["provenance"] = prov(s["provenance"])
            if t == "kv":
                secs.append(KVSection(**s))
            elif t == "table":
                s["columns"] = [Column(**c) if isinstance(c, dict) else c for c in s["columns"]]
                secs.append(TableSection(**s))
            elif t == "chart":
                s["series"] = [Series(**x) if isinstance(x, dict) else x for x in s.get("series", [])]
                secs.append(ChartSection(**s))
            elif t == "text":
                secs.append(TextSection(**s))
            elif t == "page_break":
                secs.append(PageBreak())
            else:
                raise ValueError(f"unknown section type {t!r}")
        rest = {k: v for k, v in d.items() if k != "sections"}
        if "provenance" in rest:
            rest["provenance"] = prov(rest["provenance"])
        return cls(sections=secs, **rest)


# ------------------------------------------------------------------ value formatting
def _parse_dt(v: Any) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _split(fmt: Optional[str]) -> tuple[str, int]:
    if not fmt:
        return "auto", 2
    name, _, n = fmt.partition(":")
    return name, int(n) if n else (1 if name in ("pct", "frac_pct") else 2)


def format_value(v: Any, fmt: Optional[str] = None) -> str:
    """Human display string used by the PDF renderer."""
    if v is None or (isinstance(v, float) and v != v):
        return ""
    name, n = _split(fmt)
    if isinstance(v, bool) or name == "bool":
        return "Yes" if v else "No"
    if name in ("datetime", "date"):
        dt = _parse_dt(v)
        if dt is None:
            return str(v)
        return dt.strftime("%Y-%m-%d %H:%M" if name == "datetime" else "%Y-%m-%d")
    if isinstance(v, (int, float)):
        if name == "int":
            return f"{v:,.0f}"
        if name == "float":
            return f"{v:,.{n}f}"
        if name == "pct":
            return f"{v:.{n}f}%"
        if name == "frac_pct":
            return f"{v * 100:.{n}f}%"
        if name == "auto":
            return f"{v:,.2f}" if isinstance(v, float) else str(v)
    return str(v)


def excel_value(v: Any, fmt: Optional[str] = None) -> tuple[Any, Optional[str]]:
    """(python value, Excel number format) - numbers stay numeric, dates become datetimes."""
    if v is None or (isinstance(v, float) and v != v):
        return None, None
    name, n = _split(fmt)
    if isinstance(v, bool):
        return ("Yes" if v else "No"), None
    if name in ("datetime", "date") or (name == "auto" and isinstance(v, (datetime, date))):
        dt = _parse_dt(v)
        if dt is not None:
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt, ("yyyy-mm-dd hh:mm" if name != "date" else "yyyy-mm-dd")
    if isinstance(v, (int, float)):
        if name == "int":
            return v, "#,##0"
        if name == "float":
            return v, "#,##0" + ("." + "0" * n if n else "")
        if name == "pct":
            return v, "0" + ("." + "0" * n if n else "") + '"%"'
        if name == "frac_pct":
            return v, "0" + ("." + "0" * n if n else "") + "%"
        return v, ("#,##0.00" if isinstance(v, float) else "0")
    return str(v), None
