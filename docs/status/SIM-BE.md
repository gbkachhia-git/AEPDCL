# SIM-BE status — simulator backend (`simulator/backend`)

_Last updated 2026-11-12. "Verified" lists only things I actually ran; everything else is under "Known gaps"._

## 1. How to run
```powershell
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\devstack.py up          # Postgres :55432 + MQTT :1883 (already up)
cd simulator\backend
$env:SIM_AUTOSTART="true"
%LOCALAPPDATA%\discom-dev\venv-sim-be\Scripts\python.exe -m uvicorn app.main:app --port 8001   # first boot seeds network + users + 7 d history (~25 s)
%LOCALAPPDATA%\discom-dev\venv-sim-be\Scripts\python.exe -m pytest tests -q                    # DB discom_sim_test, MQTT prefix 'discomtest'
%LOCALAPPDATA%\discom-dev\venv-sim-be\Scripts\python.exe -m app.cli generate|history|serve|reset
%LOCALAPPDATA%\discom-dev\venv-sim-be\Scripts\alembic.exe upgrade head                          # baseline migration (verified)
```
**Currently running:** uvicorn on `:8001`, listening PID **17632** (launcher 12012), DB `discom_sim`, `SIM_AUTOSTART=true`, MQTT connected, final code.
Credentials: API key `sim-demo-key-change-me` (read+publish+control); portal users `simadmin|simoperator|simviewer` / `Sim@12345`.
Env vars: see `simulator/backend/.env.example`. README with curl cheat-sheet: `simulator/backend/README.md`.

## 2. Built (RTM: S1–S8; simulator side of X1.2, X1.3, X1.4, A15–A17)
| Area | What exists |
|---|---|
| Network (S2) | seeded generator, default network exactly as contract §10 (10 SS / 30 PTR / 50 feeders / 200 DT / 2 000 meters+consumers / 10 solar / 2 BESS / 25 NO tie switches / 5 capacitor banks), all counts configurable (`PUT /network/config`, `POST /network/generate`), synthetic Ahmedabad coordinates + feeder polylines, equipment sized from simulated peaks |
| Physics (S3,S4) | vectorised engine: category load profiles (res/com/ind shifts/agri windows, weekday/weekend/season), ZIP loads, DT losses, radial backward/forward sweep (R/X per segment), PTR + OLTC with LDC/deadband/delay, capacitor + BESS dispatch, first-order thermal model, clear-sky solar, frequency vs demand imbalance, registers = ∫P dt |
| Scenarios (S5) | all 14, start/pause/resume/stop/expiry, params + severity presets in `GET /scenarios/catalog`, effects applied inside the physics model |
| Switching (S6) | validation by tentative-topology simulation, idempotent commands, log, `alternate-paths`, OMS outage records per DT, AMI last-gasp events, auto-reclose when a fault scenario ends |
| History (S7) | vectorised chunked generator (1/7/30/90 d, 5–60 min), incidents (overload/outage/low-V/transformer failure/comm gaps/solar dip) with events+alarms+outages, job API, accelerated playback |
| Publishing (S8) | REST, MQTT QoS1 (topics §4, retained switch status, heartbeat), WebSocket with filter, global `seq` ring buffer (100 k), NDJSON backfill export |
| External systems | GIS (GeoJSON), SCADA, AMI/MDMS, OMS, Billing (commercial-loss gap), ERP, Asset-Mgmt façades |
| Receivers | `POST /integration/receive-insight` + 7 per-system inboxes + MQTT `ai-insights`↔`ack`, idempotency, SHA-256 checksum, persistence, stats, fault injection (offline/reject_next_n/slow) |
| Security | JWT portal roles (admin/operator/viewer), scoped API keys (read/publish/control), admin CRUD for keys/users, hashed secrets |
| Ops | seeding on empty DB, `SIM_AUTOSTART`, Alembic baseline, Dockerfile, CLI |

