# 04 — Simulator ⇄ Main-app Interface Contract (authoritative)

Simulator API base: `http://localhost:8001/api/v1` · WS `ws://localhost:8001/ws/telemetry` · MQTT `localhost:1883`.
SIM-BE owns `/openapi.json`. If implementation and this document disagree, **this document wins** unless the change is recorded in §12 *Change log* (append-only, with date + reason).
Clients (SIM-FE, INTEG) must ignore unknown fields (forward-compatible).

## 1. Authentication
* **Portal users** (SIM-FE): `POST /auth/login {username,password}` → `{access_token, token_type:"bearer", expires_in, user:{id,username,role}}`. `Authorization: Bearer <jwt>`. Roles: `sim_admin` (all), `sim_operator` (run/scenarios/switching/history), `sim_viewer` (read-only). Seeded: `simadmin / Sim@12345`, `simoperator / Sim@12345`, `simviewer / Sim@12345`. `GET /auth/me`.
* **External systems** (main app): header `X-API-Key: <key>`; scopes `read` (GET master/telemetry/events), `publish` (receive-insight), `control` (switching, scenarios). Default seeded key (env `SIM_API_KEY`, default `sim-demo-key-change-me`) holds all three scopes; extra keys manageable at `/admin/api-keys` (CRUD, sim_admin only; key shown once).
* Every endpoint accepts either credential type except `/auth/*`, `/health`. 401 on missing/invalid, 403 on insufficient scope/role.

## 2. Message envelope (identical over MQTT, WS and REST)
```json
{
  "msg_id": "uuid4",
  "seq": 1048576,                 // GLOBAL, strictly increasing int64 per simulator instance (all telemetry/status messages). Gaps ⇒ lost messages, repeats ⇒ duplicates.
  "ts": "2026-11-11T14:35:05Z",   // measurement time on the SIM clock (may differ from wall clock when speed≠1 or during history replay)
  "emitted_at": "2026-11-11T14:35:05.120Z",  // wall clock
  "source": "SIM-SCADA",          // SIM-SCADA | SIM-AMI | SIM-DER | SIM-SWITCH
  "asset_id": "FDR-SS01-01",
  "asset_type": "feeder",
  "quality": "good",              // good | suspect | bad | stale
  "retained": false,
  "values": { ... }               // §3
}
```
Communication failure = the simulator **stops publishing** for the target assets (plus emits an event); the main app must infer staleness from `last_seen` (configurable `stale_after_s`, default 120 s). Quality `suspect` is used for spikes/noise injected by scenarios.

## 3. `values` by `asset_type` (names and units are fixed)
Common electrical keys: `v_r,v_y,v_b` (V, phase–neutral) · `v_ll_kv` (kV avg line–line) · `v_pu` (pu of nominal) · `i_r,i_y,i_b` (A) · `i_avg_a` · `freq_hz` · `p_kw` · `q_kvar` · `s_kva` · `pf` (0–1 magnitude) · `energy_kwh` (cumulative) · `energy_kvarh` (cumulative) · `demand_kw` (15-min rolling avg) · `thd_v_pct` · `thd_i_pct` · `loading_pct` · `comm_ok` (bool).

| asset_type | keys (in addition to nothing else) |
|---|---|
| `substation` | `v_ll_kv` (11 kV bus avg), `v_pu`, `freq_hz`, `p_kw`, `q_kvar`, `s_kva`, `pf`, `energy_kwh`, `loading_pct` (Σ feeder S ÷ Σ in-service PT rating), `bus_voltages_kv` {`BUS-SS01-33`:…,`BUS-SS01-A`:…} |
| `power_transformer` (`PTR-…`) | `v_ll_kv` (LV), `v_hv_kv`, `v_pu`, `i_r,i_y,i_b`, `p_kw`, `q_kvar`, `s_kva`, `pf`, `loading_pct`, `temp_c` (top-oil), `winding_temp_c`, `tap_pos`, `energy_kwh` |
| `feeder` | all common keys; `loading_pct = I_avg ÷ rated_a`; `thd_*`; `energy_kwh`; `demand_kw` |
| `distribution_transformer` (`DT-…`) | `v_hv_kv` (primary), `v_r,v_y,v_b`(secondary V), `v_pu`, `i_r,i_y,i_b`, `i_unbalance_pct`, `p_kw`, `q_kvar`, `s_kva`, `pf`, `loading_pct`, `temp_c` (oil), `energy_kwh` |
| `smart_meter` | `v_r,v_y,v_b` (or single-phase `v_r`), `i_r,i_y,i_b`, `p_kw` (instantaneous demand), `q_kvar`, `pf`, `energy_kwh` (active import cumulative), `energy_kvarh`, `demand_kw`, `comm_ok`, `supply_ok` (bool, last-gasp when false) |
| `solar_pv` | `p_kw`, `q_kvar`, `irradiance_wm2`, `module_temp_c`, `ambient_temp_c`, `availability_pct`, `energy_kwh` (generated), `v_ll_kv`, `status` |
| `bess` | `p_kw` (+discharge/−charge), `q_kvar`, `soc_pct`, `mode` (`charging|discharging|idle`), `energy_kwh` (cumulative discharged), `energy_charged_kwh`, `temp_c` |
| `switch`/`circuit_breaker`/`isolator` (status msgs on `discom/switch/{id}/status`) | `state` (`open|closed`), `trip` (bool), `operated_by`, `reason` |

