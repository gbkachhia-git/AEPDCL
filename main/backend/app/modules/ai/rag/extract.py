"""Text extraction for KB / per-chat uploads: PDF, DOCX, XLSX, CSV, TXT, MD (and best-effort JSON)."""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass

from .text import Chunk, chunk_markdown, chunk_plain

ALLOWED_EXT = {".pdf", ".docx", ".xlsx", ".xlsm", ".csv", ".txt", ".md", ".markdown", ".json"}
MAX_BYTES = 12 * 1024 * 1024
MAX_SHEET_ROWS = 3000


class ExtractError(ValueError):
    pass


@dataclass
class Extracted:
    text: str
    chunks: list[Chunk]
    mime: str


def _ext(filename: str) -> str:
    m = re.search(r"(\.[A-Za-z0-9]+)$", filename or "")
    return m.group(1).lower() if m else ""


def _rows_to_chunks(sheet: str, header: list[str], rows: list[list], title: str | None) -> tuple[str, list[Chunk]]:
    lines = []
    for r in rows:
        cells = [f"{h}={v}" for h, v in zip(header, r) if v not in (None, "")]
        if cells:
            lines.append("; ".join(cells))
    text = f"Sheet: {sheet}\n" + "\n".join(lines)
    chunks = chunk_plain("\n\n".join(["\n".join(lines[i:i + 8]) for i in range(0, len(lines), 8)]), section=f"{title or ''} > {sheet}".strip(" >"), max_chars=900)
    return text, chunks


def extract(filename: str, data: bytes) -> Extracted:
    if len(data) > MAX_BYTES:
        raise ExtractError(f"file too large ({len(data) // 1024} KB > {MAX_BYTES // 1024} KB)")
    ext = _ext(filename)
    if ext not in ALLOWED_EXT:
        raise ExtractError(f"unsupported file type '{ext or '?'}' (allowed: {', '.join(sorted(ALLOWED_EXT))})")
    title = re.sub(r"\.[A-Za-z0-9]+$", "", filename or "document")
    if ext in (".txt", ".md", ".markdown"):
        text = data.decode("utf-8", errors="replace")
        return Extracted(text, chunk_markdown(text, title=title) if ext != ".txt" else chunk_plain(text), "text/markdown" if ext != ".txt" else "text/plain")
    if ext == ".json":
        try:
            text = json.dumps(json.loads(data.decode("utf-8", errors="replace")), indent=1)[:400_000]
        except ValueError as e:
            raise ExtractError(f"invalid JSON: {e}") from e
        return Extracted(text, chunk_plain(text), "application/json")
    if ext == ".csv":
        txt = data.decode("utf-8-sig", errors="replace")
        rd = list(csv.reader(io.StringIO(txt)))
        if not rd:
            raise ExtractError("empty CSV")
        text, chunks = _rows_to_chunks("csv", [h.strip() or f"col{i+1}" for i, h in enumerate(rd[0])], rd[1:MAX_SHEET_ROWS + 1], title)
        return Extracted(text, chunks, "text/csv")
    if ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:  # noqa: BLE001
            raise ExtractError(f"cannot read workbook: {e}") from e
        texts, chunks = [], []
        for ws in wb.worksheets:
            rows = [list(r) for r in ws.iter_rows(values_only=True, max_row=MAX_SHEET_ROWS + 1)]
            if not rows:
                continue
            hdr = [str(h) if h not in (None, "") else f"col{i+1}" for i, h in enumerate(rows[0])]
            t, c = _rows_to_chunks(ws.title, hdr, rows[1:], title)
            texts.append(t)
            chunks += c
        if not chunks:
            raise ExtractError("workbook has no data")
        return Extracted("\n\n".join(texts), chunks, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    if ext == ".docx":
        import docx

        try:
            d = docx.Document(io.BytesIO(data))
        except Exception as e:  # noqa: BLE001
            raise ExtractError(f"cannot read DOCX: {e}") from e
        md: list[str] = []
        for p in d.paragraphs:
            t = p.text.strip()
            if not t:
                md.append("")
                continue
            st = (p.style.name or "") if p.style is not None else ""
            if st.startswith("Heading"):
                lvl = int(re.sub(r"\D", "", st) or 1)
                md.append("#" * min(lvl, 4) + " " + t)
            elif st == "Title":
                md.append("# " + t)
            else:
                md.append(t)
        for tbl in d.tables:
            for row in tbl.rows:
                md.append(" | ".join(c.text.strip() for c in row.cells))
        text = "\n".join(md)
        if not text.strip():
            raise ExtractError("DOCX has no text")
        return Extracted(text, chunk_markdown(text, title=title), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    if ext == ".pdf":
        from pypdf import PdfReader

        try:
            rd = PdfReader(io.BytesIO(data))
            pages = [(i + 1, (p.extract_text() or "")) for i, p in enumerate(rd.pages)]
        except Exception as e:  # noqa: BLE001
            raise ExtractError(f"cannot read PDF: {e}") from e
        chunks: list[Chunk] = []
        for no, t in pages:
            if t.strip():
                chunks += chunk_plain(t, page=no)
        if not chunks:
            raise ExtractError("PDF has no extractable text (scanned images are not supported)")
        return Extracted("\n\n".join(f"[page {n}]\n{t}" for n, t in pages if t.strip()), chunks, "application/pdf")
    raise ExtractError("unsupported file type")


# -- simple parameter/assumption extraction from user-supplied documents (RFP: "assumptions, constraints and parameters") --
_PARAM = re.compile(
    r"(?P<name>[A-Za-z][A-Za-z /_-]{2,48}?)\s*(?:[:=]|\bof\b|\bat\b|\bis\b)\s*(?P<value>-?\d+(?:[.,]\d+)?)\s*(?P<unit>%|kvar|kva|kwh|mvar|mva|mwh|kv|mw|kw|hz|years?|yrs?|mm|km|a|v)?(?!\w)",
    re.I,
)


def extract_parameters(text: str, limit: int = 40) -> list[dict]:
    out, seen = [], set()
    for m in _PARAM.finditer(text):
        name = re.sub(r"\s+", " ", m.group("name")).strip(" -_/").lower()
        if len(name) < 3 or name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "value": float(m.group("value").replace(",", ".")), "unit": (m.group("unit") or "").lower() or None})
        if len(out) >= limit:
            break
    return out