## 3. Verified (evidence)
**pytest (latest run): 126 passed, 0 failed (3 min 11 s)**; earlier 116 passed, 0 failed — the table below is the original 99-test breakdown; the follow-ups added restoration/ties (12), WS events/alarms (1), responsiveness (1), export/billing/seed (3) (`pytest tests -v`, 2 min 04 s, real Postgres 16 + real MQTT broker; output kept in `%LOCALAPPDATA%\discom-dev\pytest_final.txt`)
| Module | Tests | Covers |
|---|---|---|
| `test_api_contract.py` | 23 | health/auth/401/403, JWT + API-key lifecycle (deactivation, secrets never listed), default counts, hierarchy 2/4/8/16, sizing rule 45–92 %, topology, envelope + per-type value keys (§3), gapless `seq`, history (15m/1h/1d, honest resolution), NDJSON export, events/alarms cursors, GIS/SCADA/AMI/OMS/Billing/ERP/AssetMgmt |
| `test_physics.py` | 14 | I = S/(√3V), S = √(P²+Q²), pf = P/S exactly; bottom-up chain + losses 0.5–9 %; voltage falls with load; primary voltage non-increasing along feeders; evening peak vs night; agri windows; energy registers monotonic and = ∫P dt; thermal lag/cool-down; solar zero at night & ∝ irradiance; reverse flow; frequency vs imbalance; OLTC in band; tamper gap |
| `test_scenarios.py` | 24 | catalog (14 codes + schemas), validation 422s, each scenario's documented effect **and** restoration after stop (overload DT/PTR, feeder overload, low/high V, feeder outage incl. alarms/OMS/AMI/auto-reclose, DT failure, comm failure suppresses publishing, losses, PF lagging/leading, solar swing, load step, frequency under/over, multi-event, normal), pause/resume/expiry/ramp |
| `test_switching.py` | 10 | isolator-requires-open-breaker, state-change, unknown/not-switchable, **radial no-loop rule**, dry-run, idempotent replay, status publish, sectionaliser open/close, alternate paths, **full restoration**: fault → reclose rejected (no_fault_energization) → isolate → reclose → close tie → all DTs restored, neighbour loading ↑, outages closed with method, PTR failure blocks breaker close |
| `test_receivers.py` | 15 | persisted + read back, checksum = SHA-256 of canonical body, duplicate `message_id` idempotent, 7 inboxes, mismatched inbox 422, validation 422s, 401/403, fault injection offline(503)/reject(500,500,200)/slow, stats, **MQTT insight → stored → ack on `…/ack`** |
| `test_mqtt_ws.py` | 6 | MQTT topics/payload per contract on the real broker, strictly increasing unique `seq`, events/alarms topics, retained status of all 280 switches (25 ties open), WS auth rejection, WS stream with `feeder` filter |
| `test_history_perf.py` | 7 | job → 76 k rows, indexes restored, no duplicate keys, daily profile in history, live registers continue from history, playback (historical timestamps, state restored), performance, 7-day generation |

**Performance** (`tests/perf_report.json`): HT tick avg **82 ms** (max 128 ms); tick incl. 2 000 meters **174 ms**; 7-day history **17.8 s / 538 889 rows**; 1-day job 3.0 s.
**30-day history** (manual script on scratch DB): 2 309 455 rows in 107 s (5 chunks), 0 duplicate keys, 0 register decreases across chunk boundaries, no gaps.
**Manual on the live :8001 server:** feeder-outage scenario → head breaker tripped, p=0 and v=0 on the feeder, 4 OMS outages open, `feeder_outage` alarm; after expiry auto-reclose restored supply and closed outages.
**Alembic:** `alembic revision --autogenerate` baseline → `upgrade head` on an empty DB yields all 20 tables; `alembic check` = no drift.

## 4. Known gaps / deviations (blunt)
* **Docker is not verified.** No Docker on this machine: `Dockerfile` (alembic → serve) and nothing in compose was built or run.
* **PostGIS / TimescaleDB paths untested** (neither extension exists locally). Code tries `CREATE EXTENSION`/`create_hypertable` and degrades silently; the history index drop/rebuild is skipped when Timescale is present.
* **90-day history not run** (30-day verified; 90 d extrapolates to ≈5–6 min and ≈7 M rows). `include_meters=daily|none` paths are implemented but not exercised by a test.
* **MQTT username/password** path exists but was only exercised against the anonymous devstack broker (amqtt, not Mosquitto).
* `PUT /sim/config.timezone` is stored but not applied — profiles always use Asia/Kolkata. `start_time` (virtual clock start) is implemented but untested.
* Meter history is hourly (or daily), not 15-min; AMI `intervals` for `15m` therefore return 1 h.
* Scenario/ramp durations are wall-clock; thermal acceleration (`thermal_speedup`) is a demo aid, documented in the catalog.
* Playback pauses the live loop (single stream of truth) — it does not interleave live + historical messages.
* History generator replaces ALL existing history/events/alarms/outages (documented in API note); live-run events are lost on regeneration.
* Billing months outside AMI coverage return empty lists (default history is 7 days, so only the current month is billable).
* Contract clarifications are logged in `docs/04` §12 (duration semantics, `playback` state, export `seq:0`, extra feeder keys, error envelopes, `SIM_MQTT_PREFIX`).