## 4. MQTT (QoS 1; broker auth optional in dev, username/password in Docker via env)
| Topic | Payload |
|---|---|
| `discom/substation/{id}/telemetry` | envelope |
| `discom/feeder/{id}/telemetry` | envelope |
| `discom/transformer/{id}/telemetry` | envelope (PTR and DT ids; discriminate on `asset_type`) |
| `discom/meter/{id}/telemetry` | envelope |
| `discom/solar/{id}/telemetry`, `discom/bess/{id}/telemetry` | envelope |
| `discom/switch/{id}/status` | envelope (retained=true) |
| `discom/events` | event (§6) |
| `discom/alarms` | alarm (§6) |
| `discom/ai-insights` | **inbound to simulator** from main app: insight message (§9); simulator stores it exactly like the REST receiver and replies on `discom/ai-insights/ack` with the ack object |
| `discom/sim/status` | retained sim status heartbeat every 10 s |

Publish cadence (configurable in `sim_config`): substations/PTs/feeders/DTs/DER every `tick_s` (default 5 s of *wall* time, representing `tick_s × speed` sim-seconds); meters every `meter_interval_s` (default 60 s wall). `seq` increments per message.

## 5. REST endpoints
All list endpoints support `?limit=&offset=` (default 100, max 1000) unless stated. JSON bodies.

**Health / status**
* `GET /health` (no auth) → `{status:"ok", version, time}`
* `GET /sim/status` → `{state:"stopped|running|paused", sim_time, wall_time, speed, tick_s, meter_interval_s, mqtt:{connected,host,published_total,last_publish_at}, ws_clients, counts:{substations,feeders,power_transformers,distribution_transformers,meters,consumers,solar,bess,switches}, totals:{demand_kw,demand_kvar,generation_kw,active_alarms,active_outages,active_scenarios}, main_app:{last_api_call_at,last_ingest_seen_at,connected}}` (`main_app.connected` = an authenticated external API call or MQTT subscriber seen in last 60 s)
* `POST /sim/start|pause|resume|stop` (`control`/operator) → status
* `POST /sim/speed {factor}` (0.1–3600) ; `PUT /sim/config {tick_s, meter_interval_s, start_time?, timezone, noise_level, …}` ; `GET /sim/config`

**Network (master data / "GIS+Asset" truth)**
* `GET /network/config` / `PUT /network/config` — counts & params (regions, zones, circles, divisions, subdivisions_per_division, substations, power_transformers_per_substation, feeders, distribution_transformers, meters, consumers, solar, bess, category_mix{residential,commercial,industrial,agricultural}, centre_lat, centre_lon, radius_km, seed)
* `POST /network/generate {config?, confirm:true}` — (re)generate the network deterministically from `seed`; stops sim; returns counts. Destructive (history cleared) ⇒ requires `confirm`.
* `GET /network/assets?type=&parent_id=&substation_id=&feeder_id=&q=` ; `GET /network/assets/{asset_id}` (incl. `upstream`, `downstream[]`, attrs, lat/lon, rated values, switch state)
* Typed shortcuts: `GET /substations`, `/feeders`, `/transformers` (both PTR and DT; `?kind=power|distribution`), `/meters`, `/consumers`, `/der` (solar+bess+wind)
* `GET /network/topology` → `{nodes:[{asset_id,asset_type,…}], edges:[{from,to,type:"feeds|switch|tie",state:"closed|open",normally_open}]}`
* `GET /network/hierarchy` → nested tree **DISCOM → Region → Zone → Circle → Division → Sub-division → Substation** (with counts; see §12 2026-12-13). Org nodes: `{unit_id,name,level,level_label,children[],substations[],substation_count,feeders,distribution_transformers}` (the substation lists are non-empty only on sub-division nodes); the root also has `level_labels`.

**Telemetry**
* `GET /telemetry/latest?asset_type=&asset_id=&substation_id=&feeder_id=` → `{items:[envelope], as_of_seq}` (latest per asset)
* `GET /telemetry/stream?after_seq=<n>&limit=1000&asset_type=` → `{items:[envelope ordered by seq], next_seq, truncated}` (incremental polling; ring buffer ≥ 100 000 messages)
* `GET /telemetry/history?asset_id=&from=&to=&resolution=raw|5m|15m|1h|1d&fields=p_kw,v_pu` → `{asset_id, resolution, points:[{ts, ...values}]}`
* `GET /telemetry/history/export?asset_types=feeder,transformer,substation&from=&to=&resolution=15m&format=ndjson` → streamed NDJSON of envelopes (bulk backfill; meters only at `1h`/`1d`)

**Events & alarms**
* `GET /events?since_id=&type=&asset_id=&severity=&limit=` → `{items:[event], next_since_id}`
* `GET /alarms?state=active|cleared|all&severity=&asset_id=&limit=` ; `POST /alarms/{id}/ack` (simulator-side SCADA ack)

