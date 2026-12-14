# Screenshots (captured from the running local stack on 2026-11-12)

Taken from the production builds served by `scripts/run_local_stack.py` (main UI `:3000`, simulator portal `:3001`) against the live simulator, at a 1366×850 emulated viewport. Data is simulator-generated and synthetic.
Only six clean captures were obtained: the embedded browser pane resized between calls, so many captures came out cropped or timed out; those were discarded and the other pages were verified structurally instead (see `docs/status/QA-UI.md`).

| File | App / page / theme | What it shows |
|---|---|---|
| `main-dashboard-operational-light.jpg` | Main · Dashboard (Operational view) · light | Infrastructure strip (10 substations, 50 feeders, 200 DTs, 2 000 consumers/meters, 12 DER, 178 MVA), live KPIs (79 MW demand, 49.99 Hz, 1.002 pu), attention cards with drill-down arrows |
| `main-dashboard-executive-dark.jpg` | Main · Dashboard (Executive view, viewer role) · dark | Daily demand/generation curve (≈40 MW night trough → 86.8 MW peak), energy 1 652 MWh, network losses 4.99 %, available transformer capacity 92.8 MVA, role-limited navigation |
| `main-gis-light.jpg` | Main · GIS map · light | Leaflet map (captured before the 2026-12-13 Pune re-base: Ahmedabad/Gandhinagar), 15-layer panel with live counts (Consumers now 2 000), colour legend, clustered markers with worst-status colouring, live "Warning" chip |
| `main-rms-light.jpg` | Main · RMS Monitoring · light | Live per-feeder table: voltage pu / kV, current, P, Q, S, status chips, asset-type tabs, refresh selector, status filters |
| `main-alerts-dark.jpg` | Main · Alerts & Events · dark | Severity KPIs, unacknowledged/escalated counts, live alert table with categories, states and values vs limits |
| `sim-dashboard-light.jpg` | Simulator portal · Dashboard · light | 10 substations / 50 feeders / 230 transformers / 2 000 meters, live demand & generation, connected-main-app status, MQTT publishing counters, synthetic-data disclaimer |

## MSEDCL-style hierarchy in the main app (captured 2026-12-13, stack rebuilt from empty databases)
Production build of the main UI (`:3000`) against the regenerated simulator (Pune default, DISCOM → Region → Zone → Circle → Division → Sub-division → Substation), 1366×850 emulated viewport, light theme, `sysadmin` demo login. See `docs/status/HIERARCHY-MAIN.md`.

| File | What it shows |
|---|---|
| `main-msedcl-assets-hierarchy.jpg` | Assets → Hierarchy tab: MSEDCL (synthetic demo) → **Pune Region** → Pune Zone → Rastapeth Urban Circle → divisions, with a level chip and rolled-up counts (10 SS · 50 fdr · 200 DT at the root/region) per node |
| `main-msedcl-gis-pune.jpg` | GIS map centred on Pune / Pimpri-Chinchwad with the 15-layer panel and live counts |
| `main-msedcl-gis-zone-search.jpg` | GIS search "Zone 1" → "Pune Zone (Zone) · 1302 assets" (ordinal alias resolved to the real unit) |
| `main-msedcl-admin-user-scope.jpg` | Admin → Users → New user → Data scope picker: units grouped by level in hierarchy order (DISCOM, **Region**, Zone, Circle …) |

## UI audit A — X1.1–X1.4, X2.1, X2.2a–e (captured 2026-12-14 in the real browser pane, 1024×768 pane, light theme, `sysadmin`)
Production build served by `vite preview` (:3000) against the live stack. See `docs/status/AUDIT-UI-A.md` for the verdict table.