## 5. Hand-off notes
* **INTEG (main app connectors):** poll `GET /telemetry/stream?after_seq=` (gapless global `seq`; `truncated:true` means you fell behind the 100 k ring) or subscribe `discom/#`; master data via `GET /gis/features`, `/network/assets`, `/billing/consumers`, `/assetmgmt/assets`; backfill with `GET /telemetry/history/export` (NDJSON, deterministic `msg_id` → idempotent upsert on `(asset_id, ts)`); staleness = no new `ts` for an asset (comm-failure scenario stops publishing, `latest` freezes). Outbound: `POST /integration/receive-insight` (verify `checksum`), retries can be demoed with `PUT /integration/receiver-config`. Switching only via `POST /switching/command` (`control` scope, include `approval_ref`).
* **SIM-FE:** scenario forms come from `/scenarios/catalog` (`params[]` + `severity_presets`); list endpoints return `{items,total,limit,offset}`; `/sim/status.state` can be `playback`; `main_app.connected` = an API-key call within 60 s or a WS client.
* **DEVOPS:** env list in `simulator/backend/.env.example`; `SIM_DATABASE_URL` must point at an empty/own DB (it is created if missing); first start needs ~25–40 s before `/health` is ready to serve data (seeding runs in lifespan startup → size the healthcheck `start_period` accordingly, already 120 s in the Dockerfile).

## 6. Follow-up round (2026-11-12) — fixes for SIM-FE / INTEG findings
| # | Issue | Root cause | Fix | Regression test |
|---|---|---|---|---|
| 1 | WS pushed no event/alarm frames | (a) API-triggered events were drained by an immediate "kick" tick whose result was discarded; (b) frame `type` was overwritten by the event's own `type` | lock-guarded outbound queue flushed every 0.2 s; frame = `{"type":"event"/"alarm", flattened fields, "event"/"alarm":{…}, "event_type"/"alarm_type"}`; filter applies to these frames | `test_mqtt_ws.py::test_ws_pushes_event_and_alarm_frames_and_respects_filter` (3 WS clients: unfiltered / `asset_types` / `asset_ids`) |
| 2 | Restored DTs at 0.587 pu | `SW-TIE-025` was 37.7 km (R 20 Ω); sweep diverged (more iterations → 0.24/0.33/0.80) | tie planner (cap 6.5 km, 3 passes, 25 ties / 45 of 50 feeders covered); sweep re-written (load model each pass, per-step damping, constant-Z < 0.8 pu, bounds); `retie` CLI applied to the live DB | `test_restoration_physics.py` (11): plausible band 0.88–1.0, ΔI ≈ S/(√3V) within 15 %, independent R/X-length-flow bracket, budget independence under stress, bounded collapse, tie realism, `retie_network` repair |
| 3 | API stalled during history generation | generator ran as a thread in the API process (GIL/CPU contention) — measured: thread mode p95 150–190 ms, **max 4.4 s**; worker process p95 ≤ 63 ms, max 142 ms | separate lower-priority worker process + watcher thread, 2-day chunks, `history_job` in `/sim/status`, ANALYZE afterwards, startup repair of a missing PK | `test_history_perf.py::test_api_stays_responsive_during_history_generation` (p95 < 500 ms, max < 3 s; measured p95 24/63/32 ms for health/latest/status over a 108 s job) |
| A | export ~500 lines/s | per-row dict mapping + Python JSON | JSON/ts/msg_id built in PostgreSQL, server-side cursor, 5 000-line chunks | `test_export_ndjson_throughput` — measured **10 729 lines/s** (≥ 5 000 asserted) |
| B | billing 23 s cold | no ANALYZE after bulk load + full re-aggregation per page | ANALYZE + cached per-period aggregate | `test_billing_cold_call_is_fast` — measured 0.37 s cold, 0.14 s next page (< 1 s asserted) |
| C | seed 7 → 14 days | — | `SIM_SEED_HISTORY_DAYS` default 14 (configurable); `days=14` allowed in the API | `test_seed_history_default_is_14_days` |
| D | retained switch status delivered twice | not a simulator defect: one retained message per topic (published at start and per change); duplicates come from the amqtt dev broker | none | confirmed: a standalone script subscribing to an unrelated exact topic received all 282 retained messages — the amqtt dev broker replays its whole retained store (and wildcard subscriptions get each twice); simulator publishes each retained status once per change/start |

