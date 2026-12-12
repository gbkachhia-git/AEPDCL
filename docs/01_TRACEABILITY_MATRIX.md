# 01 — Requirement Traceability Matrix (RTM)

Sources
* **XLS** — `ISA-Technical demonstartion points.xlsx` (2 scored rows, **55 points** total) — the evaluation basis.
* **RFP** — `RFP (1) ISA_ APEPDCL_AI.pdf` (141 pp). The embedded image in the XLS is the RFP *Scope of Work* table (11 features).
* **BRIEF** — the build brief (Main Platform modules M1–M12 (+M13–M20 added from the RFP/brief text), Simulator S1–S8, Demos D1–D7, Acceptance A1–A20).

**Status as of 2026-11-12 (updated at release; the original planning status was `TODO` everywhere).** Detailed evidence, caveats and "where to see it" are in **`docs/COMPLIANCE_MATRIX.md`**; suite counts and re-run flags in `docs/TESTING_REPORT.md`; claimed-vs-re-run ledger in `docs/VERIFICATION_STATUS.md`.
Legend: `GAP` (not built / partial / contradicted) · `BUILT` (code exists, little verification) · `VERIFIED` (automated tests and/or recorded manual run by the building stream, not in e2e) · `DEMO-OK` (executed in the automated end-to-end suite `tests/e2e`, 57 passed, re-run independently by the orchestrator).
**Cross-cutting caveats that apply to every row:** no screen has been visually inspected via screenshots (UI evidence = DOM text, canvas-pixel sampling, API traces); Docker, PostGIS and TimescaleDB were never run; the LLM path is stub-tested only (deterministic mode is the verified path); all data is synthetic and the simulator is the only integration counterpart.

Priority: **P0** = directly scored in XLS or part of a mandatory BRIEF demo · **P1** = rest of BRIEF · **P2** = RFP extras worth showing.

Owners (build streams): `SIM-BE` simulator backend · `SIM-FE` simulator portal UI · `MAIN-PLAT` main platform backend · `ENGINES-A/B` pure analytics libs · `MAIN-FE` UI shell · `INTEG` integration hub/ingestion · `ALERTS` alerts/outages · `GRID-LF`/`GRID-SLD` load flow, what-if, RMS / SLD · `GIS`, `DASH` map, dashboard, assets · `AI-CORE`/`AI-AGENTS`/`COPILOT` · `REPORTS`, `ANALYTICS`, `ADMIN-UI` · `E2E`, `RELEASE`/`DEVOPS`.

---

## A. XLS scored requirements (the marks)