**Scenarios** (`control` scope)
* `GET /scenarios/catalog` → `[{code,name,description,target_types[],requires_target,default_duration_s,severity_levels:["low","medium","high","critical"],params:[{key,label,type:"number|string|boolean|select",default,min,max,unit,options?}]}]` (UI builds forms from this)
* `POST /scenarios/start {code, target_asset_id|null, severity, duration_s|null, params:{}}` → `{scenario_id, state:"running", started_at, effect_summary}` (`duration_s:null` = until stopped)
* `POST /scenarios/stop {scenario_id}` (also `{all:true}`) ; `POST /scenarios/{id}/pause|resume|stop` ; `GET /scenarios?state=active|all` ; `GET /scenarios/{id}` (incl. live effect metrics)
* Effects are applied **inside the physics model** so that telemetry stays electrically consistent (see §8). Scenarios auto-expire at `duration_s` and restore the baseline.

**Switching** (`control` scope)
* `POST /switching/command {command_id?, asset_id, action:"open|close", requested_by, reason?, approval_ref?, dry_run?:false}` →
  `{command_id, status:"executed|rejected|simulated", asset_id, new_state, reasons:[…], validation:[{rule,passed,message}], affected_assets:[…], restored_assets:[…], de_energized_assets:[…], executed_at}`
  Validation rules (all enforced): asset exists and is a switchable type · idempotent (already in state ⇒ `rejected` with reason) · isolators may only be operated with their breaker open · closing onto a faulted section is rejected until the fault is cleared · closing a **tie** (normally-open) switch is rejected if both sides are energised and not in an approved loop (radial rule) · closing a tie that would overload the alternate source is allowed but flagged `warning` in `validation` · opening a breaker under load is allowed for breakers, rejected for isolators/load-break-switches flagged `no_load_only`.
* `GET /switching/log?limit=` · `GET /switching/switches?feeder_id=&substation_id=` (state of all switchable assets) · `GET /switching/alternate-paths?feeder_id=` → candidate tie switches with spare capacity estimate (helps both operator and restoration agent).
* Executed commands publish an event (`type:"switching"`) and a retained status message.

**History generation / playback** (`control`)
* `POST /history/generate {days:1|7|30|90, resolution_min:15, include_meters:"hourly|daily|none", seed?}` → `{job_id}` · `GET /history/jobs/{id}` (`state, progress_pct, rows_written`) · `GET /history/coverage` → `{from,to,rows}`
* `POST /history/playback {from, to, speed_minutes_per_minute:15}` replays stored history **as live messages** (flagged `ts` = historical); `POST /history/playback/stop`.
* History honours daily/weekly/seasonal profiles and includes historical scenarios (a configurable number of random past incidents) so analytics are meaningful.

**External-system façades** (read-only; `read` scope) — these are the "existing DISCOM systems" the main app integrates with
| System | Endpoints |
|---|---|
| GIS | `GET /gis/features?type=&bbox=` → GeoJSON FeatureCollection (points for stations/DTs/meters/DER/switches, LineStrings for feeders) ; `GET /gis/layers` |
| SCADA | `GET /scada/points` (tag catalogue: asset_id→measurement→unit) ; `GET /scada/latest` ; `GET /scada/alarms` |
| AMI/MDMS | `GET /ami/meters` ; `GET /ami/readings?since=&meter_id=&limit=` (interval energy) ; `GET /ami/meters/{id}/intervals?from=&to=&interval=15m|1h|1d` ; `GET /ami/events` (last-gasp, tamper, comm loss) |
| OMS | `GET /oms/outages?state=open|restored|all&since=` ; `GET /oms/outages/{id}` (affected DTs, consumers, start/end, cause, crew status) |
| Billing/CIS | `GET /billing/consumers` (category, tariff, connected_load_kw, dt_id, feeder_id, meter_id) ; `GET /billing/bills?month=YYYY-MM` (billed_kwh per consumer — intentionally includes commercial-loss gap vs metered supply for loss analytics) |
| ERP | `GET /erp/work-orders?status=` ; `GET /erp/materials` |
| Asset-Mgmt | `GET /assetmgmt/assets` (nameplate, install date, manufacturer) ; `GET /assetmgmt/maintenance` |

**Receivers (inbound from main app — "external SCADA/OMS/GIS/MDMS")** (`publish` scope)
* `POST /integration/receive-insight` (generic; body §9) → ack
* Per-system aliases: `POST /scada/inbox`, `/oms/inbox`, `/gis/inbox`, `/ami/inbox`, `/erp/inbox`, `/assetmgmt/inbox`, `/billing/inbox` (set `target_system` implicitly)
* `GET /integration/received?target_system=&kind=&asset_id=&since=&limit=` · `GET /integration/received/{receipt_id}` · `GET /integration/stats` (counts per system, last received, rejected, avg latency)
* `PUT /integration/receiver-config {mode:"normal|reject_next_n|offline|slow", n?, delay_ms?}` — fault injection so retry/back-off can be demonstrated (offline ⇒ 503; reject ⇒ 422/500).
* All received messages persisted in `received_insights` and visible in the portal.

**Admin** (`sim_admin`): `/admin/api-keys` CRUD, `/admin/users` CRUD.