Notes: **live DB state** — ties `SW-TIE-016…025` removed, `SW-TIE-026…035` added (docs/04 §12); live history is still 7 days (regenerate with `POST /history/generate {"days":14}` — wipes history/events/outages, so not done unasked).
Machine-load caveat: the in-process 7-day generation test now allows 120 s (it measured 17.8 s idle, 53 s while other streams were busy).

**Tie round (2026-11-12):** cap `tie_max_km`=5 (default), 25 ties, longest 4.2 km, 45/50 feeders covered; live DB retie: kept 001–008, removed 009–025, added 026–042 (see docs/04 §12). New test `test_every_tie_restores_with_plausible_voltages_and_bounded_partner_loading` (all 90 tie directions: converged, DTs energised, independent series-impedance bound, ≥ 0.80 pu, partner ≤ 160 %; measured worst 0.838 pu, 12 cases >100 % partner loading). Feeder routes were not re-routed — 90 % coverage was met by planning alone.

**Live server (final):** uvicorn on :8001, PID 2904, latest code, default state (10 substations, running 1×, no scenarios, all switches at original state, 25 ties open, MQTT connected). Tie changes on the live DB: kept SW-TIE-001…008, removed 009…025, added 026…042 (FDR-SS01-01 ↔ FDR-SS01-05 is SW-TIE-038, 0.57 km). Live history is still 7 days (14-day regenerate = `POST /history/generate {"days":14}`; not done unasked because it wipes history/events/outages).

**Register continuity round:** defect measured on the live DB (SQL scan: at the 19:15:04 restart row Δregister 98 kWh vs ∫p·dt 378 kWh on 50 feeders). Fix = catch-up integration on start, per-tick persistence, reconcile-on-load (docs/04 §12). Tests `tests/test_registers.py` (2): whole-range scan of feeders/DTs/substations for negative deltas, grid-aligned Δ = P·Δt (0.5 % on pure history; 15 % after live activity), non-uniform intervals bracketed by the neighbouring powers, no implausible deltas across gaps; boundary history→live ≈ ∫p dt; a 47-min stop gap is integrated; meters monotonic and ≤ 1.3 × own peak per hour. Not done: registers are not back-shifted to match rows from BEFORE a `POST /history/generate` (new base values).

**Energy-balance round:** (1) meters were masked in `p_kw` but not in the register → registers now idle without supply (stored + live tests); (2) DT `energy_kwh` is LV-side so no loss was visible → added `p_input_kw`/`energy_input_kwh`/`loss_kw` (iron ∝V² always while energised + copper ∝I², same `Pl` as the power flow), meters made ZIP-consistent with the DT, meter rows aligned to clock hours. `tests/test_energy_balance.py` (4): outage windows in stored history (meters/DT p=i=0, registers frozen), live outage, 24 h per-DT balance for ≥150 DTs (±12 % + 1 kWh of modelled iron+copper; Σ meters/out ∈ [0.90,1.0]), feeder − Σ DT input ∈ [0,5 %], engine identity.

**Voltage-baseline + balance round:** DT off-load taps (`network/taps.py`, `calibrate-taps` CLI, applied on seed) and OLTC unchanged; `tests/test_voltage_baseline.py` (4). DT balance: model was right (∫loss_kw = iron(V²)+copper(S²) exactly); scatter was simulated independent measurement noise → HV power derived from LV power + modelled loss; test tolerance ±1 % + 0.5 kWh.

**Final state (2026-11-12):** full simulator suite **126 passed, 0 failed** in one clean run (191 s; `pytest_final9.txt`; the last run's only failure was a test race in the WS filter test — it now waits for the `subscribed` ack). Live DB: `calibrate-taps` applied (IDs unchanged; tap histogram −2.5 %:27, 0:116, +2.5 %:50, +5 %:7), :8001 restarted in default state, 14-day history regenerated. Measured on live history at 03:30 and 20:30 IST over 13 days (200 DTs / 2000 meters): DT <0.95 pu 0 (peak: 1 on 2 of 13 days), >1.05 pu 0–2 at night; meters <0.95 pu 0–21 at peak (≤1 %), 0–1 at night, >1.05 pu 0–11 at night, 0 at peak; active alarms 0–2 (was ≈83), live now 0.
