"""Report generation for agent runs: a structured content dict → PDF (ENGINES-B renderer) + Markdown, stored as run artefacts."""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel

from app.modules.agents.common import utc_iso
from app.modules.agents.models import AgentArtifact
from app.modules.agents.tools import ToolCtx, ToolError, ToolOut, tool
from app.models.base import utcnow


class ReportIn(BaseModel):
    kind: str = "incident"  # executive | incident | loss | outage | voltage
    title: str
    subtitle: Optional[str] = None
    content: dict[str, Any]


def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:,.3f}".rstrip("0").rstrip(".")
    return str(v)


def to_markdown(title: str, subtitle: Optional[str], content: dict[str, Any]) -> str:
    out = [f"# {title}"]
    if subtitle:
        out.append(f"_{subtitle}_")
    out.append(f"_Generated {utc_iso(utcnow())} by the DISCOM Grid Intelligence Platform agents. Recommended actions require human approval; nothing has been executed by the AI._\n")
    for p in content.get("summary_paragraphs", []):
        out.append(p + "\n")
    if content.get("kv"):
        out.append("## Key facts")
        out += [f"- **{k}:** {_fmt(v)}" for k, v in content["kv"].items()]
        out.append("")
    for t in content.get("tables", []):
        out.append(f"## {t['title']}")
        if t.get("data_class") or t.get("source"):
            out.append(f"_Data class: {t.get('data_class', '—')} · Source: {t.get('source', '—')}_")
        cols = t["columns"]
        out.append("| " + " | ".join(c[1] for c in cols) + " |")
        out.append("|" + "|".join("---" for _ in cols) + "|")
        for r in t["rows"]:
            out.append("| " + " | ".join(_fmt(r.get(c[0])) if isinstance(r, dict) else "" for c in cols) + " |")
        out.append("")
    if content.get("recommendations"):
        out.append("## Recommended corrective actions (pending human approval)")
        for i, r in enumerate(content["recommendations"], 1):
            ref = f" — proposal `{r['proposal_id']}`" if r.get("proposal_id") else ""
            out.append(f"{i}. **{r.get('title')}** ({r.get('severity', 'medium')}){ref}\n   {r.get('detail', '')}")
        out.append("")
    for n in content.get("notes", []):
        out.append(f"> {n}")
    return "\n".join(out)


def to_spec(kind: str, title: str, subtitle: Optional[str], content: dict[str, Any]):
    from app.engines.reports import Column, KVSection, Provenance, ReportSpec, TableSection, TextSection

    sections: list[Any] = []
    paras = content.get("summary_paragraphs") or []
    if paras:
        sections.append(TextSection("Summary", paras, Provenance("ai_inferred", "agent synthesis of measured/calculated results")))
    if content.get("kv"):
        sections.append(KVSection("Key facts", {k: _fmt(v) for k, v in content["kv"].items()}, Provenance("measured", "platform database")))
    for t in content.get("tables", []):
        cols = [Column(key=c[0], label=c[1], format=(c[2] if len(c) > 2 else None)) for c in t["columns"]]
        sections.append(TableSection(t["title"], cols, t["rows"], Provenance(t.get("data_class", "calculated"), t.get("source", "")), description=t.get("description")))
    recs = content.get("recommendations") or []
    if recs:
        rows = [{"n": i, "title": r.get("title"), "severity": r.get("severity"), "detail": r.get("detail"), "proposal": r.get("proposal_id") or "—"} for i, r in enumerate(recs, 1)]
        sections.append(TableSection("Recommended corrective actions (pending human approval)",
                                     [Column("n", "#"), Column("title", "Action"), Column("severity", "Severity"), Column("detail", "Basis / expected effect"), Column("proposal", "Proposal")],
                                     rows, Provenance("ai_inferred", "agents", note="No action is executed without an approved proposal")))
    if content.get("notes"):
        sections.append(TextSection("Notes and limitations", content["notes"], Provenance("ai_inferred", "agents")))
    return ReportSpec(title=title, subtitle=subtitle, sections=sections, generated_by="AI agents (human approval required for any action)",
                      filters=content.get("filters") or {}, disclaimer="Figures are labelled by data class. Forecast and AI-inferred values are decision support, not validated measurements.")


@tool("report.build", kind="analyse", permission="reports:generate", input_model=ReportIn, timeout_s=90,
      description="Build a PDF and Markdown report from structured findings and attach both to the run as artefacts.")
def report_build(ctx: ToolCtx, a: ReportIn) -> ToolOut:
    from app.engines.reports import render

    if not ctx.run_id:
        raise ToolError("report.build needs a run to attach artefacts to")
    md = to_markdown(a.title, a.subtitle, a.content)
    arts = []
    try:
        pdf = render(to_spec(a.kind, a.title, a.subtitle, a.content), "pdf")
        arts.append(AgentArtifact(run_id=ctx.run_id, name=pdf.filename, mime=pdf.media_type, size=len(pdf.content), content=pdf.content))
    except Exception as e:  # noqa: BLE001 — a PDF failure must not lose the markdown report
        md += f"\n\n> PDF rendering failed: {e}"
    base = (arts[0].name.rsplit(".", 1)[0] if arts else a.kind + "_report")
    arts.append(AgentArtifact(run_id=ctx.run_id, name=f"{base}.md", mime="text/markdown; charset=utf-8", size=len(md.encode()), content=md.encode()))
    for x in arts:
        ctx.db.add(x)
    ctx.db.flush()
    out = {"artifacts": [{"id": x.id, "name": x.name, "mime": x.mime, "size": x.size} for x in arts], "markdown": md[:6000]}
    return ToolOut(out, f"report '{a.title}' built: {', '.join(x.name for x in arts)}", data_class="ai_inferred", confidence=None, evidence={"artifacts": [x.name for x in arts]})
