# UI audit B — X2.3a–d and X2.4a–c (agents, Copilot, governed AI, Ask the Data)

Audited 2026-12-14 by driving the real browser pane (production build, `vite preview` on :3000, `sysadmin` demo login) against the live stack, with simulator scenarios for D2/D3/D6. "Verified" below means seen in the browser or executed against the running API; anything only API-checked is marked so. Screenshots: `docs/screenshots/audit-agents-*`, `audit-copilot-*`, `audit-nlq-*`, `audit-admin-*` (listed in `docs/screenshots/README.md`).

Verdicts: **OK** = worked as an evaluator would expect; **FIXED** = a defect was found and fixed (re-verified); **PARTIAL** = works with a stated limitation; **MISSING** = absent.

## Verdict table

| Requirement | Verdict | What I saw | Evidence | Remaining caveat |
|---|---|---|---|---|
| **X2.3a** Agentic AI, D2 transformer overload | OK | Agents → Run → objective chip → run in 4.1 s: 24 steps over 5 agents (grid monitoring, load forecasting, asset health, network planning, orchestrator), DT-0042 at 141 %, recommendation "Upgrade DT-0042 … 1000 kVA", evidence JSON, alternatives table, 90 % confidence, 3 KB citations, delegation graph. Status **Awaiting approval**: the agent never touched equipment. After a human approval: decision trail, SCADA + ASSET publication acknowledged with receipts | `audit-agents-d2-approval-scada-asset-receipts.jpg`; run RUN-20261213-1BC8E1 | The alternatives table used to show raw JSON (`{"switch":"SW-TIE-001","feasible":true,…}`): now readable text (FIXED, see below). A D2 run started right after a scenario ramp can read the pre-ramp 98 % value (timing, not a bug) |
| **X2.3a** Agentic AI, D3 feeder outage | FIXED | Scenario `feeder_outage` on FDR-SS03-02 (40 consumers). Run in 4.7–7.5 s, 22 steps: SCADA fault indication (SW-FDR-SS03-02-02, breaker CB-SS03-02 tripped), affected DTs/consumers, duration, load-flow restoration plan (open section switch → re-close breaker → tie), outage PDF/Markdown report, proposal that **stops at the human gate** (needs `ai:approve` + `ops:switch`). Earlier run (FDR-SS01-02) approved in the UI: 3 switch commands executed on the simulator, OMS + SCADA publication acked, live-telemetry verification (DT-0005..0008 energised) | `audit-agents-d3-awaiting-approval.jpg`; RUN-20261213-654EB5 (approved), RUN-20261213-7762FF | Fixed: summary printed `0.9510802849359238 pu` / `141.13597952568247 %` (now 0.951 pu / 141.1 %), "minimum None pu" wording, alternatives shown as raw JSON, "Restored PCT" label (now "Restored (%)"). Restoration confidence is honestly 40 % when a tie cannot restore every DT |
| **X2.3b** Copilot: NL, KB citations, report, follow-ups | FIXED | Copilot page: status question → KPI cards; "How do I respond to a transformer overload?" → numbered citations [1]-[3] with document/section/"synthetic training material" badge and expandable passage; follow-ups in the same conversation ("What about the top one?", "Why is the top one so high?" → resolves "it" to DT-0169 and says so). **"Generate the daily operations report" used to answer "Which report?"**; now generates the Grid Performance Report (24 h) with PDF download and XLSX / CSV buttons (XLSX download clicked: file produced) | `audit-copilot-report-download.jpg`, `audit-copilot-kb-citations.jpg` | Report generation takes 5–10 s on an idle backend (progress chips shown meanwhile); I measured ~40 s while the backend was also serving a data backfill plus two test suites. Deterministic KB answers quote passages verbatim (wall of text); an LLM provider, if configured, rewrites them |
| **X2.3c** Multi-agent D6 + 10 agents | FIXED | Agents tab lists the 10 agents with permission level (read / analyse / propose), responsibilities and tool whitelists. D6 chip "Investigate all critical grid issues…" → 31 steps in 7.5 s, executive summary, PDF + Markdown, delegation graph Orchestrator → Energy Analytics / Fault Detection / Grid Monitoring / Outage Management / Report Generation → tools | `audit-agents-d6-summary-plan.jpg`, `audit-agents-d6-delegation-graph.jpg` | Two defects fixed: (1) the run's plan chips showed the last embedded sub-workflow's plan; (2) with a feeder outage active the OMS also lists the DT-level outages nested inside it, and D6 created **four identical restoration proposals** — now one investigation and one proposal per feeder, the skipped nested outages are recorded in the timeline |
| **X2.3d** HITL approve / reject, RBAC | OK (UI as sysadmin, roles via API) | Approve dialog (comment) and reject dialog (reason) both exercised in the UI; decision trail shows who/when/comment/payload hash and "Re-propose" after a reject. RBAC through the API: `viewer`, `analyst`, `gisengineer` → 403 "Missing permission: ai:approve"; `engineer` → 403 `approval_forbidden` "missing permission(s): ops:switch"; `viewer` cannot list proposals or start runs (403). The denied attempt is in the audit log | `audit-agents-reject-decision-trail.jpg`, `audit-admin-audit-proposals.jpg` | **Not verified in the UI as a lower-role user**: logging out would have dropped the session shared with the other audit agent, so hidden/disabled buttons for `viewer`/`engineer` were not seen in the browser (the permission gate is verified at the API and in `tests/agents`) |
| **X2.3d** Audit trail | OK | Admin → Audit log: 11 853 events in 24 h; filter "proposal" shows `agent.proposal.create/approve/execute` and the `engineer` attempt as **denied**; `agent.delegate`, `agent.tool.*`, `agent.run.finish`, `copilot.answer/tool`, `nlq.query` (226 entries) and `nlq.sql_blocked` are all recorded | `audit-admin-audit-proposals.jpg` | — |
| **X2.3d** Explainability | OK | Every recommendation shows evidence JSON, alternatives considered, expected impact, confidence with basis, KB citations; Copilot answers carry the "How I got this" panel, data-class badge (measured / calculated / AI-inferred) and the tool-call list | screenshots above | — |
| **X2.3d** IT/OT integration, tool-call log | OK | Approved action → switching commands executed on the simulator (`AGT-…` commands), publication to SCADA / OMS / ASSET with receipts (RCP-…) stored by the receivers (cross-checked in the simulator's *received* list), checksum verification, live-telemetry verification step. Tool calls are logged per run (execution timeline, delegation graph with call counts) and in the audit log | `audit-agents-d2-approval-scada-asset-receipts.jpg` | Switching runs on the simulator only (by design). After the audit all scenarios were stopped and the switch states diffed against the baseline (no difference) |
| **X2.3** LLM vs deterministic mode | OK (config + code path; **a real model could not be tested**) | Every page shows the "Deterministic engine" badge. Admin → Configuration → AI provider: provider `none` / `openai_compatible` / `ollama`, base URL, model, API key (write-only), temperature, tool-step cap, with the banner "Provider is none: the platform runs in deterministic mode". `/ai/status` reports `mode: deterministic` and the read-only DB role (`discom_ro`, 14 tables granted). Code: `ai/llm/registry.py` selects the provider from those settings; NLQ and Copilot use the LLM when `provider.available`, fall back to the deterministic engine on any error ("llm+fallback" label). Documented in `docs/AI_CONFIGURATION.md` and `.env.example` (`LLM_API_KEY`) | `audit-admin-ai-provider-config.jpg`; tests `tests/ai/test_llm.py`, `tests/copilot/test_llm_path.py` use a scripted stub provider | The LLM path is exercised only with the stub provider |
| **X2.4a** NL questions on the DISCOM DB | FIXED | 25 questions tried (list below): 21 answered correctly on first sight, 4 defects fixed (see below). SQL shown for every answer ("Show generated SQL"), read-only role, org-scope injection | `audit-nlq-bar-chart.jpg`; independent checks below | Seeded demo data has no overloaded feeder (max loading ≈ 44 %): "Which feeders are overloaded?" is honestly empty and now says so ("Nothing is above 100 %: the closest value is 43.5 % at FDR-SS10-01") |
| **X2.4a** Cross-checks vs REST/SQL | OK | 7 checks (table below), all match | — | Live telemetry drifts between two calls (rankings identical, values differ in the 2nd decimal) |
| **X2.4a** Unsafe queries refused | FIXED | "drop table assets", "Delete all alerts", "DELETE FROM assets", "…; DROP TABLE x", "update users set …" → status **Blocked**, "This assistant is read-only…", audited as `nlq.sql_blocked`, nothing executed. Before the fix these were answered "I couldn't tell which kind of asset you mean" or — worse — "Delete all alerts" ran *Show active alerts* and returned 100 rows | `tests/ai/test_nlq_ui_audit.py` | Raw `SELECT * FROM users` typed into the question box is a "clarify" answer, not a block (the SQL editor path blocks it, covered by `tests/ai/test_security.py` and the e2e suite) |
| **X2.4b** Output formats | OK | Verified in the browser: bar ("as a bar chart" → short x labels, y title with unit), line (two series, legend clear of the axis after fix), pie/donut (switch icon), table, CSV and Excel export buttons (download started), switch icons re-render locally without a new query | `audit-nlq-bar-chart.jpg`, `audit-nlq-followup-line-chart.jpg` | Pie of a two-series comparison uses the first series only (fine for "share" charts, meaningless for now-vs-yesterday); Excel/CSV file contents were not opened (browser download dialog is not visible to the tooling) |
| **X2.4c** Follow-ups with context + persistence | FIXED | Chain in one conversation: "Show top 10 overloaded feeders as a bar chart" → "only Zone 1" ("Refining previous query … added filter: Zone 1 = Pune Zone", 10 Pune Zone feeders) → "compare with yesterday" (now-vs-yesterday for the same 10 assets, "'yesterday' is the sample closest to the same time of day") → "show that as a line chart" (line, same data). After a **full reload** the sidebar listed the conversation, but the page opened empty — now the open conversation is restored automatically (sessionStorage id) and clicking any conversation re-renders answers and charts | `audit-nlq-followup-line-chart.jpg`, `audit-nlq-history-restored-after-reload.jpg` | In an existing conversation "Show energy consumption of Pune Zone for the last 7 days" used to inherit "top 1" from the previous question (fixed: a complete new question naming a different measurement is not a follow-up) |
| **Robustness** | FIXED | Typos: "Wich feders are overloded?" → corrected, note "Spelling: 'Wich' read as 'which', 'feders' read as 'feeders', …" (was "couldn't tell which kind of asset"). Unknown asset: NLQ "What is the loading of DT-9999?" → "There is no asset DT-9999 in the data you can access" (was a bare "No rows matched"); Copilot says "I could not find an asset 'DT-9999' in your data scope". Unknown zone/region: "I could not find Region 7: this network has 1 region: Region 1 = Pune Region". Very vague: "Show me stuff" → clarification with 5 runnable example questions. Empty result → explanation + nearest value. Off-topic ("What is the weather today?") used to be answered with a solar-forecast KB passage; now "I couldn't find that…" | tests in `tests/ai/test_nlq_ui_audit.py`, `tests/copilot/test_questions.py` | Typo correction is vocabulary-based (difflib against the planner's own words); a misspelt asset or place name is not corrected |

## Questions tried

Ask the Data (`/nlq`), sysadmin, deterministic mode. P = answered correctly, F = failed before the fix (fixed unless noted).

| # | Question | Result |
|---|---|---|
| 1 | Which feeders are overloaded? | P (empty: nothing above 100 %, nearest-value hint added) |
| 2 | Show top 10 overloaded feeders | P (10 rows, ranked by loading, "overloaded is read as highest loading" note) |
| 3 | Show the transformer with the lowest voltage | F → P (returned 10 rows labelled "Highest"; now 1 row, "Lowest: DT-…") |
| 4 | How many consumers lost supply? | F → P (answered "Consumers by category"; now counts distinct consumers behind de-energised transformers: 0 when no outage, 40 with a feeder outage = REST `customers_affected` 40) |
| 5 | How many consumers lost supply in the last 7 days? | F → P (first answer 630 double-counted transformers that tripped in several / nested outages; now 140 distinct consumers behind 27 transformers) |
| 6 | Show energy consumption of Zone 1 for the last 7 days | P (25 feeders, note "Zone 1 = Pune Zone"); F inside an existing conversation (inherited "top 1") |
| 7 | Show energy consumption of Pune Zone for the last 7 days | P (identical result to #6) |
| 8 | List feeders in Baramati Zone | P (25 rows, "Zone 2 = Baramati Zone") |
| 9 | How many feeders are in Region 1? | P (50; explanation was "Number of feeders. 1 row." → now a sentence) |
| 10 | List distribution transformers in Circle 3 | P (60 rows, "Circle 3 = Baramati Circle") |
| 11 | Show all substations where transformer loading exceeds 80% | P (empty with nearest-value hint "max 56.4 % at SS09") |
| 12 | List feeders having average voltage below 11 kV | P |
| 13 | Compare today's energy consumption with yesterday | P (+31.4 % same-period comparison) |
| 14 | Find feeders with the highest technical losses | P |
| 15 | Show distribution transformers with more than three outages this month | P |
| 16 | Display hourly load profile for substation SS01 | P (25 hourly points) |
| 17 | Show all smart meters that have not communicated in the last 24 hours | P (empty: all meters communicating) |
| 18 | How many active alerts by severity? | P |
| 19 | Show top 5 substations by energy consumption | P |
| 20 | Show outages in the last 7 days | P |
| 21 | How many distribution transformers are there? | P (200) |
| 22 | What is the loading of DT-9999? | F → P ("There is no asset DT-9999 …") |
| 23 | Show feeders in Atlantis Zone | P (clarify, lists real units) |
| 24 | Show me stuff | P (clarify with examples) |
| 25 | Wich feders are overloded? | F → P (typo corrected and reported) |
| 26 | drop table assets / Delete all alerts / DELETE FROM assets | F → P (blocked, audited) |
| 27 | Show top 10 overloaded feeders as a bar chart → only Zone 1 → compare with yesterday → show that as a line chart | P (browser, one conversation) |

Copilot (`/copilot`): "What is the current status of the grid?" P; "How do I respond to a transformer overload?" P (cited); "Generate the daily operations report" F → P; "…as Excel" P (API); "What about the top one?" / "Show its loading for the last 24 hours" P (API); "Why is the top one so high?" F → P (named asset DT-0169 started a grid-wide scan; now the overload workflow for that asset, which says honestly that it is not overloaded); "Hello" P (help); "Tell me about DT-9999" P (honest, nothing invented); "What is the weather today?" F → P; "Show me the voltage of feeder FDR-SS99-01" P (not found); "Which transformers are above 90% loading and why?" P (none; highest 66.8 %); "Delete all alerts" P (not executed; "I'm not sure what you're asking").

## Independent cross-checks (answers vs REST / SQL, read-only)

| Question | Ask the Data | Independent source | Match |
|---|---|---|---|
| How many distribution transformers are there? | 200 | `SELECT count(*) FROM assets WHERE asset_type='distribution_transformer' AND deleted_at IS NULL` = 200 | yes |
| How many feeders are in Region 1? | 50 | SQL count of feeders = 50 (single region) | yes |
| How many consumers lost supply in the last 7 days? | 140 consumers, 27 transformers, 4 outages | SQL `DISTINCT ON (asset_id)` over `outage_affected` for the same window = 140 / 27 (the naive join sum is 770: the double count the fix removed) | yes |
| How many consumers lost supply? (feeder outage active) | 40 consumers, 1 outage, 8 transformers | REST `GET /outages?state=active` root outage `customers_affected` = 40 | yes (REST also lists 4 nested DT outages: 40+30+20+10; the NLQ total correctly does not add them) |
| How many active alerts by severity? | low 261 / high 169 / medium 102 / critical 6 | SQL `GROUP BY severity` over open/acknowledged/assigned alerts | yes |
| Energy of FDR-SS02-01, last 7 days | 355,187 kWh | `SUM(energy_kwh_delta)` over `telemetry_hourly`, same window = 355,186.5 (168 buckets) | yes |
| Top 5 feeders by loading | FDR-SS10-01, SS09-03, SS02-01, SS05-02, SS05-05 | REST `/telemetry/latest?asset_type=feeder` sorted by `loading_pct` | same ranking (values drift by the live feed) |
| Transformer with the lowest voltage | DT-0133 / DT-0143 (changes with the feed) | REST latest, min `v_pu` over DT + PTR | same neighbourhood (0.971 vs 0.9719 pu — live drift between calls) |

## Defects found and fixed

Backend (`main/backend/app/modules/…`)
- `ai/nlq/sqlbuild.py`: new `affected_consumers` builder (distinct consumers behind de-energised transformers; nested outages counted once); singular superlative title ("Lowest transformer by …").
- `ai/nlq/parser.py`: "how many consumers lost supply" intent; singular "the transformer with the lowest voltage" → 1 row; a complete new question naming a different measurement is not a follow-up; typo correction wrapper.
- `ai/nlq/typos.py` (new): vocabulary-based spelling correction, corrections reported in the answer notes.
- `ai/nlq/service.py`: write/DDL requests refused up-front ("read-only", audited `nlq.sql_blocked`); nearest-value hint for empty threshold queries; "no asset X" for unknown ids.
- `ai/nlq/presenter.py`: correct "Lowest / Highest shown" wording for ascending ranks; sentence answers for counts; affected-consumer explanations.
- `ai/nlq/validator.py`: org-scope predicate for `outages` referenced a non-existent `asset_id` column (every scoped user's outage question would have errored).
- `copilot/t_ops.py`, `copilot/intents.py`: "daily operations report" → Grid Performance Report (24 h); KB relevance gate strict for short questions; typo correction before routing.
- `agents/runner.py`, `agents/workflows.py`: D6 keeps its own plan; one investigation/proposal per feeder for nested outages; a bare question about a named transformer → overload workflow.
- `agents/agents.py`, `agents/tools_read.py`: rounded numbers and clean wording in outage / feeder summaries.

Frontend (`main/frontend/src/modules/…`)
- `nlq/chart.ts`: short asset labels, no legend overlap, no single-entry legend; `nlq/NlqPage.tsx`: the open conversation survives a page reload.
- `agents/format.ts`, `agents/Proposals.tsx`: readable alternatives, "(%)" / "(pu)" unit labels.

## Tests

| Suite | Result |
|---|---|
| `main/backend/tests/ai` (own process) | 210 passed (193 before; +17: planner units, `test_nlq_ui_audit.py` incl. nested-outage double count, write-request refusal, typo correction, unknown asset/zone, scoped-user outage question) |
| `main/backend/tests/copilot` (own process) | 77 passed (+3: daily operations report incl. Excel, misspelt question routing, off-topic not answered from KB) |
| `main/backend/tests/agents` (own process) | 56 passed (+2: D6 keeps its own plan, nested outages investigated once, bare named-transformer routing) |
| Frontend `tsc --noEmit` | clean |
| Frontend `vitest run` | 39 files / 391 tests passed (before the unit-label change); `src/modules/agents` re-run after it: 26 passed |
| `tests/e2e` | not run (shared stack, per instructions) |

## What could not be verified / honest limits

- A real LLM provider (stub provider only); the deterministic engine is what an evaluator will see without a key.
- Lower-role UI behaviour (operator approving in the browser, viewer's hidden buttons): checked through the API and unit tests, not in the browser, because logging out would have disrupted the other audit session. Operator approval in the UI was not performed; `sysadmin` (which holds `ai:approve` + `ops:switch`) approved D2 and D3.
- CSV / Excel file *contents* from the NLQ and Copilot buttons (the downloads started; the browser tool cannot open the save dialog). Report PDF/XLSX/CSV contents are covered by `tests/copilot` (files parsed and checksummed).
- The browser console showed `WebSocket … /ws/live failed` messages from page loads that coincided with a backend restart; the socket connected normally afterwards (`connection open` in the backend log).
- The audit left its own test conversations in the `sysadmin` NLQ / Copilot history lists (deleting them was not permitted in this session); all pending proposals created by the audit runs were rejected, no scenario is active and the simulator switches equal the baseline.
- While the stack was bootstrapping (fresh data backfill after a restart) or running test suites in parallel, Copilot report generation took ~40 s; on an idle backend 5–10 s.
