"""Report engine: one ``ReportSpec`` -> PDF / XLSX / CSV (see ``spec`` for the model)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Union

from .charts import render_chart_png  # noqa: F401
from .csvout import render_csv, render_csv_zip  # noqa: F401
from .pdf import render_pdf  # noqa: F401
from .spec import (  # noqa: F401
    DATA_CLASSES,
    ChartSection,
    Column,
    KVSection,
    PageBreak,
    Provenance,
    ReportSpec,
    Series,
    TableSection,
    TextSection,
    excel_value,
    format_value,
)
from .xlsx import render_xlsx  # noqa: F401

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv; charset=utf-8",
    "zip": "application/zip",
}


@dataclass
class RenderedReport:
    filename: str
    media_type: str
    content: bytes


def render(spec: Union[ReportSpec, dict], fmt: str) -> RenderedReport:
    """Render to ``pdf`` | ``xlsx`` | ``csv`` | ``zip`` (one CSV per table). Returns filename, media type and bytes."""
    if isinstance(spec, dict):
        spec = ReportSpec.from_dict(spec)
    fmt = fmt.lower().lstrip(".")
    if fmt not in MEDIA_TYPES:
        raise ValueError(f"unsupported format {fmt!r}; choose one of {sorted(MEDIA_TYPES)}")
    slug = re.sub(r"[^A-Za-z0-9]+", "_", spec.title).strip("_").lower()[:60] or "report"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    content = {"pdf": render_pdf, "xlsx": render_xlsx, "csv": render_csv, "zip": render_csv_zip}[fmt](spec)
    return RenderedReport(filename=f"{slug}_{stamp}.{fmt}", media_type=MEDIA_TYPES[fmt], content=content)


__all__ = [
    "ChartSection", "Column", "DATA_CLASSES", "KVSection", "MEDIA_TYPES", "PageBreak", "Provenance", "RenderedReport", "ReportSpec", "Series",
    "TableSection", "TextSection", "excel_value", "format_value", "render", "render_chart_png", "render_csv", "render_csv_zip", "render_pdf", "render_xlsx",
]