## 6. Event & alarm objects
```json
{"event_id": 4711, "ts": "…Z", "type": "scenario_started|scenario_stopped|switching|outage_started|outage_restored|equipment_fault|comm_failure|comm_restored|overload_started|overload_cleared|sim_state|history_job",
 "severity":"info|warning|major|critical","asset_id":"FDR-SS01-01","asset_type":"feeder","title":"…","details":{…}}
{"alarm_id": 900, "raised_at":"…Z","cleared_at":null,"state":"active|cleared","asset_id":"DT-0042","asset_type":"distribution_transformer",
 "type":"overload|overvoltage|undervoltage|frequency_deviation|power_factor|comm_failure|feeder_outage|transformer_failure|abnormal_losses|high_temperature",
 "severity":"warning|major|critical","value":118.2,"threshold":100,"unit":"%","message":"…","acked":false}
```
`event_id` and `alarm_id` are monotonically increasing integers (cursor-friendly). Simulator alarm thresholds are its own SCADA thresholds (configurable in `sim_config`); the main app runs its **own** alert engine independently and treats these as source alarms (`source:"SCADA"`).

## 7. WebSocket `/ws/telemetry?token=<jwt>|api_key=<key>`
Server→client frames: envelope JSON (same as MQTT), plus `{"type":"event",…}` / `{"type":"alarm",…}` / `{"type":"status",…}`. Client→server: `{"action":"subscribe","asset_types":["feeder"],"asset_ids":[…]}` (optional filter; default all). Heartbeat ping every 20 s.

## 8. Physics requirements (SIM-BE must satisfy; tests required)
* **Bottom-up**: meter demand (category profile × connected load × diversity × correlated noise × scenario multiplier) → DT secondary load → add DT copper/iron losses → feeder = Σ DT primary + line I²R losses → substation/PT = Σ feeders + PT losses. **No independent random numbers for correlated quantities.**
* Per-phase: `P = √3·V_LL·I·pf` (3-φ) ; `S = √(P²+Q²)` ; `I = S/(√3·V_LL)` ; per-phase values from phase imbalance factor (DTs carry realistic 2–8 % imbalance; THD correlated with non-linear/industrial share).
* Voltage: slack = grid 33 kV bus (≈1.0 pu ± slow variation) → PT with OLTC (taps ±10 %, 1.25 %/step, dead-band control targeting 1.0 pu @ 11 kV bus) → feeder voltage via radial backward/forward sweep using conductor R/X per km & lengths (`ΔV ≈ (R·P + X·Q)/V`) → DT secondary = primary × tap ratio − DT drop → meter voltage = DT secondary − LT drop. Heavier load ⇒ lower voltage (verified by test).
* Frequency: 50 Hz ± small system-wide drift correlated with total demand/generation imbalance (scenario `frequency_deviation` perturbs it).
* Temperature: DT/PT oil temp from a first-order thermal model driven by loading² and ambient (IEEE C57.91-style top-oil rise) — rises/falls with a time constant; never random.
* Solar: `P = P_rated · (G/1000) · (1 − γ(T_mod−25)) · availability · inverter_eff` with clear-sky irradiance from solar geometry at the site lat/lon + cloud factor (AR(1) process); zero at night. Reverse flow shows up as negative net feeder/DT P when solar > local load.
* BESS: charges from surplus solar / off-peak, discharges at evening peak; SoC integrates power with efficiency.
* Energy registers (`energy_kwh`) are integrals of `p_kw` over **sim time**; monotonic non-decreasing (reset only on regenerate).
* Load profiles: residential (morning + evening peak, night trough), commercial (daytime plateau), industrial (configurable shifts, flat), agricultural (irrigation windows, seasonal multiplier); weekday/weekend and seasonal factors; plus festival/special-day multiplier (config).
* Equipment sizing at generation: choose standard sizes (DT {100,160,200,315,400,500,630,1000} kVA; PTR {5,8,10,12.5,16,20} MVA; conductor library with ampacity & R/X per km) so base-case peak loading ∈ [45 %, 92 %]; a few assets naturally reach warning (80–90 %) at evening peak.
* Each of the default-network "consumers" is a bulk **service connection cluster** (residential society 20–80 kW connected, commercial 25–120 kW, industrial 80–400 kW, agricultural pump cluster 15–60 kW).
* Normally-open **tie switches** between neighbouring feeders (same or adjacent substation) enable restoration; radial operation is enforced.
* Feeder outage ⇒ head breaker trips: downstream DT/meters lose supply (`supply_ok=false`, V≈0, I=0), outage records (OMS) created per DT with affected consumers; closing a valid tie + isolating faulted section restores supply through the alternate feeder (its loading rises accordingly).
* All locations are **synthetic** (around Pune by default: centre 18.5204 N, 73.8567 E, radius ≈ 25 km; configurable via `centre_lat/centre_lon/radius_km`) — expose `synthetic:true` in asset attrs and show a disclaimer in the portal.