| ID | Pts | XLS requirement (condensed) | Implemented as | Demo evidence | Owner | P | Status → evidence |
|---|---|---|---|---|---|---|---|
| X1.1 | 5 | Understanding of network hierarchy: substations, feeders, DTs, switches, meters, DERs, connectivity | M3 asset hierarchy with connectivity in DB; M2 GIS; M4 SLD auto-gen | Asset tree; connectivity panel; GIS+SLD of one feeder | MAIN-PLAT, GIS, DASH | P0 | **DEMO-OK** → e2e `test_a01…`, `test_a03…`; `status/INTEG.md` (632 assets + 2 000 meters + 2 000 consumers) |
| X1.2 | 5 | Ingestion from ≥2 existing IT/OT systems | M7 Integration Hub: SCADA (MQTT+REST), GIS, AMI/MDMS, OMS, Billing, ERP, Asset-Mgmt connectors; CSV; mapping/validation/dedupe/retry/logs | Integration dashboard, rows ingested | INTEG, SIM-BE | P0 | **DEMO-OK** → e2e `test_a07…`, D1; 97 integration tests [E] |
| X1.3 | 5 | Bidirectional: publish AI insights/alerts/recommendations to ≥2 systems | Outbound publisher → simulator receivers via REST (ack + SHA-256 checksum) + MQTT | Simulator "Received insights"; main message log | INTEG, SIM-BE | P0 | **DEMO-OK** → e2e `test_d7_bidirectional`, `test_a08…` |
| X1.4 | 5 | Real-time ingestion, sync, operational analytics | MQTT/REST/WS ingestion → telemetry → WebSocket → alerts/dashboards | Scenario in simulator → dashboard/GIS/SLD/alert change | INTEG, SIM-BE | P0 | **DEMO-OK** → e2e `test_d1…`, `test_a17…` (≈123 msg/s measured) |
| X2.1 | 5 | GIS map: zoomable, accurate placement, toggle-able layers | M2 Leaflet GIS, 15 layers, colour-coded, asset panel, search | GIS with layer toggles; overload colour change | GIS | P0 | **VERIFIED** (API-level in e2e D1/D2/D3) → `tests/gis` 36 [E]. **Never visually inspected; consumers layer returns 0 features (GAP)** |
| X2.2a | 10 | Load-flow: voltage profiles, line-wise flow, losses, source-wise consumption | M5 pandapower AC PF; source-wise contribution | D4 run + export; math validation | ENGINES-A, GRID-LF | P0 | **DEMO-OK** → e2e `test_d4_load_flow`, `test_a05…`; engines 157 [O] |
| X2.2b | | Power-flow metrics in time-series plots | LF run over a time range | LF time-series | GRID-LF | P0 | **DEMO-OK** → e2e D4 (6 hourly steps) |
| X2.2c | | RMS overlays colour-coded, dynamic, clickable | overlay on GIS + SLD (WebSocket), click → live RMS | D1/D2 | GRID-SLD, GIS | P0 | **DEMO-OK (data/API)** → e2e D2/D3 overlay classes; rendering never seen |
| X2.2d | | Module to generate and edit digital SLDs | M4 auto-generation + React Flow editor | SLD of a substation | GRID-SLD, ENGINES-B | P0 | **DEMO-OK** → e2e `test_a04…`; `tests/sld` 28 [A] |
| X2.2e | | Drag-and-drop editing, real-time validation, versioning | editor, rule engine, version history + diff, approval → topology | invalid link refused → v2 → diff | GRID-SLD | P0 | **VERIFIED** → `status/GRID-SLD.md` (author-driven browser run); API in e2e A4 |
| X2.3a | 10 | Agentic AI executing workflows, multi-step | M8 workflows → approval → publish/switch; agent builder | D2/D3/D6 timeline | AI-AGENTS | P0 | **DEMO-OK** → e2e D2, D3, D6; `tests/agents` 51 [E] |
| X2.3b | | LLM-powered Copilot: NL, RAG, report generation, query resolution | M9 Copilot + RAG KB + tools | D2 step 12, D6 | COPILOT, AI-CORE | P0 | **DEMO-OK (deterministic mode)**; LLM path **BUILT**, stub-tested only → e2e `test_a10…` |
| X2.3c | | Multi-agent architecture | 10 agents + orchestrator + delegation graph | D6 | AI-AGENTS | P0 | **DEMO-OK** → e2e `test_d6_multi_agent`, `test_a09…` |
| X2.3d | | Governed AI: HITL, audit, RBAC, API/tool calling | approvals, audit, RBAC on tools, tools → integration/simulator | D2 steps 15–16, D3 step 10 | AI-AGENTS, MAIN-PLAT | P0 | **DEMO-OK** → e2e D2/D3 (403 without `ops:switch`), 13 gate tests, `test_a18…` |
| X2.4a | 10 | AI chat on DISCOM databases via NL | M10 Text-to-SQL | D5 | AI-CORE | P0 | **DEMO-OK** → e2e `test_d5_nlq`; `tests/ai` 157 [E] |
| X2.4b | | Tables, bar and line charts | chart recommender | D5 | AI-CORE | P0 | **DEMO-OK** → e2e `test_a11_a12…` |
| X2.4c | | Follow-up queries with saved context | session query state | D5 3-step chain | AI-CORE | P0 | **DEMO-OK** → e2e D5 chain |

## B. RFP Scope-of-Work table (image in XLS)

| RFP # | Feature | Covered by | Status → evidence / gaps |
|---|---|---|---|
| 1 | AI-driven analytics — Dashboard, Network Analysis, Map Viz, **DT Health**, Outage Mgmt | M1, M2, M5, M16, health engine | **VERIFIED** (dashboard + outage **DEMO-OK**) → DASH 50, ANALYTICS 53, ALERTS 62. DT-health weights uncalibrated |
| 2 | **What-If simulations** — grid planning, DRE & SRT | `/whatif` sandbox, 14 edit ops, studies save/merge, optimisers incl. DER hosting | **VERIFIED** → GRID-LF 27, ENGINES-A 76. Cost figures are placeholders; "export part of network", Volt/VAR-CVR not evidenced |
| 3 | Chat-based NL querying | M10 | **DEMO-OK** → e2e D5 |
| 4 | Digital SLD — AI-generated + editable | M4 | **DEMO-OK / VERIFIED** → e2e A4, GRID-SLD 28 |
| 5 | Asset management & data repository | M3 | **DEMO-OK** → e2e A1, A3 |
| 6 | Alerts & notifications | M11 | **VERIFIED** (A14 **DEMO-OK**) → ALERTS 62 [E]. E-mail/SMS are log sinks; no mobile delivery |
| 7 | Integration with existing IT | M7 | **DEMO-OK** → X1.2/X1.3 (counterpart = simulator) |
| 8 | User mgmt & security | M18, M19 | **DEMO-OK** (RBAC/audit); TLS/SSO **GAP**; forced password change missing |
| 9 | Training & knowledge base | KB module + manuals | KB **VERIFIED**; training videos **GAP** |
| 10 | Change management | documentation only | **GAP** (service, not software) |
| 11 | Facility mgmt services | service item | **GAP** (service, not software) |
| — | Mobile app | responsive web only | **GAP — mobile app not built** |

