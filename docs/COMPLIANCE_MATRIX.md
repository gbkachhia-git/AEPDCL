# Feature Compliance Matrix — against the ISA technical demonstration points (Excel), the RFP scope table and the build brief

> **Addendum — final orchestrator verification (2026-11-12). Where it conflicts with older text below, this supersedes it.**
> * **End-to-end re-run by the orchestrator:** `tests/e2e` on a stack rebuilt from an EMPTY main database against the final simulator (14-day history): **57 passed (254 s)**. Bootstrap timeline: backend healthy 9.7 s, 2 632 assets synced 41.9 s, live telemetry 42.3 s, 14-day backfill complete 925 s (469 873 rows, 17 chunks). A later restart resumed the backfill with 0 new rows.
> * **One real defect found by that run and fixed:** `GridMonitoringAgent.scan_issues` raised `KeyError: 'voltage:<feeder>'` for a voltage alert without a telemetry-derived issue, which failed the D6 executive-summary run. Fixed in `agents/agents.py`; regression tests `main/backend/tests/agents/test_scan_issues_regression.py` (3 pass; confirmed to reproduce the exact KeyError on the old code). One test-isolation weakness also fixed: D2, D6 and D7 all overloaded DT-0042 back to back, so D7 now uses its own transformer (DT-0077); D7 passes alone in 26 s.
> * **Simulator:** final full suite **126 passed in one clean run**; the energy-balance failure (F1) is resolved (DT HV power is derived from LV power plus modelled loss; tolerance ±1 % + 0.5 kWh). Steady-state SCADA alarms are now 0-2 (was about 83). The main app still shows roughly 56-58 low-severity alerts in steady state (about 25 power-factor and 19 load-imbalance) from DTs just past the 0.90 pf / 10 % unbalance thresholds — a simulator characteristic that was left as is.
> * **Visual verification (supersedes every "never visually inspected" statement):** the browser pane had simply been hidden. Once shown, the orchestrator inspected the login, dashboard and GIS map by screenshot (real data; 15-layer panel with counts; clustering; legend; live status chip), and QA-UI walked 23 main-app routes and 9 simulator pages (0 console errors, no horizontal overflow, viewer RBAC) with 6 clean screenshots in `docs/screenshots/`. Most other screens remain verified by DOM/API evidence, not by eye. The GIS Consumers layer now returns 2 000 consumers (QA-UI fix, GIS suite 37).
> * **Still unverified:** Docker/compose build and run (A20), Mosquitto, PostGIS/TimescaleDB, a real LLM (stub only), `alembic upgrade head` on the full canonical bootstrap path (verified on an empty DB only), opening the XLSX exports in Excel itself.

Date: 2026-11-12. This matrix states **readiness and evidence, not scores** — marks are for the evaluators to award. Evidence = e2e test ids (`tests/e2e/…`), stream status files (`docs/status/…`) and `docs/TESTING_REPORT.md` (suite counts, re-run flags). Where an evaluator can see it = screen or API in the running system (main UI `:3000`, simulator `:3001`).

**Status vocabulary (strict):**
* **DEMO-OK** — exercised end-to-end in the automated e2e suite (57 tests, passed; re-run independently by the orchestrator) against the live stack with the simulator as the only data source.
* **VERIFIED** — covered by automated tests and/or recorded manual runs by the building stream, not exercised in the e2e suite.
* **BUILT** — implemented, with little or no verification.
* **GAP** — not built, partly built, or contradicted by evidence.
A status describes the *backend/API behaviour*; **no screen has been visually inspected through screenshots** (browser pane limitation) — UI claims rest on DOM text, canvas-pixel sampling and API traces. That caveat applies to every row; it is repeated only where it matters most.