## 9. Insight (main → simulator) message & acknowledgement
Request body of `POST /integration/receive-insight` (and per-system inboxes):
```json
{
  "message_id": "uuid4",              // idempotency key — duplicate message_id ⇒ 200 with the original receipt (duplicate:true), not stored twice
  "correlation_id": "uuid|null",      // e.g. agent run id
  "target_system": "SCADA|OMS|GIS|MDMS|ERP|ASSET|BILLING",
  "kind": "alert|overload_prediction|fault_detection|voltage_violation|power_loss|asset_health|recommendation|agent_report|restoration_plan",
  "severity": "info|low|medium|high|critical",
  "asset_id": "DT-0042", "asset_type":"distribution_transformer",
  "title": "…", "summary": "…",
  "recommendation": {"actions":[{"type":"…","detail":"…"}], "expected_impact":{…}},
  "evidence": {…}, "data_class":"ai_inferred|calculated|forecast",
  "generated_at":"…Z", "generated_by":"agent:grid_monitoring",
  "approved_by":"operator1|null", "approval_ref":"APR-…|null",
  "schema_version":"1.0"
}
```
Success `200`/`202`: `{"ack":true,"receipt_id":"RCP-20261111-000123","message_id":"…","target_system":"…","stored":true,"duplicate":false,"received_at":"…Z","checksum":"sha256:…","latency_ms":3}` — `checksum` = SHA-256 of the canonical JSON of the received body, so the sender can verify the receiver stored what was sent. Validation failure ⇒ `422` with field errors; auth failure `401/403`; receiver fault-injection ⇒ `503`/`500`/`422`. Over MQTT the same body goes to `discom/ai-insights` and the same ack JSON (plus `message_id`) is published on `discom/ai-insights/ack`.

## 10. Default network (all configurable via `/network/config`)
1 DISCOM · 1 region (`R1`) · 2 zones · 4 circles · 8 divisions · 16 sub-divisions · 10 substations (SS01–SS05 in Z1, SS06–SS10 in Z2) — MSEDCL-style hierarchy with placeholder unit names from the names file (§12 2026-12-13), centred on Pune · 30 PTRs (3/substation: sections A,B,C with 2/2/1 feeders) · 50 feeders · 200 DTs · 2 000 meters = 2 000 consumers (10 per DT) · 10 solar (rooftop/ground, attached at feeder or DT level) · 2 BESS (at substations) · ≈25 normally-open tie switches · per-feeder head breaker + isolator, sectionalising switches between DTs · 11 kV capacitor bank at ~½ of substations.

## 11. Seeded data requirement
On first start (empty DB) the simulator auto-generates the default network, seeds users/API key, and **generates 7 days of history** at 15 min (meters hourly) plus a handful of historical incidents, then starts in `stopped` state unless `SIM_AUTOSTART=true` (default **true** in compose so the stack is live immediately).

## 12. Change log (append-only)
* 2026-11-11 — initial contract.
* 2026-11-11 (SIM-BE) — clarifications made while implementing; none removes or renames anything above:
  * `duration_s` in `POST /scenarios/start` is **wall-clock seconds** (null = until stopped). `ramp_s`/`period_s` params are wall-clock too.
  * `GET /sim/status.state` may also be `"playback"` while a history playback is running (previous state is restored afterwards); `playback` object added to the status.
  * `GET /telemetry/history/export` envelopes carry `"seq": 0` and `"historical": true` (history has no live sequence); `msg_id` is a deterministic uuid5 of `asset_id|ts` so backfills are idempotent.
    Playback messages carry `"playback": true` and live seq numbers.
  * Meters are stored at `include_meters` resolution (hourly default) — `GET /telemetry/history` reports the **actual** `resolution` and never up-samples; HT assets are 15 min.
  * Extra (additive) keys: feeder values include `v_min_pu`, `v_end_kv`, `loss_kw`, `loss_line_kw`, `loss_dt_kw`, `loss_pct`; `energy_export_kwh` on load-side assets (reverse-flow register; `energy_kwh` stays monotonic import).
  * `GET /events` / `GET /alarms` return newest-first unless `since_id` is given (then ascending cursor); both return `next_since_id`. List endpoints return `{items,total,limit,offset}`.
  * Receiver errors use HTTP status + body `{"ack":false,"error":…,"status":…}` (422 validation list, 503 offline, 500 reject_next_n). The checksum is
    `sha256:` + SHA-256 of `json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` of the body **as received** (aliases: without the implicit `target_system`).
  * `POST /switching/command` always answers HTTP 200 with `status: executed|rejected|simulated`; a repeated `command_id` returns the stored result with `idempotent_replay: true`.
  * `PUT /sim/config.timezone` is stored but load profiles always use Asia/Kolkata (fixed UTC+05:30).
  * New optional env `SIM_MQTT_PREFIX` (default `discom`, i.e. the contract topics) exists solely to isolate parallel test runs from a live simulator.