RFP network-analysis extras: short-circuit levels, Sankey energy balance, loss attribution, load/loss-load factor, supplied-vs-billed, named LF studies — **VERIFIED**; unbalanced (per-phase) load flow and protection coordination — **GAP**.

## C. BRIEF → module map

| Brief | Module | Route | Owner | P | Status → evidence |
|---|---|---|---|---|---|
| M1 Executive dashboard | dashboard | `/` | DASH | P0 | **DEMO-OK** (totals, D1) / VERIFIED → DASH 50 |
| M2 GIS | map | `/gis` | GIS | P0 | **VERIFIED**; consumers layer empty, never visually inspected |
| M3 Asset management | assets | `/assets` | MAIN-PLAT, DASH | P0 | **DEMO-OK** → e2e A1/A3 |
| M4 SLD | sld | `/sld` | GRID-SLD | P0 | **DEMO-OK / VERIFIED** |
| M5 Load flow | loadflow, whatif | `/loadflow`, `/whatif` | ENGINES-A, GRID-LF | P0 | **DEMO-OK** → e2e D4 |
| M6 Real-time RMS | rms | `/rms` | GRID-LF | P0 | **DEMO-OK** → e2e A6 |
| M7 IT/OT integration hub | integration | `/integration` | INTEG | P0 | **DEMO-OK** → e2e A7/A8/D7 |
| M8 Agentic AI | agents | `/agents` | AI-AGENTS | P0 | **DEMO-OK** → e2e D2/D3/D6 |
| M9 AI Copilot | copilot | `/copilot` | COPILOT | P0 | **DEMO-OK (deterministic)** → e2e A10 |
| M10 NL DB querying | nlq | `/nlq` | AI-CORE | P0 | **DEMO-OK** → e2e D5 |
| M11 Alerts & events | alerts | `/alerts` | ALERTS | P0 | **DEMO-OK** → e2e A14 |
| M12 Reports (12, PDF/Excel/CSV) | reports | `/reports` | REPORTS | P1 | **VERIFIED** (exports **DEMO-OK**, A19) → REPORTS 71 [A] |
| M13 Power-loss analytics | losses | `/losses` | ANALYTICS | P1 | **VERIFIED** → ANALYTICS 53 [A]; commercial loss rests on assumptions |
| M14 Source-wise energy analytics | energy | `/energy` | ANALYTICS | P1 | **VERIFIED**; tariffs are assumptions |
| M15 Topology view | topology | `/topology` | GIS | P1 | **VERIFIED** → `status/GIS.md` |
| M16 Outage & fault analytics | outages | `/outages` | ALERTS | P1 | **DEMO-OK** → e2e D3 |
| M17 Forecasting / anomaly / predictive maintenance | forecast | `/forecast` | ENGINES-B, ANALYTICS | P1 | **VERIFIED** → ENGINES-B 81 [O]; weights uncalibrated |
| M18 User & role mgmt | admin | `/admin/users` | MAIN-PLAT, ADMIN-UI | P1 | **VERIFIED** (RBAC **DEMO-OK**) → ADMIN-UI 61+61 |
| M19 Audit trail & governance | admin | `/admin/audit` | MAIN-PLAT, ADMIN-UI | P1 | **DEMO-OK** → e2e A18 |
| M20 Config & admin | admin | `/admin/config` | MAIN-PLAT, ADMIN-UI | P1 | **VERIFIED** → ADMIN-UI |
| S1 Simulator dashboard | portal | `:3001 /` | SIM-FE | P0 | **VERIFIED** → smoke 24/24 [A] |
| S2 Network configuration | portal | `/network` | SIM-BE, SIM-FE | P0 | **VERIFIED** → e2e A1 counts |
| S3 Realistic telemetry | engine | — | SIM-BE | P0 | **VERIFIED** → orchestrator live check [O] |
| S4 Load-pattern simulation | engine | — | SIM-BE | P0 | **VERIFIED**; `timezone` config not applied |
| S5 Scenario management (14) | portal | `/scenarios` | SIM-BE, SIM-FE | P0 | **DEMO-OK** → e2e A16/D2/D3 |
| S6 Switching simulation | portal | `/switching` | SIM-BE, SIM-FE | P0 | **DEMO-OK** → e2e D3 |
| S7 Historical data (1/7/30/90 d, playback) | portal | `/history` | SIM-BE | P0 | **VERIFIED**; 90-day run never executed |
| S8 Publishing APIs / MQTT / receivers | API | `:8001/docs` | SIM-BE | P0 | **DEMO-OK** → e2e D1/D7; 1 simulator test failing (see TESTING_REPORT F1) |

