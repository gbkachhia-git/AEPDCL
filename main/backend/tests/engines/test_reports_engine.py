import csv
import io
import json
import pathlib
import sys
import zipfile
from datetime import datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

from app.engines.losses import EnergyNode, analyze_energy_balance, build_sankey, rank_hotspots
from app.engines.reports import (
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
    render,
    render_csv,
    render_csv_zip,
    render_pdf,
    render_xlsx,
)

MEAS = Provenance("measured", "SCADA/RMS via simulator", "2026-11-11T14:30:00Z")
CALC = Provenance("calculated", "pandapower AC load flow", "2026-11-11T14:31:00Z", "NR algorithm, tol 1e-8")


def sankey_data():
    dts = [EnergyNode(f"DT-{i}", "dt", 24_000.0, billed_kwh=20_000.0, technical_loss_kwh=1_000.0) for i in range(1, 5)]
    root = EnergyNode("FDR-1", "feeder", 100_000.0, technical_loss_kwh=3_800.0, children=dts)
    a = analyze_energy_balance(root)
    return build_sankey(root, a), a


def make_spec(n_rows=30, extra_cols=0, **kw):
    cols = [Column("feeder_id", "Feeder"), Column("name", "Name"), Column("loading_pct", "Loading", "pct:1"), Column("energy_kwh", "Energy (kWh)", "int"),
            Column("v_pu", "Voltage (pu)", "float:3"), Column("ts", "Last reading", "datetime")]
    cols += [Column(f"x{i}", f"Extra {i}", "float:1") for i in range(extra_cols)]
    rows = []
    for i in range(n_rows):
        r = {"feeder_id": f"FDR-SS01-{i + 1:02d}", "name": f"Feeder {i + 1} - Ω load ≥ 80% ₹ cost², long description that has to wrap onto several lines in the PDF table cell",
             "loading_pct": 50 + i * 1.25, "energy_kwh": 12345 + i * 1000, "v_pu": 0.987 + i * 0.001, "ts": f"2026-11-11T14:{i % 60:02d}:00Z"}
        r.update({f"x{k}": i * 1.5 + k for k in range(extra_cols)})
        rows.append(r)
    sk, _ = sankey_data()
    spec = ReportSpec(
        title="Feeder Performance Report", subtitle="Zone 1 - last 24 hours", generated_by="operator1",
        filters={"Zone": "Z1", "Range": "24h", "Voltage level": "11 kV"}, provenance=MEAS,
        sections=[
            KVSection("Grid summary", {"Total demand (MW)": 41.7, "Feeders": 50, "Peak time": "2026-11-11T20:15:00Z"}),
            TableSection("Feeder loading", cols, rows, totals={"feeder_id": "Total", "energy_kwh": "sum"}),
            ChartSection("Demand profile", "line", [Series("MW", [f"2026-11-11T{h:02d}:00:00Z" for h in range(24)], [30 + h % 12 for h in range(24)])], "Time", "MW"),
            ChartSection("Loading by feeder", "bar", [Series("Loading %", ["FDR-1", "FDR-2", "FDR-3"], [55, 91, 78]), Series("Limit %", ["FDR-1", "FDR-2", "FDR-3"], [80, 80, 80])], "Feeder", "%"),
            ChartSection("Source mix", "pie", [Series("MWh", ["Grid", "Solar", "BESS"], [880, 90, 30])], provenance=CALC),
            ChartSection("Energy balance", "sankey", sankey=sk, provenance=CALC, height_ratio=0.6),
            TextSection("Notes", ["Loading above **80 %** is a warning.", "Symbols: Ω, ≥, ₹, ²."], provenance=CALC),
            PageBreak(),
            TableSection("Hotspots", ["id", "loss_pct"], [["FDR-1", 20.0], ["FDR-2", 12.5]], provenance=CALC),
        ], **kw)
    return spec