* 2026-11-12 (SIM-FE, verified against the running SIM-BE on :8001 with the portal UI + `simulator/frontend/tools/contract-smoke.mjs` 24/24):
  * MISMATCH: `/ws/telemetry` (§7) sends only `hello`, telemetry envelopes and `status` frames (every ~10 s). **No `{"type":"event"}` or `{"type":"alarm"}` frames are ever pushed** (observed over a 20 s window while a scenario was started and stopped: 1 hello, 1208 telemetry, 2 status, 0 event/alarm; the events were created, they are visible via `GET /events` as ids 107-110). The portal therefore polls `/events` and `/alarms` every 5-6 s; consumers that rely on the WebSocket for events (e.g. the main app's INTEG stream) will miss them.
  * MISMATCH (suspected physics defect, SIM-BE to confirm): restoring `FDR-SS01-01` through tie `SW-TIE-025` (with `CB-SS01-01` open) put the restored DTs at a steady **~0.587 pu** (DT-0001, unchanged after 10 s) and the neighbour `FDR-SS06-01` showed `v_min_pu` 0.588 while its head was ~1.01 pu at 71 % loading. A hand estimate for ~2.3 MVA over ~12 km of ACSR Rabbit gives roughly 8-11 % drop, not ~41 %. DT-0001 returned to 0.993 pu as soon as the original topology was restored (tie open, breaker closed). Reproduce: open `CB-SS01-01`, close `SW-TIE-025`, read `GET /telemetry/latest?asset_id=DT-0001` and `FDR-SS06-01`.
  * Observation: while `POST /history/generate` runs (about 3 min for 1 day on a loaded machine) the simulator is stopped and `GET /sim/status`, `/history/coverage` etc. frequently time out (several 8-10 s curl timeouts in a row). Clients (the main app backfill, the portal) should expect a multi-minute unavailability window; consider answering `/sim/status` from memory during the job.
  * Documentation gaps (not defects; the portal handles all of these): `GET /network/config` answers `{config, defaults, counts}` and `PUT` takes the flat config (unknown keys -> 422, `consumers` is forced to `meters`); `GET /auth/me` answers `{kind, name, role, scopes}` (no `username`); `GET /switching/alternate-paths` answers `{feeder_id, paths:[{tie_switch_id, tie_state, neighbour_feeder_id, neighbour_substation_id, neighbour_energised, neighbour_loading_pct, spare_capacity_kva, restorable_dts[], restorable_load_kva, feasible, would_overload, notes}]}`; `GET /integration/stats` answers `{total_received, total_rejected, per_system:{SYS:{received, rejected, last_received_at, avg_latency_ms}}}`; `GET /sim/status.mqtt.last_publish_at` is **epoch seconds** (float), scenario items carry `started_at_wall` (epoch s), `remaining_s`, `elapsed_s`; `GET /scenarios/catalog` adds `severity_presets` and per-param `from_severity`/`help` (params not supplied by the caller are resolved as default < severity preset); `GET /history/jobs/{id}` states are `queued|running|done|failed` and ids look like `HJOB-xxxxxxxx`; users and API keys are updated with **PATCH** (`{role|active|password}` / `{active|scopes}`) and list items use `active`, not `is_active`; `GET /switching/log` items nest the validation under `result`.
* 2026-11-12 (SIM-BE) — fixes for SIM-FE MISMATCH entries and INTEG findings (all covered by regression tests, see docs/status/SIM-BE.md):
  * **FIXED — WS events/alarms (§7).** `/ws/telemetry` now pushes `{"type":"event",…}` and `{"type":"alarm",…}` frames (two bugs: API-triggered events were swallowed by an
    immediate tick whose result was discarded; and the frame's `type` was overwritten by the event's own `type`). Frame shape: top-level `type` = `"event"`/`"alarm"`, all
    event/alarm fields flattened beside it **except** `type`, the full object under `event`/`alarm`, and the original type as `event_type`/`alarm_type`. Delivery ≤ ~200 ms.
    The subscribe filter applies to them: `asset_types`/`asset_ids` match the event's/alarm's asset; asset-less ones (e.g. system frequency alarm) only reach unfiltered clients.
  * **FIXED — restoration voltages (D3).** Root causes: (1) `SW-TIE-025` was a **37.7 km** tie (R = 20 Ω): the greedy pairing linked leftover feeders at any distance;
    (2) the radial sweep did not converge for stressed feeders and returned an arbitrary iterate (0.587 pu; with more iterations it diverged). Now: ties are capped at
    `tie_max_km` = 5 km and planned in 3 passes (end-to-end / mid-feeder / isolated feeders, never within one supply section) → still 25 ties, 45/50 feeders covered;
    the solver iterates to 2e-5 pu with per-step adaptive damping, constant-impedance load below 0.8 pu and bounded voltages (`solver.converged` reported; log warning otherwise).
    Restoring `FDR-SS01-01` via its tie now gives DT voltages 0.93–0.96 pu and the neighbour's current rises by S/(√3·V).
    **Network change on the live DB (in-place `python -m app.cli retie`):** ties `SW-TIE-016…025` (7–38 km) were REMOVED; short ties were ADDED (SUPERSEDED by the 5 km update below: final live state = kept 001…008, removed 009…025, added 026…042). Everything else (assets, history, events) is untouched — consumers that cached
    the topology (INTEG/main DB) should re-sync switches/connections. Fresh installs numbering is simply 001…025.
  * **FIXED — API stall during history generation.** `POST /history/generate` now runs the generator in a separate lower-priority worker process (not a thread of the API process,
    which contended for the GIL/CPU: measured worst-case 4.4 s for `/telemetry/latest`); with the worker, p95 ≤ 63 ms, max 142 ms during a 7-day job. `/sim/status` gains
    `history_job` (`{job_id,state,pid,days}` or null); chunk commits are 2 days; the table is ANALYZEd afterwards. The simulator is still stopped while a job runs.
  * **FIXED — `/telemetry/history/export` speed:** ~500 → ~10 700 lines/s (JSON, timestamp and msg_id are built in PostgreSQL, server-side cursor, 5 000-line chunks). `msg_id` is now
    `md5(asset_id|ts)` formatted as a UUID (still deterministic/idempotent; no longer a uuid5).
  * **FIXED — `/billing/bills`:** 23 s cold → 0.37 s (ANALYZE after bulk load + cached per-meter metered-energy aggregate keyed by period and newest history timestamp).
  * **CHANGED — default seed history is now 14 days** (`SIM_SEED_HISTORY_DAYS`, still configurable; first start ≈ 35-45 s on an idle machine).
  * **Info — retained `…/switch/{id}/status`:** each retained topic is published once per state change (and once per simulator start); the simulator holds one retained message per
    topic, so a subscriber that sees it twice is seeing the pure-python dev broker (amqtt) behaviour (it also mis-routes unrelated retained topics to wildcard subscriptions).
  * **UPDATE (tie cap now 5 km, config key `tie_max_km`, default 5.0; was briefly `tie_max_length_km`/6.5):** still 25 ties (≈ `tie_fraction` × feeders), longest 4.2 km, **45/50 feeders (90 %)
    have a tie ≤ 5 km** (planned nearest-first: end-to-end, then closest DT pair, then isolated feeders; never within one supply section; deterministic for a given seed).
    **Tie switch IDs that change on the live DB (in-place `retie`):** KEPT `SW-TIE-001…008`; REMOVED `SW-TIE-009…025`; ADDED `SW-TIE-026…042` (continuing numbering, no ID is re-used).
    Fresh installs are numbered 001…025 sequentially. On the live DB `FDR-SS01-01` is tied to `FDR-SS01-05` through `SW-TIE-038` (0.57 km); the full list of new ties (id: feeders, km): 026 SS02-02/03 0.51 · 027 SS07-01/05 0.70 · 028 SS04-02/03 0.74 · 029 SS10-02/03 1.04 · 030 SS09-02/03 1.04 · 031 SS10-04/05 1.04 · 032 SS05-02/03 1.06 · 033 SS06-02/03 1.10 · 034 SS08-02/03 1.14 · 035 SS07-02/03 1.34 · 036 SS03-02/03 1.35 · 037 SS04-04/05 1.40 · 038 SS01-01/05 0.57 · 039 SS09-04/05 0.64 · 040 SS08-01/05 0.79 · 041 SS05-01/04 1.04 · 042 SS10-01/05 1.13. Re-sync = upsert assets/connections by `asset_id` and delete the removed tie IDs.
    New alternate-path semantics unchanged; documented limit: back-feeding any tied feeder at evening peak keeps DT voltages ≥ 0.80 pu (worst 0.838) and the partner ≤ 160 % of rating
    (12 of 90 cases exceed 100 % — `alternate-paths` reports `would_overload`). Test: `test_every_tie_restores_with_plausible_voltages_and_bounded_partner_loading`.
* 2026-11-12 (SIM-BE) — **FIXED: energy-register discontinuities (DASH).** Cause: whenever the simulator was stopped/restarted, `sim_time` jumped to wall-clock without integrating the elapsed time
  (register advanced ~98 kWh where ∫p·dt = 378 kWh), and registers were restored from a snapshot up to 60 s stale. Now: (1) `start()` runs a vectorised **catch-up** that integrates the gap in
  15-min steps and stores the aligned rows (so history→live and stop/restart gaps are continuous: Δregister = ∫P dt); (2) registers + clock are persisted every ~4 s; (3) on load each register
  is `max(saved, last stored history value)`, so it never falls below stored/published data. `energy_kwh`, `energy_export_kwh`, `energy_kvarh` stay monotonic. Rows persisted by the live loop keep
  the timestamp of the tick that crossed the 15-min boundary (e.g. 12:15:03), so only grid-aligned history/catch-up rows satisfy Δregister = P·Δt exactly; others are ∫ of 5-s ticks.
  After `POST /history/generate` the registers start from the generated history's end (note: a regeneration restarts the cumulative registers from new base values — re-backfill, don't mix with older rows).