| File | What it shows |
|---|---|
| `audit-asset-hierarchy-substation.jpg` | Assets → Hierarchy: MSEDCL → Pune Region → … → SS04 Wakad 33/11 kV S/S, expanded to GRID-SS04, PTR-SS04-1..3, BUS-SS04-33/A/B/C, FDR-SS04-01.. (level chips, rolled-up counts) |
| `audit-asset-connectivity.jpg` | Asset drawer for PTR-SS04-1, Connectivity tab: upstream / downstream assets, outage-impact action |
| `audit-asset-source-supply-dt.jpg` | Asset page DT-0079 "Source-wise supply" card (new): per-source share bar from the AC load-flow trace, flagged "calculated" |
| `audit-asset-source-supply-tie.jpg` | Tie switch SW-TIE-001 (open): both sides' supply sources and the alternate-feeding explanation |
| `audit-integration-publish-acked.jpg` | Integration → Publish test: SCADA + OMS receipts ACKED · VERIFIED (checksum matched against the receiver's own store) |
| `audit-integration-failed-422.jpg` | **Before the fix**: an outbound alert FAILED with HTTP 422 (`data_class` "measured" not accepted by the receiver). Fixed in `integration/publisher.py`; kept as evidence of the defect |
| `audit-gis-overlays-consumers.jpg` | GIS: Voltage + Loading overlays, Consumers layer, colour-by selector, DT hover tooltip |
| `audit-gis-asset-details.jpg` | GIS: DT-0065 selected — detail drawer with live values and the blue supply-path trace |
| `audit-loadflow-network.jpg` | Load Flow, whole network: converged in 604 ms, voltage band, losses, max loading |
| `audit-loadflow-timeseries.jpg` | Load Flow → Time series: 25 per-step solves, load / generation / losses / voltage / loading plots |
| `audit-sld-feeder-generated.jpg` | SLD generated for feeder FDR-SS04-04 (23 elements, valid, rendered in 0.94 s) with the live overlay legend |
| `audit-sld-drag-rejected.jpg` | SLD editor: dragging an 11 kV breaker onto a 33 kV transformer winding is refused with the reasons (voltage mismatch, port already used) |
| `audit-sld-live-rms-panel.jpg` | SLD editor, PTR-SS04-1 selected: Live RMS panel (voltage, current, P/Q/S, PF, frequency, loading, oil temperature, alerts) |
| `audit-sld-versions.jpg` | SLD Versions & approval: v2 saved with a comment, v1 approved baseline, Compare / Load / Restore / Submit actions |
| `audit-sld-compare.jpg` | SLD Compare v1 ↔ v2: side-by-side diagrams, "+1 elements / +1 links" and the electrical change list (add SOL-NEW-1, connect → BUS-SS04-B) |

## UI audit B — X2.3a–d (agents, Copilot, governance) and X2.4a–c (Ask the Data) (captured 2026-12-14 in the real browser pane, 1400×900 emulated viewport, light theme, `sysadmin`)
Production build served by `vite preview` (:3000) against the live stack, after the fixes listed in `docs/status/AUDIT-UI-B.md`. Simulator scenarios used for D2/D3/D6 were stopped and the switches restored to their default state afterwards.

| File | What it shows |
|---|---|
| `audit-agents-d3-awaiting-approval.jpg` | D3 feeder outage (FDR-SS03-02, 40 consumers): objective routed, 5-step plan chips, rounded summary, "Pending approval" proposal with the switching sequence (open SW-FDR-SS03-02-02 → close CB-SS03-02 → publish to OMS + SCADA), the "Approve & execute" / "Reject" gate |
| `audit-agents-d2-approval-scada-asset-receipts.jpg` | D2 transformer overload after a human approval: evidence JSON, decision trail (approver, comment, payload hash) and the publication result — SCADA + ASSET ACKNOWLEDGED, checksum verified, receipts RCP-…193/194 stored by the receivers |
| `audit-agents-reject-decision-trail.jpg` | HITL reject path: reason captured, decision trail "sysadmin rejected …", "Re-propose (needs a new approval)" |
| `audit-agents-d6-summary-plan.jpg` | D6 executive summary: 7.5 s, 31 steps, summary paragraph, the run's own 5-step plan (was showing a sub-workflow's plan before the fix), PDF + Markdown report links, one (not four) restoration proposal |
| `audit-agents-d6-delegation-graph.jpg` | D6 delegation graph: Orchestrator → Energy Analytics / Fault Detection / Grid Monitoring / Outage Management / Report Generation agents → the tools each called (with call counts) |
| `audit-admin-audit-proposals.jpg` | Admin → Audit log filtered "proposal": proposal create / approve / execute entries, and an `engineer` approve attempt recorded as **denied** |
| `audit-admin-ai-provider-config.jpg` | Admin → Configuration → AI provider: provider `none` (deterministic mode, with the explanatory banner), base URL, model, API key (write-only), temperature, max tool-calling steps |
| `audit-copilot-report-download.jpg` | Copilot: "Generate the daily operations report" → Grid Performance Report (24 h) card with PDF / XLSX / CSV download buttons, checksum, data-class badge |
| `audit-copilot-kb-citations.jpg` | Copilot: "How do I respond to a transformer overload?" → numbered citations to the knowledge base (document, section, "synthetic training material", Show passage) |
| `audit-nlq-bar-chart.jpg` | Ask the Data: "Show top 10 overloaded feeders as a bar chart" → bar chart (short x labels, axis title with unit) plus the table, CSV / Excel export, "Show generated SQL" |
| `audit-nlq-followup-line-chart.jpg` | Ask the Data follow-up chain ("only Zone 1" → "compare with yesterday" → "show that as a line chart"): "Refining previous query" banner, two-series line chart with the legend clear of the axis |
| `audit-nlq-history-restored-after-reload.jpg` | Ask the Data after a full page reload: the open 4-question conversation is restored (answers re-rendered, the last follow-up in view) |