## A. Excel — scored requirements (55 points)
| ID | Pts | Requirement (condensed) | Status | Evidence | Where to see it | Caveats / gaps |
|---|---|---|---|---|---|---|
| **X1.1** | 5 | Network hierarchy understanding: substations, feeders, DTs, switches, meters, DERs, connectivity | **DEMO-OK** | `test_acceptance_a1_a20::test_a01_network_hierarchy_and_connectivity` (counts equal the simulator's), `::test_a03_asset_crud…`; INTEG master sync 632 assets + 2 000 meters + 2 000 consumers, 5-level org hierarchy, connectivity with conductor r/x/length (`status/INTEG.md`) | `/assets` (hierarchy tree, connectivity panel), `/topology`, `/gis`, `/sld` | Default network has solar + BESS only (wind is a supported asset type but none is generated); synthetic data |
| **X1.2** | 5 | Ingestion from ≥2 existing IT/OT systems | **DEMO-OK** | `test_a07_at_least_two_ingestion_connectors` (≥3 connected with records in), `test_d1_live_monitoring` (7); `pytest tests/integration` 97 [E] | `/integration` (connectors, ingest rate, message log, CSV import) | Counterparts are the simulator's SCADA/GIS/AMI/OMS/Billing/ERP/Asset façades, not real systems; local MQTT broker is amqtt |
| **X1.3** | 5 | Bidirectional: publish AI insights/alerts/recommendations to ≥2 systems | **DEMO-OK** | `test_d7_bidirectional` (3): ≥2 systems stored one message each, receiver checksum = SHA-256 of the canonical body, retry via `reject_next_n=2` ends *acked*, offline ⇒ *failed* and nothing stored, then idempotent retry; `test_a08_outbound_to_two_systems_is_really_stored`; D2 receiver detail holds `approved_by`/`APR-…` | `/integration` → Message log (**ACKED · VERIFIED**); simulator `/integration` → Received insights per system | Receivers are simulator endpoints; MQTT outbound ack tested against the simulator only; broker auth untested |
| **X1.4** | 5 | Real-time ingestion, synchronisation, operational analytics | **DEMO-OK** | `test_d1_live_monitoring` (≥40 feeder msgs/8 s with unique `seq`, 50/50 feeders fresh, main P within 10 % of simulator, WebSocket ≥20 frames/10 s), `test_a17_realtime…`; measured ≈123 msg/s, 0 failed/dup/gap, 2 000 meters fresh (`status/E2E.md` §2) | dashboard, `/gis`, `/rms`, `/sld` live values | Single backend worker; ingestion state in-process |
| **X2.1** | 5 | GIS: zoomable map, accurate placement, toggle-able layers for assets or load metrics | **VERIFIED** | `pytest tests/gis` 36 [E]; e2e D1 (15 layers; 50 feeders/200 DTs with Ahmedabad coordinates), D2 (GIS colour `#d64545` on overload), D3 (DTs de-energised) — all **API-level**; `status/GIS.md` | `/gis` (layer panel, colour-by, search, asset drawer) | **The map has never been visually inspected** (no screenshots; canvas colours, clustering, pan/zoom smoothness, the "<3 s render" target unobserved). **Consumers layer returns 0 features on the canonical stack** (checked live: 2 000 consumers exist only in the `consumers` table, no `consumer` asset rows) — **GAP**. Live in-place repaint via WebSocket is unit-tested only. PostGIS not used. Tiles need internet (blank grid otherwise) |
| **X2.2a** | 10 (a–e) | Load flow: voltage profiles, line-wise flow, losses, **source-wise** consumption on each asset | **DEMO-OK** | `test_d4_load_flow` (4): whole network ≥400 buses converged, ΣGen−ΣLoad−Losses = 0, trafo loading = S/Sn within 3 %, feeder-head P within 8 % of simulator; `test_a05…`; `pytest tests/loadflow` 27 [A] (LF vs simulator: PTR voltage MAE 0.09 %, feeder-head P MAE 1.6 kW); engines 157 [O] | `/loadflow` (11 tabs incl. source-wise consumption, power balance) | Balanced positive-sequence only (no per-phase unbalanced flow); loading % current-based (+1.4 pp bias on DTs, disclosed) |
| **X2.2b** | (shared) | Power-flow metrics in time-series plots | **DEMO-OK** | `test_d4_load_flow` time series: 6 hourly steps converged, balance at every step, daily shape | `/loadflow` → time series | — |
| **X2.2c** | (shared) | RMS data as colour-coded overlays, dynamic, clickable asset details | **DEMO-OK (data/API)** | D2: GIS colour + SLD overlay critical after scenario; D3: GIS/SLD de-energised; `test_a06_rms_live_parameters`; `status/GRID-SLD.md` (overlay turned feeder + DT red) | `/gis`, `/sld` (overlay toggle, click → live RMS), `/rms` | Rendered colours and clicking were never visually observed; feeder polyline colour during an outage not re-checked after the GIS fix |
| **X2.2d** | (shared) | Module to generate and edit digital SLDs | **DEMO-OK** | `test_a04_sld_create_validate_save_compare_approve`; `pytest tests/sld` 28 [A]: all 10 substations + whole network (1 033 elements) generate with 0 validation errors | `/sld`, `/sld/:id` | Whole-network render ≈8 s; substation SLD 2.6 s (target <4 s met only for a substation) |
| **X2.2e** | (shared) | Drag-and-drop editing, real-time validation vs grid rules, versioning | **VERIFIED** | author-driven browser run (engineer drags a breaker; breaker→33 kV winding refused with reasons; valid 11 kV bus link accepted; v2 saved; v1/v2 compared; asset manager approval created the breaker + connection with audit rows); undo/redo persisted across closing the session; PNG/PDF export (`status/GRID-SLD.md`); API flow in e2e A4 | `/sld` editor, validation panel, version history/compare, approval queue | Pointer drag interactions were driven via the DOM, never seen; operational switch-state edits are *deferred* on approval by design; a new DT cannot be wired onto a trunk tap bus (reports a conflict); `/loadflow/overlay` not wired into the diagram; GIS "map view" link unverified |
| **X2.3a** | 10 (a–d) | Agentic AI executing utility workflows, multi-step orchestration, context-aware decision support | **DEMO-OK** | `test_d2_transformer_overload` (8), `test_d3_feeder_outage` (7), `test_d6_multi_agent` (4); `pytest tests/agents` 51 [E] | `/agents` (run launcher, live timeline, recommendations, approvals) | Deterministic rules + engineering engines; no LLM exercised. Capacitor/tap proposals are advice + SCADA publication (the simulator has no set-point API) |
| **X2.3b** | (shared) | LLM-powered Copilot: NL interaction, knowledge retrieval, report generation, query resolution | **DEMO-OK (deterministic)** / LLM path **BUILT** | `test_a10_copilot_context_aware_and_grounded` (answers, follows up, refuses to invent an unknown asset); `pytest tests/copilot` 66 [E]; 15-document KB with citations (`tests/ai` 157 [E]); live D2 via chat reported by its author | `/copilot`, `/knowledge`, `/nlq` | **"LLM-powered" is not demonstrated with a real model**: provider layer (OpenAI-compatible, Ollama) tested only against a scripted stub; the verified path is deterministic. Router is rule-based (~12 NLQ intents) — unanticipated phrasings get a clarification |
| **X2.3c** | (shared) | Multi-agent architecture with specialised cooperating agents | **DEMO-OK** | `test_d6_multi_agent`: ≥4 specialised agents collaborate, delegation graph present, only proposals created; `test_a09_ten_agents_registered` | `/agents` → run → delegation graph | — |
| **X2.3d** | (shared) | Secure, explainable, governed AI: HITL approvals, audit, RBAC, API/tool calling | **DEMO-OK** | D2/D3: operator approves, `engineer` gets 403 (`ops:switch`), dry-run before every switching, approval ref on every command; `tests/agents/test_hitl_gate.py` (13) proves no execute-class action without a persisted approval incl. forged/replayed/tampered/expired; `test_a18_authentication_rbac_and_audit`; append-only audit trigger (Alembic test [R]) | `/agents` approvals, `/admin/audit`, integration log | TLS not configured; no penetration test |
| **X2.4a** | 10 (a–c) | AI chat on the DISCOM database using natural language | **DEMO-OK** | `test_d5_nlq` (4): 7 BRIEF example questions, results cross-checked against independent telemetry (≥8/10 same feeders, values within 5 %); attacks (DROP/DELETE/multi-statement/UPDATE/`pg_sleep`/`users`) blocked + audited; `tests/ai` 157 [E] | `/nlq` ("Run 3-step demo") | Deterministic planner (~12 intents); LLM path stub-tested only |
| **X2.4b** | (shared) | Auto-generated tables, bar and line charts | **DEMO-OK** | `test_a11_a12_text_to_sql_with_tables_and_charts` (table, bar, pie, line) | `/nlq` | Charts checked through data/DOM, not visually |
| **X2.4c** | (shared) | Follow-up queries with saved context | **DEMO-OK** | D5 chain ("top 10 overloaded feeders + bar chart" → "Filter only Zone 1." → "Compare their loading with yesterday.") keeps context; explicit-date regression | `/nlq`, `/copilot` | — |

## B. RFP Scope-of-Work table (11 items) and related RFP items
| # | RFP feature | Status | Evidence / where | Gaps |
|---|---|---|---|---|
| 1 | AI-driven analytics — dashboard, network analysis, map, DT health, outage management | **VERIFIED** (dashboard D1 **DEMO-OK**, outage D3 **DEMO-OK**) | `/` (DASH 50 tests [A]), `/losses` `/energy` `/forecast` (ANALYTICS 53 [A]), `/outages` (ALERTS 62 [E]), health ranking | DT-health weights are **uncalibrated heuristics** (assumed 10-year age when unknown; remaining life indicative); forecast `validated:true` only with ≥14 days (canonical stack has 14); fault location is single-ended/approximate; AI insights recomputed on a schedule |
| 2 | AI-powered what-if simulations — grid planning, DRE & SRT integration | **VERIFIED** | `/whatif`: sandbox "analysis mode" that never changes real assets, 14 edit operations, studies save/duplicate/**merge**, optimisers (capacitor placement, tap, **DER hosting capacity**, restoration/FLISR, overload relief), growth analysis, equivalent load (ENGINES-A, 18 tests [A]) | **Cost figures are placeholders** (₹7/kWh, loss-load factor 0.35 — indicative only); "export part of a network to a new study" and Volt/VAR-CVR optimisation are **not evidenced**; solar placement is possible via the DER edit op, no dedicated SRT-cluster analytics UI |
| 3 | Chat-based natural-language querying | **DEMO-OK** | see X2.4 | see X2.4 |
| 4 | Digital SLD — AI-generated, editable | **DEMO-OK / VERIFIED** | see X2.2d/e | see X2.2e |
| 5 | Asset management and data repository | **DEMO-OK** | A1, A3; `/assets` (CRUD, connectivity, maintenance, history) | No optimistic concurrency (last write wins, audited); RFP "existing/new/proposed" tagging is limited to the `status` field |
| 6 | Alerts and notifications | **VERIFIED** (lifecycle **DEMO-OK**, A14) | 19 rules (overvoltage…DER upstream flow, trends, predictive maintenance), priority levels, ack/assign/resolve/comment, reminder 5 min / escalation 15 min, WS popups; `tests/alerts` 62 [E] | E-mail/SMS are **log sinks** unless SMTP/webhook is configured (no phone number field); no field-force mobile delivery; no frontend unit tests |
| 7 | Integration with existing DISCOM IT infrastructure | **DEMO-OK** | X1.2/X1.3 | counterpart = simulator; no real OMS/GIS/EPCCB/SAP connectivity |
| 8 | User management and security | **DEMO-OK** (RBAC/audit A18) / TLS **GAP** | 8 roles, 38 permissions, scope by org unit, lockout, JWT, append-only audit | "Force password change at next login" **missing**; no TLS/mTLS configured; no SSO; no pen-test; the RFP's TLS 1.3 requirement is a deployment item (see deployment guide) |
| 9 | Training and knowledge base | **VERIFIED** (KB) / training **GAP** | `/knowledge` (15 synthetic documents, upload, citations), `docs/USER_MANUAL.md`, `ADMIN_MANUAL.md` | Training videos/tutorials not produced; KB content is synthetic training material |
| 10 | Change management | **GAP (service, not software)** | documentation only | — |
| 11 | Facility management services | **GAP (service, not software)** | out of software scope | — |
| — | **Mobile application** | **GAP** | UI is responsive web only (phone width checked by DOM measurements) | **No mobile app built** (RFP title says "Web & Mobile") |
| — | RFP network-analysis extras | partial | short-circuit levels, Sankey energy balance, loss attribution, load/loss-load factor, supplied-vs-billed, theft/metering anomaly screen, named LF studies (all **VERIFIED**) | unbalanced (per-phase) load flow and protection-coordination evaluation **not built** |

## C. Build-brief modules
| Brief | Module | Status | Evidence | Where | Gaps |
|---|---|---|---|---|---|
| M1 | Executive dashboard (infra, live stats, ops stats, AI insights, time filters, drill-down) | **DEMO-OK** (totals) / VERIFIED (rest) | D1 dashboard totals vs simulator ±15 %; DASH 50 [A] (every figure recomputed independently) | `/` | polling (5 s) not WebSocket; insights heuristic; export button download not browser-verified |
| M2 | GIS (15 layers, colour coding, asset panel, search) | **VERIFIED** | see X2.1 | `/gis` | **consumers layer empty**; never visually inspected |
| M3 | Asset management | **DEMO-OK** | A1, A3 | `/assets`, `/assets/:id` | see B5 |
| M4 | SLD | **DEMO-OK / VERIFIED** | A4; GRID-SLD 28 | `/sld` | see X2.2e |
| M5 | Load flow | **DEMO-OK** | D4, A5 | `/loadflow`, `/whatif` | see X2.2a |
| M6 | Real-time RMS monitoring | **DEMO-OK** | A6, D1 | `/rms` | THD "where available" |
| M7 | IT/OT integration hub | **DEMO-OK** | A7, A8, D7 | `/integration` | see X1.2/X1.3 |
| M8 | Agentic AI (10 agents, 4 scenarios, HITL) | **DEMO-OK** | D2, D3, D6, A9 | `/agents` | see X2.3a |
| M9 | AI Copilot | **DEMO-OK (deterministic)** | A10 | `/copilot` | see X2.3b |
| M10 | NL database querying | **DEMO-OK** | D5, A11 | `/nlq` | see X2.4 |
| M11 | Alerts and event management | **DEMO-OK** | A14 | `/alerts` | see B6 |
| M12 | Reporting (12 reports, PDF/Excel/CSV) | **VERIFIED** (exports in D4/A19 **DEMO-OK**) | `test_a19_reports_in_pdf_excel_csv`; `tests/reports` 71 [A] (parsed back; key figures recomputed independently) | `/reports` | engine's two-decimal format shows 0.9996 pu as "1.00" in PDF/XLSX (CSV exact); XLSX not opened in Excel |
| M13 | Power-loss analytics | **VERIFIED** | `tests/analytics` 53 [A]; real 24 h loss 5.71 % (3.13 % technical estimate + 2.59 % commercial residual) | `/losses` | **Commercial loss and AT&C rest on assumptions** (billing pro-rated from the monthly ratio, 100 % collection efficiency, LT conductor losses not modelled); technical-loss estimator −8.8 % (DT) / −15.9 % (HT lines) vs measured stage loss |
| M14 | Source-wise energy analytics | **VERIFIED** | ANALYTICS | `/energy` | **tariffs are assumptions** (`energy.tariff.*`); BESS/solar mix from telemetry |
| M15 | Topology view | **VERIFIED** | `status/GIS.md` | `/topology` | not visually inspected |
| M16 | Outage and fault analytics | **DEMO-OK** | D3 (40 consumers / 4 DTs affected, restoration), SAIFI/SAIDI hand-checked (ALERTS) | `/outages` | fault location approximate |
| M17 | Forecasting / anomaly / predictive maintenance | **VERIFIED** | ENGINES-B 81 [O], ANALYTICS | `/forecast`, dashboard insights | accuracy shown from synthetic tests (MAPE 3.55 %); health weights uncalibrated |
| M18 | User and role management | **VERIFIED** (RBAC **DEMO-OK**) | ADMIN-UI 61 + 61 [A]; A18 | `/admin/users` | no forced password change |
| M19 | Audit trail and governance | **DEMO-OK** | A18, D5 attack audit, append-only trigger | `/admin/audit` | — |
| M20 | Configuration and administration (thresholds, integration, AI, simulator link) | **VERIFIED** | ADMIN-UI; threshold edit → `/settings/thresholds` + audit | `/admin/config` | `ai.nlq_mode`, `ai.use_embeddings`, `nlq.timezone` not in the settings registry |
| S1 | Simulator dashboard | **VERIFIED** | SIM-FE contract smoke 24/24 [A], 28 UI tests | `:3001 /` | — |
| S2 | Network configuration (default 1/2/4/8/16/10/30/50/200/2 000/10/2) | **VERIFIED** | SIM-BE; e2e A1 counts | `:3001 /network` | regenerate is destructive (confirmed) |
| S3 | Realistic telemetry generation | **VERIFIED** | orchestrator live check: S = √(P²+Q²), pf = P/S, I = S/(√3·V) exact on 2 290 assets [O]; tail-end DT voltage vs feeder loading r = −0.57…−0.90 | `:3001 /telemetry` | head-end voltage weakly rises with load (intended OLTC line-drop compensation) |
| S4 | Load-pattern simulation | **VERIFIED** | profiles by category, weekday/season; peak/trough ratio 2.0 on a sample feeder [O] | — | `timezone` config stored but not applied (IST fixed) |
| S5 | Scenario management (14 scenarios) | **DEMO-OK** | A16, D2, D3; SIM-BE scenario tests (24) | `:3001 /scenarios` | 1 simulator test currently failing (see TESTING_REPORT F1) |
| S6 | Network switching simulation | **DEMO-OK** | D3 (dry-run + approval ref), SIM-BE 10 switching tests | `:3001 /switching` | — |
| S7 | Historical data generation (1/7/30/90 days, playback) | **VERIFIED** | 14-day seed on canonical stack (469 873 rows backfilled), 30-day generation 2.3 M rows in 107 s (SIM-BE) | `:3001 /history` | **90-day generation never run**; meter history hourly (not 15-min) |
| S8 | Data publishing APIs / MQTT / receivers | **DEMO-OK** | D1, D7, A7, A8 | `:3001 /integration`, `/docs` | broker authentication untested; simulator suite 121 passed / 1 failing |

## D. Demonstrations
| Demo | Status | Evidence |
|---|---|---|
| D1 Live grid monitoring | **DEMO-OK** | `test_d1_live_monitoring` (7) |
| D2 Transformer overload (… approve → receiver) | **DEMO-OK** | `test_d2_transformer_overload` (8) incl. load flow, agents, approval, receiver checksum |
| D3 Feeder outage (… approve simulator operation → restoration) | **DEMO-OK** | `test_d3_feeder_outage` (7) incl. 403 without `ops:switch`, switching on the simulator, DTs energised again |
| D4 Load-flow analysis (normal vs overloaded, export) | **DEMO-OK** | `test_d4_load_flow` (4) |
| D5 Natural-language query (3-step chain) | **DEMO-OK** | `test_d5_nlq` (4) |
| D6 Multi-agent executive summary | **DEMO-OK** | `test_d6_multi_agent` (4) |
| D7 Bidirectional integration | **DEMO-OK** | `test_d7_bidirectional` (3) |
Note: the demos are proven at API/automation level. Presenting them live in the browser has been done piecemeal by the streams (DOM-driven), never as a visually inspected run-through — **rehearse before an evaluation**.

## E. Acceptance criteria A1–A20 (`tests/e2e/test_acceptance_a1_a20.py`)
| A | Requirement | Status | Test |
|---|---|---|---|
| A1 | Network hierarchy | DEMO-OK | `test_a01_network_hierarchy_and_connectivity` |
| A2 | GIS | DEMO-OK (API) | `test_a02_gis_layers_and_features` — consumers layer empty, see X2.1 |
| A3 | Asset CRUD + connectivity | DEMO-OK | `test_a03_asset_crud_with_permissions_and_audit` |
| A4 | SLD create/edit/validate/save | DEMO-OK | `test_a04_sld_create_validate_save_compare_approve` |
| A5 | Real AC load flow | DEMO-OK | `test_a05_load_flow_is_real_ac_power_flow` (+ D4 math checks) |
| A6 | RMS | DEMO-OK | `test_a06_rms_live_parameters` |
| A7 | ≥2 connectors | DEMO-OK | `test_a07_at_least_two_ingestion_connectors` |
| A8 | Outbound with acknowledgement | DEMO-OK | `test_a08_outbound_to_two_systems_is_really_stored` |
| A9 | Multi-agent | DEMO-OK | `test_a09_ten_agents_registered` + D6 |
| A10 | Context-aware Copilot | DEMO-OK | `test_a10_copilot_context_aware_and_grounded` |
| A11/A12 | Text-to-SQL, tables/bar/line charts | DEMO-OK | `test_a11_a12_text_to_sql_with_tables_and_charts` |
| A13 | Historical analytics | DEMO-OK | `test_a13_historical_telemetry_queries` |
| A14 | Alerts | DEMO-OK | `test_a14_alert_lifecycle_ack_assign_comment_resolve` |
| A15 | Independent simulator | DEMO-OK | `test_a15_simulator_is_independent_of_the_platform_database` (no shared tables; no code reference) |
| A16 | Scenario simulation | DEMO-OK | `test_a16_scenarios_change_telemetry_and_restore` |
| A17 | WebSocket/MQTT real-time | DEMO-OK | `test_a17_realtime_over_websocket_and_mqtt` |
| A18 | Auth, RBAC, audit | DEMO-OK | `test_a18_authentication_rbac_and_audit` |
| A19 | PDF/Excel/CSV reports | DEMO-OK | `test_a19_reports_in_pdf_excel_csv` |
| A20 | One-command startup (`docker compose up -d --build`) | **GAP (unverified)** | `test_a20_stack_status_and_compose_static` checks the compose file only. **Docker is not installed on the development machine; the compose stack has never been built or run.** The equivalent one-command native stack (`scripts/run_local_stack.py up --wait`) works |

## F. Consolidated list of gaps and caveats (what to say out loud)
1. **Docker never run** (A20): compose, four Dockerfiles, nginx, Mosquitto (incl. auth), `timescaledb-ha` unverified; static review found and fixed two real bugs (nginx SPA deep-links, Mosquitto password-file ownership).
2. **PostGIS and TimescaleDB** code paths never executed (extensions absent locally); the platform runs on plain PostgreSQL by design.
3. **No visual verification**: GIS map, SLD canvas and charts never seen; most UI evidence is DOM/API.
4. **GIS consumers layer is empty** on the canonical stack (consumers are in the `consumers` table, not asset rows); other 14 layers return data.
5. **LLM**: only a stub-tested path; "LLM-powered Copilot/NLQ" is demonstrated in deterministic mode; real-model quality unmeasured.
6. **Forecast/health**: forecast validated only with ≥14 days (now seeded); health weights uncalibrated, assumed 10-year age, remaining life indicative; AI accuracy figures come from synthetic data.
7. **Loss analytics assumptions**: billing pro-rated, 100 % collection efficiency, no LT conductor losses; tariffs assumed; what-if cost figures are placeholders.
8. **Missing/partial**: mobile app; `must_change_password`; unbalanced (per-phase) load flow; protection-coordination; Volt/VAR-CVR and "export part of network"; capacitor/tap execution (simulator has no set-point API); automated telemetry retention; email/SMS real delivery (log sinks); training videos; SSO; TLS/mTLS.
9. **Operational**: single backend worker; dev MQTT broker (amqtt) fragile; first analytics calls can take minutes under heavy load right after a restart; SLD whole-network render ≈8 s.
10. **Open test failure**: simulator `test_energy_balance` (DT-0081 loss 14.7 % vs tolerance 12 %) — being fixed.
11. **Data**: everything is synthetic (Ahmedabad-centred), labelled as such; the simulator is the only integration counterpart.