* 2026-11-12 (SIM-BE) — **FIXED: energy-balance consistency (ANALYTICS).**
  * **Meters register only while supplied.** `energy_kwh`/`energy_kvarh` of a meter previously kept integrating its physical load while the DT/feeder had no supply (only the published `p_kw` was masked). Now the
    register (and the demand average) uses the same supply mask: during an outage `p_kw`=0, `i_*`=0, `supply_ok=false` and the register is frozen; DT and feeder registers were already masked. Meters also now register the
    voltage-dependent (ZIP) load the DT sees, so Σ meters (physical) == DT output.
  * **DT input-side values (additive).** `distribution_transformer` gains `p_input_kw` (HV/primary-side power = LV output + losses), `energy_input_kwh` (its register) and `loss_kw` (instantaneous modelled loss =
    iron loss `pfe·V²` whenever energised + copper loss `pcu·(S/S_rated)²`, the same `Pl` the power flow uses; includes the `high_technical_losses` scenario multiplier). `energy_kwh`/`p_kw` stay LV-side deliveries
    (∫p_kw dt unchanged). New nullable columns in `telemetry_history` (`p_input_kw`, `energy_input_kwh`, `loss_kw`; auto-added on startup, Alembic `0002`); feeders now also store `loss_kw` (line + DT losses).
    Balance (24 h, documented tolerances, DTs without PV): DT input − DT output = iron+copper (±12 % + 1 kWh); Σ meters / DT output ∈ [0.90, 1.0] (shortfall = simulated tampering = commercial loss);
    feeder energy − Σ DT input = line losses ∈ [0, 5 %]. Tests: `tests/test_energy_balance.py`.
  * Meter history rows are now on **clock hours (UTC)** (previously every 4th step counted back from the job end, i.e. :15/:30 depending on when it ran).
  * **Stored history generated before this change still has the old behaviour** (meters counting during outages, no `energy_input_kwh`); regenerate with `POST /history/generate`.