## D. Demos (D1–D7) — automated end-to-end

| Demo | Needs | Automated by | Status |
|---|---|---|---|
| D1 live monitoring | sim telemetry → main dashboard/GIS/feeder RMS/SLD | `tests/e2e/test_d1_live_monitoring.py` (7) | **DEMO-OK** |
| D2 transformer overload | scenario → alarm → LF → agents → approve → receiver stored | `tests/e2e/test_d2_transformer_overload.py` (8) | **DEMO-OK** |
| D3 feeder outage | outage → detect → restoration recommend → approve → sim switching → restored | `tests/e2e/test_d3_feeder_outage.py` (7) | **DEMO-OK** |
| D4 load flow | pandapower, normal vs overloaded, export | `tests/e2e/test_d4_load_flow.py` (4) | **DEMO-OK** |
| D5 NLQ 3-step | text-to-SQL + context + charts | `tests/e2e/test_d5_nlq.py` (4) | **DEMO-OK** |
| D6 multi-agent exec summary | orchestrator, approvals | `tests/e2e/test_d6_multi_agent.py` (4) | **DEMO-OK** |
| D7 bidirectional | outbound → receiver → ack logged | `tests/e2e/test_d7_bidirectional.py` (3) | **DEMO-OK** |
(Proven at API/automation level; not yet rehearsed as a visually inspected browser run-through.)

## E. Acceptance A1–A20 → evidence (`tests/e2e/test_acceptance_a1_a20.py`)

A1 hierarchy **DEMO-OK** · A2 GIS **DEMO-OK (API)** · A3 CRUD **DEMO-OK** · A4 SLD **DEMO-OK** · A5 LF (mathematically validated) **DEMO-OK** · A6 RMS **DEMO-OK** · A7 ≥2 connectors **DEMO-OK** · A8 outbound + ack at a real endpoint **DEMO-OK** · A9 multi-agent **DEMO-OK** · A10 Copilot **DEMO-OK** · A11 text-to-SQL **DEMO-OK** · A12 charts **DEMO-OK** · A13 historical queries **DEMO-OK** · A14 alerts **DEMO-OK** · A15 simulator independent **DEMO-OK** · A16 scenarios **DEMO-OK** · A17 WS/MQTT **DEMO-OK** · A18 auth/RBAC/audit **DEMO-OK** · A19 PDF/Excel/CSV **DEMO-OK** · **A20 one-command startup — GAP (unverified): `docker compose` was never built or run (no Docker on the dev machine); only a static compose check + the equivalent native stack `scripts/run_local_stack.py` exist.**

## F. Cross-cutting rules (from BRIEF §12) every stream had to obey
1. No hardcoded numbers presented as live data; every dashboard figure comes from DB/API. — *DASH/REPORTS/ANALYTICS recompute figures independently in tests.*
2. No random independent electrical values; derive via physics. — *verified live: S, pf, I relations exact on 2 290 assets [O].*
3. No fabricated load-flow results — pandapower only. — *D4 math checks.*
4. No success-by-fiat integration; the receiving endpoint must persist the message. — *D7: checksum equals SHA-256 of the stored body; offline ⇒ failed.*
5. Every result labelled `data_class`. — *implemented across APIs/UI badges.*
6. AI never executes switching without recorded human approval; approved ops execute on the simulator only. — *13 gate tests + D3.*
7. Missing LLM key/provider must never prevent startup; deterministic fallbacks required. — *verified; LLM path stub-only.*
8. All thresholds configurable (DB-backed settings, editable in admin UI). — *verified (ADMIN-UI).*
9. Synthetic data must be labelled synthetic; never imply real DISCOM assets. — *labelled in assets, reports, README.*
