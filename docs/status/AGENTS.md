# AGENTS — status (M8 Agentic AI for Utility Operations)

_Status: **COMPLETE for this phase** — built, tested (51 backend + 24 frontend tests), and run live against the shared simulator (D2 and D3). Every claim in §3 was actually run._

Owner scope: `main/backend/app/modules/agents/**`, `main/backend/tests/agents/**`, `main/frontend/src/modules/agents/**`, `requirements-agents.txt` (no extras needed).
Platform files touched (additive): `app/core/settings_service.py` (+6 `agents.*` settings), `requirements-all.txt` (+`-r requirements-agents.txt`). No npm dependency added. Endpoint table → `docs/05` §7 "AGENTS"; table notes → `docs/03` §4 "AGENTS tables".

## 1. How to run (dev, no Docker)
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"      # venv-main-agents = main/backend/requirements-all.txt
& "$dev\venv-devstack\Scripts\python.exe" scripts\devstack.py up                     # Postgres :55432 + MQTT :1883
cd main\backend
$env:DATABASE_URL = "postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_agents"   # own DB; INTEG's first-start sync fills it from the live simulator
$env:JWT_SECRET   = "agents-dev-secret-agents-dev-secret-agents-dev-01"
& "$dev\venv-main-agents\Scripts\python.exe" -m uvicorn app.main:app --port 8110
# tests (own DB; simulator + publisher are fakes, INTEG off):
$env:TEST_DB_NAME = "discom_main_test_agents"; & "$dev\venv-main-agents\Scripts\python.exe" -m pytest tests/agents -q
# UI:  cd main\frontend ; $env:VITE_PROXY_TARGET="http://127.0.0.1:8110" ; node node_modules/vite/bin/vite.js --port 3110   → http://localhost:3110/agents  (operator / Demo@12345)
```
Settings (Admin → Config, category *ai*): `agents.auto_investigate` (default **false**), `agents.auto_investigate_dedupe_min`, `agents.proposal_ttl_min`, `agents.verify_timeout_s`, `agents.worker_threads`, `agents.max_issues_in_summary`. Env: `AGENTS_WORKERS=false` disables the scheduler thread/alert subscription (tests set it).

## 2. Built (RTM: X2.3a autonomous multi-step workflows · X2.3c multi-agent · X2.3d governed AI; BRIEF M8, D2, D3, D6, D7)
| Area | What exists | Where |
|---|---|---|
| Tool registry | 32 typed (pydantic) tools: 18 read · 11 analyse · 1 propose (`proposal.create`) · 2 execute (`execute.switching`, `execute.publish_insight`); per-tool RBAC, timeout, agent whitelist, data_class/confidence/evidence on every result | `tools.py`, `tools_read.py`, `tools_analyse.py`, `tools_act.py`, `reporting.py` |
| 10 agents | Grid Monitoring, Load Forecasting, Fault Detection, Power Loss Analytics, Asset Health, Voltage Optimization, Outage Management, Energy Analytics, Network Planning, Report Generation — each with responsibilities, tool whitelist, in/out schema, permission level (read/analyse/propose — never execute), skills, enable/disable | `agents.py` |
| Orchestrator + workflows | objective router (deterministic keywords; optional LLM may only choose among the same whitelist) → plan → `delegate` to agents → correlate → proposals. Workflows: transformer overload (S1), high power loss (S2), voltage violation (S3), feeder outage (S4), executive summary (D6), investigate | `workflows.py` |
| Run engine | background worker pool, every step persisted (input/output/evidence/confidence/data_class/duration), audit entry per tool call, WS `agents` frames, cancellation, failure handling (tool error/timeout → run `failed` with message), restart recovery, completion notification | `runner.py`, `events.py`, `scheduler.py` |
| **HITL governance** | proposals with payload hash; decision RBAC (`ai:approve` + `ops:switch` for switching); single-use approval (compare-and-set `approved→executing`); tamper/expiry/replay refusal; execute-class tools re-verify the approval **in the DB on every call**; safety dry-run on the simulator; verification from live telemetry | `proposals.py`, `simclient.py` |
| Agent Builder | no-code custom agents: allowed-tool subset (never execute-class), playbook with `{{params.x}}`/`{{steps.s1.output.y}}` templating and `if`, versioning, enable/disable, run | `playbooks.py` |
| Scheduling / alert trigger | interval or daily (IST) schedules run as their creator; alert-triggered **investigation-only** runs as the restricted `system:agents` principal (cannot approve), setting-controlled, de-duplicated | `scheduler.py` |
| Copilot API | `agents.service`: `start_run/get_run/list_runs/cancel_run/list_pending_proposals/get_proposal/approve/reject/ask_agent` | `service.py` (documented in docs/05 §7) |
| UI `/agents` | Agents catalogue · Run (objective box + 5 workflow cards) · Runs & timeline (live; nested steps with input/output/evidence; confidence + data_class badges; **delegation graph**; recommendations with expected impact/alternatives/evidence/decision trail/execution result incl. receipts and live-telemetry verification) · Approvals queue · Agent builder · Schedules; permission-aware (disabled + reason), responsive | `main/frontend/src/modules/agents/*` |

## 3. Verified
**Backend — `pytest tests/agents` (real PostgreSQL 16; simulator/publisher are fakes): 51 passed, 0 failed (253 s).**
* `test_hitl_gate.py` (13) — **proof that no execute-class action runs without a persisted approval**: tool refuses without token; forged and premature tokens refused (DB re-check); no agent/orchestrator whitelist contains an execute tool; run context denies execute tools to every agent (steps recorded `denied`); viewer/gisengineer cannot approve, engineer (has `ai:approve`, lacks `ops:switch`) cannot approve switching; approval single-use, replay → 409, exactly one dry-run + one execution reached the control system; rejected/expired proposals cannot execute or be approved; payload tampering before approval and between approval and execution refused; failed first action stops execution and skips the publish; un-acknowledged publish is never reported as success; custom agents cannot be given execute tools (422); a full workflow leaves the control system with **zero** calls; alert-triggered run is read-only (system principal cannot approve).
* `test_workflows.py` (16) — step order per BRIEF scenario; numbers recomputed independently (feeder/DT loading, consumers behind the DT, energy-balance loss 40.0 %, DT-stage gap 33.3 %); PDF report parsed with pypdf; outage plan = *open fault switch → re-close breaker → tie* from the **SCADA fault indication**; stale-tie substitution (registry vs control system) with warning + confidence ≤0.5; partial plan reports stranded DTs honestly; **never proposes re-closing a breaker onto an un-isolated fault**; executive summary (D6) routing, issues, report, delegation graph; failure/timeout/disabled-agent/cancel handling.
* `test_api_builder.py` (14) — endpoints + RBAC matrix, background run + incremental polling + artifact download, approve over HTTP incl. audit trail, builder create/validate/version/run/disable/delete, templating, schedules CRUD + validation + injected-clock tick + IST next-run, proposal expiry, restart recovery, Copilot service API.
* `test_tools.py` (8) — overloaded ranking, voltage bands, series statistics, energy balance, energy by source, capacity sizing (standard sizes, growth maths), tool RBAC/validation, org-scope restriction.
**Frontend:** `tsc --noEmit` (strict + noUnusedLocals) clean for the whole project (9 agents files in scope); **Vitest 24/24** — pure helpers (step grouping, approvability mirror of the server gate, playbook parsing, graph layout, formatting) and `ProposalCard` governance (decision buttons disabled with reason without `ai:approve`/`ops:switch`, explicit confirmation before any POST, reject needs a reason, no decision buttons on decided proposals, re-propose for failed).
**Live against the real simulator (own backend :8110, shared simulator :8001; every scenario stopped and every switch restored afterwards, verified by inventory diff):**
* **D2 / Scenario 1** — `transformer_overload` on DT-0042 (118 %): main app measured 113.7 %; 17 steps / 5 agents; proposal *capacity upgrade 500→630 kVA* (94 % after; last-resort shed 87 kW; alternatives listed; evidence: upstream feeder 30 %, PTR 26 %, 10 consumers, KB citations). **Operator approved in the UI** → publish to **SCADA + ASSET: both ACKNOWLEDGED, checksum verified, receipts RCP-20261112-000001/2, read back from the simulator's store**. The earlier API run did the same (RCP-20261111-000063/64).
* **D3 / Scenario 4** — `feeder_outage` on FDR-SS01-02 (tail tie SW-TIE-001): SCADA fault indication (`SW-FDR-SS01-02-03`, breaker `CB-SS01-02`) → plan *open SW-FDR-SS01-02-03 → close CB-SS01-02 → close SW-TIE-001* (load-flow predicted min V 0.950 pu, max loading elsewhere 68.5 %). `engineer` → **403 `missing permission(s): ops:switch`**, `viewer` → 403, `operator` approved → simulator dry-run + execute ×3, publish to OMS+SCADA ok, **post-execution verification from live telemetry: all 4 DTs energised (tail DT-0008 0.990 pu)**; run → `completed`.
* Variants run live: fault with no tail tie (FDR-SS10-04) → valid **partial plan** and verification honestly reported the stranded DT; simulator refusing to re-close onto an un-isolated fault → execution stopped, proposal `failed`, publish skipped; stale registry tie (`SW-TIE-024` unknown to the control system) → handled by the pre-flight substitution.
* Power-loss workflow on real data: 50 feeders balanced, worst FDR-SS02-02 4.19 % measured vs 1.78 % load-flow technical estimate (within limits → no action proposed), PDF+Markdown report.
* **UI driven in the built-in browser (DOM reads; screenshots were impossible — the pane is not composited here):** sign-in, 10 agent cards, Run tab → transformer-overload card → run view (summary, plan, recommendation, expected impact, alternatives, evidence, delegation graph) → approval dialog → decision trail + execution panel; Approvals/Runs/Builder/Schedules tabs; operator correctly sees New agent / New schedule disabled; **no horizontal overflow on any tab at a 257 px-wide pane** (found and fixed a real overflow in the History filters).

## 4. Bugs found by testing / live runs (all fixed)
DB sessions don't autoflush → a run stayed `awaiting_approval` after its proposal executed; stale-tie removal left the tie line live and hid the stranded DT; restoration studied on de-energised loads (zero) instead of the pre-outage snapshot; bare "close breaker" plan when no isolation point; `asset_context` crashed on a feeder without telemetry; History filter row overflowed on phones.

## 5. Findings that matter to other streams
* The simulator's SCADA `equipment_fault` event carries the fault indication (`fault_switch`, `breaker`) — the outage workflow relies on it (via INTEG's `external_events`).
* **INTEG: master sync never removes assets that disappear at the source** — the registry still has tie `SW-TIE-024` although the simulator no longer does (it was removed by SIM-BE's physics fix). The agent cross-checks plans against the control system's read-only alternate-path data, but the registry should be reconciled (sync with delete detection).
* DT-level overload has no tie-based option (a DT feeds its own LT load): the engine offers capacity upgrade / load shedding; tie transfer applies at feeder/PTR level.
* `operator` holds `ai:approve` + `ops:switch` but not `integration:publish` → `execute.publish_insight` is authorised by `ai:approve` (the approval is the authorisation). `engineer` also holds `ai:approve` (not `ops:switch`): it can approve publish-only proposals, not switching.

## 6. Known gaps / deviations (blunt)
* **No LLM was exercised.** The LLM-assisted router exists (whitelisted workflows only, falls back to rules) but only the deterministic path is tested; "AI" here is rules + engineering engines + forecasting/anomaly/health models, labelled as such. LLM-written narratives are not implemented.
* **Capacitor / tap-changer proposals cannot be executed**: the simulator exposes switching only. Those proposals are advice + a verified-ack publication to SCADA (operator applies the set-point). Expected voltage improvement is a load-flow *calculation*, not a measurement.
* Forecasts use the labelled seasonal fallback while history < 14 days (the simulator seeds 7); shown as "LIMITED HISTORY — not validated".
* Without a SCADA fault indication the agent proposes no restoration (manual) — it will not guess a fault location.
* Health-index weights are uncalibrated heuristics; remaining life is indicative; growth in capacity planning is an input assumption.
* Single-process only (in-process worker pool, scheduler, WS hub). Alert-triggered investigation is covered by a handler-level test; it was not exercised on the live alert bus (default off).
* The Agent Builder dialog was verified by API tests and a DOM check of its permission gating, **not driven in the browser** (the demo operator cannot build agents).
* Docker/Alembic not run for this module (tables come from `create_all`; no migration generated).

## 7. Hand-off notes
* **Copilot**: call `agents.service` (docs/05 §7). Use `trigger="chat"`; `ask_agent` for single-agent questions, `start_run(objective=…)` for investigations; show `run["summary"]`, `proposals` (and deep-link `/agents?tab=runs&run=<id>`); approval always goes through `service.approve/reject` by an authorised user — never auto-approve.
* **INTEG/DEVOPS**: execution needs `integration.sim.base_url/api_key` (control scope) and the publisher; env/settings unchanged. Agent artefacts are stored in the DB (`agent_artifacts`).
* **GRID-LF**: relies on `service.run_load_flow/overload_relief_options/voltage_improvement_options` and the `restoration` study done through `engines.whatif.restoration_options` with `ts`, `assume_closed`, `allowed_ties` handled in `tools_analyse.loadflow_restoration`.