# ------------------------------------------------------------------ format helpers
def test_format_value_and_excel_value():
    assert format_value(1234567, "int") == "1,234,567"
    assert format_value(0.98765, "float:3") == "0.988"
    assert format_value(87.456, "pct:1") == "87.5%"
    assert format_value(0.1234, "frac_pct:1") == "12.3%"
    assert format_value("2026-11-11T14:30:00Z", "datetime") == "2026-11-11 14:30"
    assert format_value("2026-11-11T14:30:00Z", "date") == "2026-11-11"
    assert format_value(True) == "Yes" and format_value(None) == "" and format_value(float("nan")) == ""
    assert format_value(3) == "3" and format_value(3.14159) == "3.14" and format_value("abc") == "abc"
    assert excel_value(12.3, "pct:1") == (12.3, '0.0"%"')
    assert excel_value(0.5, "frac_pct:0") == (0.5, "0%")
    assert excel_value(1500, "int") == (1500, "#,##0")
    v, nf = excel_value("2026-11-11T14:30:00Z", "datetime")
    assert isinstance(v, datetime) and v.tzinfo is None and nf == "yyyy-mm-dd hh:mm"
    assert excel_value(None) == (None, None)


# ------------------------------------------------------------------ PDF
def test_pdf_roundtrip_text_images_footer_and_metadata():
    spec = make_spec(n_rows=40)
    pdf = render_pdf(spec)
    assert pdf[:5] == b"%PDF-"
    r = PdfReader(io.BytesIO(pdf))
    assert len(r.pages) >= 3
    assert r.metadata.title == "Feeder Performance Report"
    texts = [p.extract_text() for p in r.pages]
    all_text = "\n".join(texts)
    for needle in ["Feeder Performance Report", "Zone 1 - last 24 hours", "Filters / parameters", "Voltage level", "Grid summary", "Total demand (MW)", "41.7",
                   "Feeder loading", "FDR-SS01-01", "FDR-SS01-40", "50.0%", "12,345", "0.987", "2026-11-11 14:00", "Total", "Demand profile", "Notes", "Hotspots",
                   "Data class: measured", "Source: SCADA/RMS via simulator", "Data class: calculated", "NR algorithm", "operator1", "Ω", "≥", "₹", "²"]:
        assert needle in all_text, needle
    for i, t in enumerate(texts, 1):
        assert f"Page {i} of {len(r.pages)}" in t, i
    assert "Data classes in this report: measured, calculated" in all_text
    # 4 charts rendered as images (line, bar, pie, sankey)
    assert sum(len(p.images) for p in r.pages) == 4
    # total row sums the energy column: sum(12345 + i*1000, i<40) = 40*12345 + 1000*780
    assert f"{40 * 12345 + 1000 * 780:,}" in all_text
    # header repeats on continuation pages of the long table
    assert sum("Last reading" in t for t in texts) >= 2
    # the explicit page break puts "Hotspots" alone on a fresh page
    assert "Hotspots" in texts[-1] and "Feeder loading" not in texts[-1]


def test_pdf_wide_table_goes_landscape_and_portrait_otherwise():
    wide = PdfReader(io.BytesIO(render_pdf(make_spec(n_rows=5, extra_cols=4))))
    w, h = float(wide.pages[0].mediabox.width), float(wide.pages[0].mediabox.height)
    assert w > h
    narrow = PdfReader(io.BytesIO(render_pdf(make_spec(n_rows=5))))
    assert float(narrow.pages[0].mediabox.width) < float(narrow.pages[0].mediabox.height)
    forced = PdfReader(io.BytesIO(render_pdf(make_spec(n_rows=5, orientation="landscape"))))
    assert float(forced.pages[0].mediabox.width) > float(forced.pages[0].mediabox.height)


def test_pdf_truncation_note_empty_table_and_minimal_report():
    spec = make_spec(n_rows=50, max_pdf_rows=10)
    text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(render_pdf(spec))).pages)
    assert "Showing the first 10 of 50 rows" in text and "FDR-SS01-11" not in text
    spec2 = ReportSpec("Empty", sections=[TableSection("No data", ["a", "b"], [])])
    t = PdfReader(io.BytesIO(render_pdf(spec2))).pages[0].extract_text()
    assert "(no rows)" in t
    assert PdfReader(io.BytesIO(render_pdf(ReportSpec("Only title")))).pages[0].extract_text().count("Only title") >= 1


def test_pdf_text_is_escaped_and_bad_chart_does_not_kill_report():
    spec = ReportSpec("Esc <b>&", sections=[TextSection("A & B <tag>", ["1 < 2 & 3 > 2 **bold**"]),
                                            ChartSection("Broken", "line", [])])
    pdf = render_pdf(spec)
    t = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert "1 < 2 & 3 > 2" in t and "A & B <tag>" in t and "Chart could not be rendered" in t


