"""CSV renderers: a single stacked CSV (metadata + every table) or a ZIP with one CSV per table."""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import date, datetime
from typing import Any, Optional, Union

from .spec import ReportSpec, TableSection


def _cell(v: Any) -> Any:
    """Machine-friendly value: numbers raw, datetimes ISO-8601, None empty."""
    if v is None or (isinstance(v, float) and v != v):
        return ""
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, bool):
        return "true" if v else "false"
    return v


def _pick(spec: ReportSpec, table: Optional[Union[str, int]]) -> list[TableSection]:
    tabs = spec.tables()
    if table is None:
        return tabs
    if isinstance(table, int):
        return [tabs[table]]
    hit = [t for t in tabs if t.title == table]
    if not hit:
        raise KeyError(f"no table titled {table!r}")
    return hit


def render_csv(spec: ReportSpec, table: Optional[Union[str, int]] = None, *, bom: bool = False, metadata: bool = True) -> bytes:
    """CSV for one table (by index or title) or, when ``table`` is None, every table stacked with ``# `` comment lines.

    With a single selected table and ``metadata=False`` the output is a plain header + rows CSV.
    """
    tabs = _pick(spec, table)
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    if metadata:
        w.writerow([f"# {spec.title}"])
        if spec.subtitle:
            w.writerow([f"# {spec.subtitle}"])
        w.writerow([f"# generated: {spec.generated_at}" + (f" by {spec.generated_by}" if spec.generated_by else "")])
        for k, v in spec.filters.items():
            w.writerow([f"# filter {k}: {v}"])
        if spec.data_classes():
            w.writerow(["# data classes: " + ", ".join(spec.data_classes())])
    for i, t in enumerate(tabs):
        if metadata:
            if i or True:
                w.writerow([])
            w.writerow([f"# table: {t.title}"])
            p = spec.prov(t)
            if p:
                w.writerow([f"# {p.line()}"])
        cols = t.cols()
        w.writerow([c.title for c in cols])
        for row in t.matrix():
            w.writerow([_cell(v) for v in row])
        tot = t.totals_row()
        if tot is not None:
            w.writerow([_cell(v) for v in tot])
    data = buf.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if bom else data


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()[:60] or "table"


def render_csv_zip(spec: ReportSpec) -> bytes:
    """ZIP archive: one plain CSV per table + ``report.json`` (title, filters, provenance, file list)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        files = []
        used: set[str] = set()
        for i, t in enumerate(spec.tables()):
            base = _slug(t.title)
            name, k = f"{i + 1:02d}_{base}.csv", 2
            while name in used:
                name, k = f"{i + 1:02d}_{base}_{k}.csv", k + 1
            used.add(name)
            z.writestr(name, render_csv(spec, i, metadata=False))
            p = spec.prov(t)
            files.append({"file": name, "table": t.title, "rows": len(t.rows), "provenance": p.line() if p else None})
        z.writestr("report.json", json.dumps({"title": spec.title, "subtitle": spec.subtitle, "generated_at": spec.generated_at, "generated_by": spec.generated_by,
                                              "filters": {k: str(v) for k, v in spec.filters.items()}, "data_classes": spec.data_classes(), "files": files}, indent=2))
    return out.getvalue()