* 2026-11-12 (SIM-BE) — **FIXED: noisy voltage baseline.** Every 11/0.42 kV DT used to be wound without a tap, so feeder-tail DTs/meters sat at 0.92–0.96 pu at peak. DTs now have an **off-load tap**
  `tap_pct` (attrs; steps −5 … +10 % in 2.5 % steps) chosen at generation from the base-case load flow (smallest tap keeping the worst meter ≥ 0.96 pu at evening peak, limited by ≤ 1.045 pu at night;
  weighted compromise otherwise): `v_sec = (V_primary/11 − drop)·0.42·(1+tap)`. Asset/tie IDs unchanged — applied in place by `python -m app.cli calibrate-taps` (and automatically on fresh seeds).
  Base case (neutral, mild-season weekday): evening peak DT<0.95: 5→0, meters<0.95: 151→0, none >1.05; night: ≤1 DT and ≈5 meters >1.05. Tail is still lower than head, voltage still falls with load, and
  `low_voltage`/`feeder_overload`/`sudden_load_increase` still push voltages out of band (tests/test_voltage_baseline.py). Stored history from before must be regenerated.
* 2026-11-12 (SIM-BE) — **Energy-balance model clarification:** DT `p_input_kw` is now DERIVED as measured LV `p_kw` + modelled `loss_kw` (it is not an independent instrument), so `energy_input_kwh − energy_kwh = ∫loss_kw dt`
  exactly (iron `pfe·V²` + copper `pcu·(S/S_rated)²`). With two independent 0.3 % noises the closure scatter was ±5–12 % of the loss (σ ≈ 0.0042·P̄/(L̄·√n)); the test now asserts ±1 % + 0.5 kWh per 24 h and uses the stored V² for iron (the old nameplate-at-1.0-pu bound failed for DT-0081 running ~0.92 pu).
* 2026-12-13 (SIM-BE, MSEDCL-style hierarchy; additive except where marked CHANGED):
  * **NEW `region` level** between DISCOM and Zone: `DISCOM → Region → Zone → Circle → Division → Sub-division → Substation`. Org units now have `level ∈ discom|region|zone|circle|division|subdivision`. New network-config key **`regions`** (default 1, must be 1 ≤ regions ≤ zones; zones are split evenly over the regions, remainder to the first). Region unit ids are `R1`, `R2`, … — the ONLY new ids. **CHANGED:** each zone's `parent_id` is its region (was `DISCOM-01`); the region's `parent_id` is `DISCOM-01`. All other ids (`Z1`…, `Z1-C1`, `Z1-C1-D1`, `Z1-C1-D1-S1`, `SS01`…, every asset/connection/tie id) are unchanged for the default config (regression test against a captured baseline).
  * `GET /network/hierarchy`: nested one level deeper; org nodes additionally carry `level_label`, `feeders`, `distribution_transformers` (totals below the node); the root carries `level_labels`. `GET /network/config` additionally returns `level_labels` and `names_source`, and `config` is now the stored config merged over the defaults (so a DB stored before `regions` existed shows `regions: 1`). `PUT /network/config` rejects `regions < 1` and `regions > zones` (422).
  * Asset `attrs` of substations and feeders gain `region` (next to the existing `zone`; substations also `subdivision`). Asset `org_unit_id` is unchanged (substation → its sub-division). No other façade exposed org fields, so nothing else changed.
  * **Names come from an editable JSON file**, not code: shipped default `simulator/backend/app/network/names/msedcl_pune.json` (MSEDCL-style **placeholder** names, not official MSEDCL unit names; synthetic). Env **`SIM_NAMES_FILE`** = absolute path of another file with the same schema (`discom`, `regions`, `zones`, `circles`, `divisions`, `subdivisions`, `substations`, `level_labels`; lists applied by index; a list shorter than the unit count falls back to generic names such as `Zone 3`, substations `Locality 11`; an invalid/unreadable file logs a warning and the shipped default is used). Names are baked into `org_units`/asset names at generation time (`POST /network/generate`); `level_labels` are read live. Substation asset names are now `"{SSnn} {locality} 33/11 kV S/S (synthetic)"`.
  * **CHANGED default geography:** `centre_lat/centre_lon` default 18.5204 / 73.8567 (Pune), `radius_km` 25 unchanged; GIS disclaimer no longer names Ahmedabad. A simulator database seeded earlier keeps its stored config (Ahmedabad centre, 5-level hierarchy, old names) until the network is regenerated with the new defaults ("Load defaults" in the portal, or `POST /network/generate` with the default config).
  * Default sizes unchanged: 1 region, 2 zones, 4 circles, 8 divisions, 16 sub-divisions, 10 substations, 50 feeders, 200 DTs, 2 000 meters/consumers, 10 solar, 2 BESS.