# ------------------------------------------------------------------ XLSX
def test_xlsx_roundtrip_sheets_formats_charts():
    spec = make_spec(n_rows=12)
    wb = load_workbook(io.BytesIO(render_xlsx(spec)))
    assert wb.sheetnames[0] == "Summary"
    assert {"Feeder loading", "Demand profile", "Loading by feeder", "Source mix", "Energy balance", "Hotspots"} <= set(wb.sheetnames)
    assert wb.properties.title == "Feeder Performance Report"
    s = wb["Summary"]
    cells = {str(c.value) for row in s.iter_rows() for c in row if c.value is not None}
    assert {"Feeder Performance Report", "Zone 1 - last 24 hours", "Zone", "Z1", "Voltage level", "Total demand (MW)", "Contents", "Grid summary"} <= cells
    assert any("Data class: measured" in c for c in cells) and any("Data classes in this report" in c for c in cells)
    links = [c.hyperlink.location or c.hyperlink.ref for row in s.iter_rows() for c in row if c.hyperlink]
    assert len(links) >= 6
    t = wb["Feeder loading"]
    assert t["A1"].value == "Feeder loading" and "Data class: measured" in t["A2"].value
    hdr = [c.value for c in t[4]][:6]
    assert hdr == ["Feeder", "Name", "Loading", "Energy (kWh)", "Voltage (pu)", "Last reading"]
    assert t["A5"].value == "FDR-SS01-01"
    assert t["C5"].value == 50 and t["C5"].number_format == '0.0"%"'
    assert t["D5"].value == 12345 and t["D5"].number_format == "#,##0"
    assert t["E5"].number_format == "#,##0.000"
    assert isinstance(t["F5"].value, datetime) and t["F5"].number_format == "yyyy-mm-dd hh:mm"
    assert t.freeze_panes == "A5"
    assert t.auto_filter.ref == "A4:F16"
    assert t["A17"].value == "Total" and t["D17"].value == sum(12345 + i * 1000 for i in range(12)) and t["A17"].font.bold
    assert t.max_row == 17
    kinds = {n: [type(c).__name__ for c in wb[n]._charts] for n in ("Demand profile", "Loading by feeder", "Source mix")}
    assert kinds == {"Demand profile": ["LineChart"], "Loading by feeder": ["BarChart"], "Source mix": ["PieChart"]}
    sk, _ = sankey_data()
    sheet = wb["Energy balance"]
    assert len(sheet._images) == 1
    assert sum(1 for r in range(5, 200) if sheet.cell(row=r, column=1).value) == len(sk["links"])


def test_xlsx_sheet_name_rules_and_stacked_hbar():
    long = "A" * 40
    spec = ReportSpec("t", sections=[TableSection(long, ["a"], [[1]]), TableSection(long, ["a"], [[2]]), TableSection("Bad/Name:[x]?*", ["a"], [[3]]),
                                     ChartSection("Stack", "stacked_bar", [Series("a", ["x", "y"], [1, 2]), Series("b", ["x", "y"], [3, 4])]),
                                     ChartSection("Hbar", "hbar", [Series("a", ["x", "y"], [1, 2])])])
    wb = load_workbook(io.BytesIO(render_xlsx(spec)))
    names = wb.sheetnames
    assert all(len(n) <= 31 for n in names) and len({n.lower() for n in names}) == len(names)
    assert not any(ch in n for n in names for ch in "[]:*?/\\")
    assert wb["Stack"]._charts[0].grouping == "stacked"
    assert wb["Hbar"]._charts[0].type == "bar"


def test_xlsx_empty_chart_does_not_crash():
    spec = ReportSpec("t", sections=[ChartSection("Empty line", "line", []), ChartSection("Empty sankey", "sankey", sankey={"nodes": [], "links": []}),
                                     TableSection("T", ["a"], [[1]])])
    wb = load_workbook(io.BytesIO(render_xlsx(spec)))
    assert wb["Empty line"]["A4"].value == "(no data)" and wb["Empty sankey"]["A4"].value == "(no data)"
    assert wb["T"]["A5"].value == 1


