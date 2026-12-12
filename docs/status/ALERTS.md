# ALERTS — status (Alerts & Event Management M11 · Outage & Fault Analytics M16 · notifications/escalation · UIs)

Owner scope: `main/backend/app/modules/{alerts,outages}/**`, `main/backend/tests/alerts/**`, `main/frontend/src/modules/{alerts,outages}/**`. API tables: `docs/05` §7 "ALERTS"; table notes: `docs/03` §4 "ALERTS".

## 1. How to run
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"            # venv-main-alerts = main/backend/requirements-all.txt (pandas 2.3.x)
cd main\backend
$env:TEST_DB_NAME = "discom_main_test_alerts"     # own test DB (several streams run tests concurrently)
& "$dev\venv-main-alerts\Scripts\python.exe" -m pytest tests/alerts -q
```
Modules are auto-discovered (`hooks.py` starts the workers); env switches: `ALERTS_WORKERS=false` (no background threads — used by tests), `SMTP_HOST/PORT/USER/PASSWORD/FROM` (real e-mail), `SMS_WEBHOOK_URL` (real SMS). Without them delivery is a persisted log-sink record (`status=logged`). UI: pages `/alerts`, `/outages` (+ global Critical/High pop-ups).
**Tests need `INTEG_AUTOSTART=false`** (set in `tests/alerts/conftest.py`) — otherwise the INTEG runtime pulls live simulator data into the test app.

## 2. Built (RTM)
| Capability | RTM | Where |
|---|---|---|
| Alert model: severity C/H/M/L, 21 categories, asset+feeder+substation+org-unit association, lifecycle open→acknowledged→assigned→resolved→closed, auto-`cleared` flag with hysteresis, dedupe per asset+category (occurrence counter, recurrence), evidence JSON, mitigation options, deep links, comments, timeline, audit | A14 | `modules/alerts/{models,service,catalog}.py` |
| Rule engine on every `telemetry.batch`: voltage (under/over), loading bands, frequency, power factor (load-guarded), temperature, phase imbalance (derived from i_r/i_y/i_b), reverse flow / DER upstream (with labelled financial estimate), feeder outage, DT supply loss vs transformer failure, communication failure (feed-level aggregation). Persistence (samples/seconds), clear-samples + margin, thresholds linked to `app_settings` | A14, A6 | `rules.py` |
| Analytics evaluators (periodic): predicted overload (forecast engine ≥14 d, labelled seasonal-profile fallback otherwise), abnormal consumption / load trend / voltage trend (anomaly engine), abnormal losses (energy balance engine), equipment health (IEEE C57.91 index; also writes `assets.health_score`), solar generation trend | X1.4, M17 | `analytics.py` |
| SCADA alarm/event ingest linked to (not duplicating) rule alerts | X1.2 | `scada.py` |
| Notifications: reminders (5 min), escalation of unacked Critical/High (15 min), role/scope/preference-based recipients, in-app + e-mail + SMS adapters (log-sink default), delivery records, audit, outward publication via `integration.publisher.publish_insight` (result recorded per target) | X1.3, A14 | `notifications.py`, `workers.py` |
| REST: list/filter/search/sort, summary, categories, detail (+measured trend & rule limits), ack/assign/resolve/close/reopen/escalate/comment/bulk-ack, rules CRUD + reset, engine status/run, notifications + prefs | A14, A18 | `router.py` |
| WebSocket `alerts` / `events` frames with **server-side org-scope + per-user filtering** (additive `Hub.add_filter`) | A17 | `service.py::ws_filter`, `core/ws_hub.py` |
| Outages: detection from alerts + SCADA/OMS events, affected assets/consumers via connectivity traversal (open switches/ties respected), per-transformer restoration (partial restoration via alternate supply), overlap merging, manual register/crew/restore, GIS/SLD overlay feed, SAIFI/SAIDI/CAIDI/ASAI/MTTR, worst feeders, daily trend, fault analytics (type, ranking, MTBF, repeat offenders), report data | M16, A14 | `modules/outages/**` |
| UI `/alerts` (live table, summary cards as filters, drawer with trend+limits/evidence/mitigation/timeline/comments/actions, Rules & engine tab with threshold editor, My notifications + preferences, global Critical/High pop-ups) and `/outages` (timeline, table, drawer, Reliability, Fault analytics, register outage) | A14 | `src/modules/{alerts,outages}` |

## 3. Verified
**Backend — `pytest tests/alerts` on real PostgreSQL 16 (embedded, no PostGIS/Timescale): 62 passed, 0 failed (393 s), run after all final code changes** (files: `test_alerts_rules`, `test_alerts_lifecycle_api` (incl. an RBAC matrix parametrisation), `test_alerts_escalation`, `test_alerts_scada`, `test_alerts_ws`, `test_alerts_analytics`, `test_outages_core`). Earlier runs surfaced and I fixed: 1 real defect (`None` cumulative loss from the energy-balance engine in alert evidence) and 4 wrong test expectations. What the tests prove: each rule fires/clears with persistence + hysteresis, dedupe/recurrence counts, thresholds follow settings, suspect/old samples ignored, feeder-outage suppression of consequential DT alerts, transformer-failure vs supply-loss; lifecycle transitions, RBAC matrix, audit rows, org-scope hiding (404), rules CRUD/validation; reminder at 5 min and escalation at 15 min with an injected clock, escalation roles/channels, admin constraint overriding user preference, failed SMTP recorded not raised, outward publication result recording and graceful "unavailable"; SCADA link/clear/ignore/bus; WS scope filtering, stripped routing hints, per-user notification frames; analytics labelling (`forecast`/`ai_inferred`/`calculated`), fallback forecast disclosure, short-history/incomplete-data not guessed, communication-failure aggregation; outage detection, partial/full restoration, merging, **hand-calculated SAIFI 0.75 / SAIDI 37.5 / CAIDI 50 / MTTR 45 / ASAI**, IEEE-1366 min-duration exclusion, scope.
**Live run (manual, not automated):** real backend + real workers on :8020 fed a scripted scenario through repository→bus (overload, undervoltage, feeder outage, partial then full restoration) and the UI driven in the built-in browser (DOM reads; one screenshot of Rules tab): alert list/summary, drawer (evidence, mitigation, timeline with raised/cleared/recurred/reminders), Acknowledge via UI, global popup while on another page + "View" deep link, Outages page (live outage, affected assets, restoration), Reliability and Fault tabs with coherent numbers, Rules & engine tab (19 rules, worker jobs). `tsc` clean (0 diagnostics for the whole frontend at the time).

## 4. Known gaps / deviations (blunt)
* **No frontend unit tests** were written (UI verified manually + type-check only).
* Only one screenshot was captured (background tab could not always paint); most UI evidence is DOM text.
* Edited MAIN-PLAT files (additive): `core/ws_hub.py` (`add_filter`, `_`-prefixed payload keys stripped), `tests/conftest.py` (`TEST_DB_NAME`). `core/bus.py` was provided by the parent.
* Forecast engine needs ≥14 days of history; the simulator default seeds 7 days → predicted-overload alerts run on the **labelled fallback** (`seasonal_profile_projection`, confidence low). Seed ≥14 days to use the real engine.
* Health index uses uncalibrated heuristic weights; unknown commissioning date assumes 10 years (disclosed in evidence). Loss alerts cannot split technical/commercial (no billing data wired yet).
* Outage start/restore use telemetry time; manual operations use wall time (mixing only matters if the simulator runs faster than real time).
* WebSocket delivery is single-process (hub limitation). E-mail/SMS are log sinks unless SMTP/webhook env is set; SMS recipient is `user:<username>` (no phone field on users).
* `INTEG_AUTOSTART` must be false in any test using the shared app; real `publish_insight` is exercised only via a fake in tests (never against the simulator).
* Shell issue found while verifying: a stream's `module.ts` pointing at a not-yet-created page file breaks the eager registry (blank app) for everyone using the shared tree.

## 5. Hand-off notes
* **Dashboard/GISDASH:** `GET /alerts/summary`, `GET /outages/active` (affected_asset_ids for overlays), `GET /outages/summary`; WS `alerts` and `events` channels.
* **INTEG:** publish `telemetry.batch` (persisted rows, **not** back-fill) and `source.alarm`/`source.event`; ALERTS calls `publish_insight(...)` (result list) for new High/Critical alerts (setting `alerts.auto_publish_*`).
* **AI/agents:** call `outages.service.affected_breakdown`, `restoration_options`; alerts expose `evidence` + `data_class`; use `alert.raised` bus topic as the trigger for the Overload/Outage workflows.
* **Reports:** `outages.service.report_data`, `reliability`, `faults`; alerts list endpoint with filters.