# ------------------------------------------------------------------ CSV
def test_csv_stacked_roundtrip_with_quoting_and_unicode():
    spec = ReportSpec("CSV test", subtitle="sub", filters={"Zone": "Z1"}, provenance=MEAS, sections=[
        TableSection("T1", [Column("id", "ID"), Column("note", "Note"), Column("v", "Value", "float:2"), Column("ts", "When", "datetime")],
                     [["A,1", 'He said "hi"\nnew line', 1.5, "2026-11-11T14:30:00Z"], ["B", "Ω ≥ ₹", None, datetime(2026, 1, 2, 3, 4)]], totals={"id": "Total", "v": "sum"}),
        TableSection("T2", ["x"], [[1], [2]], provenance=CALC)])
    raw = render_csv(spec)
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8"))))
    assert rows[0] == ["# CSV test"] and ["# filter Zone: Z1"] in rows
    i = rows.index(["# table: T1"])
    assert rows[i + 2] == ["ID", "Note", "Value", "When"]
    assert rows[i + 3] == ["A,1", 'He said "hi"\nnew line', "1.5", "2026-11-11T14:30:00Z"]
    assert rows[i + 4] == ["B", "Ω ≥ ₹", "", "2026-01-02T03:04:00"]
    assert rows[i + 5] == ["Total", "", "1.5", ""]
    assert ["# table: T2"] in rows
    only = render_csv(spec, "T2", metadata=False)
    assert list(csv.reader(io.StringIO(only.decode()))) == [["x"], ["1"], ["2"]]
    assert render_csv(spec, 1, metadata=False) == only
    assert render_csv(spec, bom=True)[:3] == b"\xef\xbb\xbf"
    with pytest.raises(KeyError):
        render_csv(spec, "nope")


def test_csv_zip_contains_one_file_per_table_and_manifest():
    z = zipfile.ZipFile(io.BytesIO(render_csv_zip(make_spec(n_rows=6))))
    names = z.namelist()
    assert names == ["01_feeder_loading.csv", "02_hotspots.csv", "report.json"]
    rows = list(csv.reader(io.StringIO(z.read("01_feeder_loading.csv").decode())))
    assert rows[0][:2] == ["Feeder", "Name"] and len(rows) == 1 + 6 + 1  # header + rows + totals
    man = json.loads(z.read("report.json"))
    assert man["title"] == "Feeder Performance Report" and man["files"][0]["rows"] == 6 and "measured" in man["data_classes"]


# ------------------------------------------------------------------ dispatcher / dict spec / integration
def test_render_dispatch_from_dict_and_errors():
    spec = make_spec(n_rows=4)
    d = {"title": "Dict report", "provenance": {"data_class": "simulator", "source": "SIM"},
         "sections": [{"type": "kv", "title": "K", "items": {"a": 1}},
                      {"type": "table", "title": "T", "columns": [{"key": "a", "label": "A", "format": "int"}], "rows": [{"a": 1000}], "provenance": {"data_class": "calculated"}},
                      {"type": "chart", "title": "C", "chart_type": "bar", "series": [{"name": "s", "x": ["p", "q"], "y": [1, 2]}]},
                      {"type": "text", "title": "X", "paragraphs": "hello"}, {"type": "page_break"}]}
    for fmt, magic in (("pdf", b"%PDF"), ("xlsx", b"PK"), ("csv", b"#"), ("zip", b"PK")):
        out = render(d, fmt)
        assert out.content[:len(magic)] == magic, fmt
        assert out.filename.startswith("dict_report_") and out.filename.endswith("." + fmt)
        assert out.media_type
    assert render(spec, ".PDF").media_type == "application/pdf"
    with pytest.raises(ValueError):
        render(spec, "docx")
    with pytest.raises(ValueError):
        ReportSpec.from_dict({"title": "x", "sections": [{"type": "hologram"}]})


def test_integration_losses_hotspots_into_pdf_and_xlsx():
    sk, a = sankey_data()
    hs = rank_hotspots(a, level="dt", top_n=4)
    assert hs
    spec = ReportSpec("Power Loss Report", provenance=CALC, sections=[
        TableSection("Loss hotspots", [Column("rank", "#"), Column("id", "Asset"), Column("loss_pct", "Loss", "pct:1"), Column("severity", "Severity"), Column("evidence", "Evidence", width=40)], hs),
        ChartSection("Energy balance", "sankey", sankey=sk, height_ratio=0.55)])
    pdf = PdfReader(io.BytesIO(render_pdf(spec)))
    txt = "\n".join(p.extract_text() for p in pdf.pages)
    assert "Loss hotspots" in txt and "DT-1" in txt and "critical" in txt and sum(len(p.images) for p in pdf.pages) == 1
    wb = load_workbook(io.BytesIO(render_xlsx(spec)))
    assert wb["Loss hotspots"]["B5"].value == hs[0]["id"] and wb["Loss hotspots"]["C5"].number_format == '0.0"%"'
