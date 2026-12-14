# 03 — Main-app Data Model (core, shared across modules) & Engine Network Model

Owner of the *core* tables: **MAIN-PLAT**. Each other module owns the tables it creates (in `modules/<m>/models.py`) and documents them in its own section appended to the bottom of this file. Use SQLAlchemy 2.0 typed models; JSON columns use `JSON().with_variant(JSONB(), "postgresql")`. Timestamps are `timestamptz` (UTC). Primary keys are surrogate `id` (bigint/int); business keys are unique string IDs (see `02_ARCHITECTURE.md` §6).

## 1. Core tables (MAIN-PLAT)

| Table | Key columns |
|---|---|
| `org_units` | `id, unit_id (uniq), name, level ∈ {discom,region,zone,circle,division,subdivision} (MSEDCL structure DISCOM → Region → Zone → Circle → Division → Sub-division; plain string column, **no DB CHECK** — adding `region` needed no migration), parent_id → org_units.id, attrs JSON` (root unit: `attrs.level_labels` = the simulator's display labels). Substations hang off a sub-division via `assets.org_unit_id`; zones are children of a region (before the Region level existed they were children of the DISCOM — a re-sync re-parents them). Ordinal aliases used by NLQ/Copilot ("Zone 1", "Region 1", "Circle 3") = the Nth unit of that level ordered by `unit_id`. |
| `assets` | `id, asset_id (uniq), asset_type, name, org_unit_id → org_units, substation_id (str asset_id), feeder_id (str asset_id), parent_asset_id (str, immediate upstream), voltage_kv, rated_kva, rated_a, rated_kw, phases, lat, lon, geojson JSON (Point/LineString), geom (PostGIS, optional), status ∈ {in_service,out_of_service,standby,proposed,existing}, health_score, source_system, external_id, attrs JSON, commissioned_on, created_at, updated_at, deleted_at` |
| `asset_connections` | `id, from_asset_id, to_asset_id, connection_type ∈ {feeds,switch,tie,busbar,lt,der}, normally_open bool, state ∈ {closed,open}, conductor_type, length_km, r_ohm_per_km, x_ohm_per_km, c_nf_per_km, rated_a, attrs JSON` — **all connectivity lives here** |
| `asset_history` | `id, asset_id, ts, actor_id, action, before JSON, after JSON, note` |
| `maintenance_records` | `id, asset_id, ts, kind, description, status, cost, performed_by` |
| `consumers` | `id, consumer_id (uniq), name, category, tariff, connected_load_kw, dt_id, feeder_id, meter_id, lat, lon, status` |
| `telemetry` | `PK(asset_id, ts)`, `asset_type, quality, origin, seq, received_at`, **wide nullable columns**: `v_r,v_y,v_b,v_ll_kv,v_pu,v_hv_kv,i_r,i_y,i_b,i_avg_a,freq_hz,p_kw,q_kvar,s_kva,pf,energy_kwh,energy_kvarh,demand_kw,thd_v_pct,thd_i_pct,loading_pct,temp_c,winding_temp_c,tap_pos,soc_pct,irradiance_wm2,module_temp_c,ambient_temp_c,availability_pct,supply_ok,comm_ok, extra JSON`. Index `(asset_type, ts)`. Hypertable if Timescale. Wide format keeps Text-to-SQL simple. |
| `telemetry_latest` | `PK asset_id`, same value columns + `ts, received_at, last_seen_at, stale bool` — upserted on every message |
| `telemetry_hourly` / `telemetry_daily` | rollups (`asset_id, bucket, avg/min/max p_kw, avg v_pu, max loading_pct, energy_kwh_delta, …`) maintained by a worker; used by historical analytics/NLQ/reports |
| `users` | `id, username (uniq), email, full_name, password_hash, is_active, scope_org_unit_id, last_login_at` |
| `roles` / `permissions` / `role_permissions` / `user_roles` | RBAC |
| `audit_log` | `id, ts, actor_id, actor_name, action, entity_type, entity_id, before JSON, after JSON, ip, outcome, request_id, detail JSON` (append-only; DB rule/trigger blocks UPDATE/DELETE where supported) |
| `app_settings` | `key (uniq), value JSON, category, description, updated_by, updated_at` — all thresholds |

Module-owned tables (created by their modules; names reserved here so nobody collides):
`integration_connectors, integration_mappings, integration_runs, integration_messages (inbound+outbound log w/ attempts, status, ack JSON, checksum), alerts, alert_comments, alert_rules, outages, outage_affected, sld_diagrams, sld_versions, sld_approvals, lf_studies, lf_results, whatif_studies, agent_definitions, agent_runs, agent_steps, ai_proposals, ai_approvals, kb_documents, kb_chunks, chat_sessions, chat_messages, nlq_history, saved_reports, report_runs, forecasts, anomalies, notifications`.

## 2. Asset types (enum, shared)
`substation, grid_source, power_transformer, busbar, circuit_breaker, isolator, feeder, distribution_transformer, switch, smart_meter, consumer, capacitor_bank, solar_pv, wind, bess, other_der, lt_feeder`.

## 3. Engine network model (pure Python, no DB) — `main/backend/app/engines/network_model.py` (owner **ENGINES**)

Plain `@dataclass`es (JSON-serialisable via `to_dict()/from_dict()`), consumed by load-flow, what-if, fault, losses and SLD engines. A DB→model builder (`modules/grid/model_builder.py`, owner GRID) fills it from `assets/asset_connections/telemetry_latest|telemetry@ts`.

```
NetworkModel(name, base_mva=1.0, f_hz=50.0,
  buses:   [Bus(id, name, vn_kv, kind∈{grid,hv_bus,mv_bus,tap,lv_bus,der}, asset_id, lat, lon, in_service=True)]
  lines:   [Line(id, from_bus, to_bus, length_km, r_ohm_per_km, x_ohm_per_km, c_nf_per_km=0, max_i_ka, parallel=1, asset_id, feeder_id, in_service=True)]
  trafos:  [Trafo(id, hv_bus, lv_bus, sn_mva, vn_hv_kv, vn_lv_kv, vk_percent, vkr_percent, pfe_kw, i0_percent, tap_pos=0, tap_neutral=0, tap_min=-8, tap_max=8, tap_step_percent=1.25, tap_side='hv', asset_id, kind∈{power,distribution}, in_service=True)]
  loads:   [Load(id, bus, p_mw, q_mvar, asset_id, category, scaling=1.0, in_service=True)]       # +ve = consumption
  ders:    [Der(id, bus, p_mw, q_mvar, kind∈{solar,wind,bess,other}, asset_id, in_service=True)]  # +ve = generation
  shunts:  [Shunt(id, bus, q_mvar, step=1, max_step=1, asset_id, in_service=True)]               # capacitor banks: q_mvar<0 injects reactive power in pandapower sign convention; the model API takes +q_mvar = capacitive injection
  ext_grids:[ExtGrid(id, bus, vm_pu=1.0, va_degree=0, s_sc_max_mva=None, rx_max=None, asset_id)]
  switches:[SwitchEl(id, bus, element_type∈{line,trafo,bus}, element_id, closed, asset_id)]
)
```
Engine results (JSON-serialisable, every response carries `data_class:"calculated"`, `converged`, `iterations`, `runtime_ms`, `warnings[]`):
`bus_results[{bus, name, vm_pu, va_deg, vm_kv, p_mw, q_mvar, status}]` · `line_results[{line, from_bus, to_bus, p_from_mw, q_from_mvar, p_to_mw, q_to_mvar, pl_mw, ql_mvar, i_ka, loading_percent, vm_from_pu, vm_to_pu, status}]` · `trafo_results[{trafo, p_hv_mw, q_hv_mvar, p_lv_mw, q_lv_mvar, pl_mw, ql_mvar, i_hv_ka, i_lv_ka, loading_percent}]` · `source_contribution[{source, kind, p_mw, q_mvar, share_pct}]` (grid vs each DER) · `power_balance{generation_mw, load_mw, losses_mw, mismatch_mw}` · `losses{total_p_mw, total_q_mvar, by_feeder[], by_trafo[]}` · `violations[{element, type, value, limit, level}]` classified with the configurable thresholds (`engines/limits.py` — defaults in `02`/`05`).

## 4. Per-module table docs
(Appended below by each owner.)

### MAIN-PLAT (implemented — see `app/models/*.py`; deviations/additions vs §1)
* `assets` **additions**: `container_id` (containment parent — drives the hierarchy tree; computed: feeder→substation, DT/switch/DER→feeder, meter/LT/consumer→DT, else substation), `switch_state` (`open|closed`, switch-type assets only — traversal stops at an open switch), `min_lon/min_lat/max_lon/max_lat` (portable bbox of the geometry — spatial filters work without PostGIS; `geom geometry(Geometry,4326)` + GIST + sync trigger are *additionally* created when PostGIS is installed, **untested locally: no PostGIS on the dev machine**).
* `asset_connections`: unique `(from_asset_id,to_asset_id,connection_type)`; `tie` edges are traversed in both directions; `state` per edge + `switch_state` per switch asset.
* `telemetry` / `telemetry_latest` **additions**: `i_unbalance_pct`, `energy_charged_kwh` columns; `seq` is BIGINT; `extra` JSONB holds non-column values (`mode`, `status`, `bus_voltages_kv`, …); `telemetry_latest` also has `received_at`, `last_seen_at` (wall-clock arrival, used for staleness), `stale`.
* `telemetry_hourly` / `telemetry_daily`: PK `(asset_id, bucket)`; `n_samples, avg/min/max p_kw, avg_q_kvar, avg/max s_kva, avg/min/max v_pu, avg_pf, avg/max i_avg_a, avg/max loading_pct, avg/max temp_c, avg_freq_hz, energy_kwh_delta` (increase of the cumulative register across the bucket, using the previous bucket's last value).
* `app_settings` **additions**: `value_type` (`number|integer|string|bool|select`), `constraints` JSON (`min,max,options`), `is_secret`.
* `users` **additions**: `token_version` (bumped on password change / role change / deactivation → invalidates outstanding JWTs), `failed_attempts`, `locked_until`. `refresh_tokens(jti, user_id, expires_at, revoked_at)` for single-use refresh rotation.
* `audit_log`: BEFORE UPDATE/DELETE trigger raises (append-only); `actor_id` is deliberately not an FK so history survives user deletion; outcome ∈ `success|failure|denied`.
* `consumers`: also carries `substation_id` for scoping.

### ALERTS stream tables (`app/modules/alerts/models.py`, `app/modules/outages/models.py`)
`alerts` (dedupe_key `<asset>|<category>`, category, severity/peak_severity, title/message, source `rule|analytics|scada|manual`, data_class, rule_code, asset ids + `org_unit_id`, state, `condition_active`, metric/value/threshold/unit, evidence JSON, mitigation JSON, links JSON, occurrences, raised/first_seen/last_seen/ack/assigned/resolved/closed/cleared timestamps + actors, escalation_level/escalated_at/reminders_sent, publish_status/published_at, external_ref) · `alert_events` (timeline) · `alert_comments` · `alert_rules` (code, category, kind `threshold|supply|stale|analytics`, metric, applies_to, `levels` [{severity,op,value|setting}], guards, for_samples/for_seconds/clear_samples/clear_margin, params, is_builtin, defaults snapshot) · `notifications` (user, channel `inapp|email|sms`, kind `new|reminder|escalation|assignment`, status `pending|sent|logged|failed`, attempts, error) · `notification_prefs`.
`outages` (kind, root asset, state, source, cause, fault_type, started_at (telemetry time), detected_at, restored_at, duration_min, customers_affected, dt_count, meter_count, lost_load_kw, crew_status/note, restoration_method/note, alert_id, external_ref) · `outage_affected` (outage_id, asset, consumers, restored_at, restored_by).
Settings added to `app_settings` (category `alerts`, seeded on start): `alerts.reminder_min_severity, escalate_min_severity, max_reminders, notify_min_severity, escalation_roles, auto_publish_enabled, auto_publish_min_severity, engine.enabled, analytics.enabled, update_min_interval_s, auto_close_cleared_h, max_row_age_s`.


### AI-CORE tables (`app/modules/ai/models.py`)
`kb_documents(id, doc_key, scope kb|chat, session_id, title, filename, mime, category, source seed|upload, synthetic, content, n_chunks, n_chars, content_hash, uploaded_by, created_at, updated_at)` ·
`kb_chunks(id, document_id→kb_documents CASCADE, ord, section, page, text, embedding JSON?)` ·
`chat_sessions(id uuid-hex, user_id, username, kind nlq|copilot, title, state JSON (structured QueryState + result ids for follow-ups), archived, created_at, updated_at)` ·
`chat_messages(id, session_id→chat_sessions CASCADE, role, content, payload JSON (sql, columns, rows ≤1000, chart, provenance …), created_at)` ·
`nlq_history(id, session_id, message_id, user_id, ts, question, sql, status, row_count, exec_ms, mode, intent, error)` ·
`llm_calls(id, ts, provider, model, purpose, prompt_hash, latency_ms, status, error, tokens_in, tokens_out, user_id)` — **hash only, never the prompt or key**.
NLQ allow-list (generated SQL can read only): `org_units, assets, asset_connections, consumers, maintenance_records, telemetry, telemetry_latest, telemetry_hourly, telemetry_daily, alerts` + `outages, outage_affected, external_alarms, external_events` when present; JSON/geometry/secret-looking columns are excluded. DB role `discom_ro` (SELECT on those tables only) is created/refreshed at startup.

### GRID-LF tables
* `lf_studies(study_id uniq, name, kind snapshot|timeseries|whatif|whatif_base, scope, scope_id, snapshot_ts, status, converged, is_baseline, saved, parent_study_id, options, limits, summary, mods, runtime_ms, created_by, created_at)`
* `lf_results(study_pk → lf_studies, result JSON, model JSON (the exact NetworkModel solved), elements, focus, build_info{snapshot,fallbacks,assumptions,warnings,timings})`
* `whatif_studies(study_id uniq, name, scope, scope_id, snapshot_ts, mods JSON, base_study_id, scenario_study_id, impact, summary, status, created_by, …)` — sandbox edits only; links to two `lf_studies`.
All calculated results are stored apart from telemetry (`data_class: calculated`).

### INTEG tables (`app/modules/integration/models.py`)
`integration_connectors` (key, system, protocol, direction, config JSON, enabled, status connected|degraded|error|disabled|never, last_success_at, last_error, records_in/failed/out, avg_latency_ms = API response time) · `integration_mappings` (connector_key?, entity, source_field→target_field, transform, params) · `integration_runs` (kind sync_master|poll|backfill|csv_import, counts, duration, detail) · `integration_messages` (direction, system, protocol, endpoint, message_id, correlation_id, kind, severity, asset_id, status queued|sending|retrying|acked|failed|received|rejected, attempts, request/response bodies, `request_checksum`, `ack_checksum`, `verified`, `receipt_id`, `attempt_log`) · `integration_dead_letters` · `integration_routes` · `external_events` (unique source+event_id) · `external_alarms` (unique source+alarm_id, state raised→cleared) · `external_outages` (OMS) · `external_work_orders` (ERP) · `billing_records` (consumer × month: metered_kwh vs billed_kwh → commercial-loss basis) · `ingestion_samples` (10-s counters, rate, API p50/p95).
Data-ownership decisions: consumers live in `consumers` only (Billing/CIS is the master — no duplicate `consumer` assets); smart meters are `smart_meter` assets mastered by AMI/MDMS; GIS owns every other asset, connectivity, feeder routes and switch states. Switch `state` messages from SCADA update `assets.switch_state` and incident `switch|tie` edge states in real time.

### GRID-SLD tables
`sld_diagrams(id, name, description, scope JSON, scope_type, scope_id, org_unit_id, status draft|pending_approval|approved, current_version, published_version, created_by, …, deleted_at)` ·
`sld_versions(diagram_id, version UNIQUE, doc JSON [immutable], status draft|pending_approval|approved|rejected|superseded, source, comment, author, parent_version, node_count, edge_count, validation JSON, submitted_by/at)` ·
`sld_approvals(diagram_id, version, baseline_version, requested_by/at, decision pending|approved|rejected|auto, reviewer, decided_at, comment, changes JSON, applied_changes JSON)` ·
`sld_drafts(diagram_id, user_id UNIQUE per diagram, base_version, doc JSON, cursor)` · `sld_ops(draft_id, seq, label, do_patch JSON, undo_patch JSON, ts)`.

### DASH (dashboard / asset registry view)
No new tables. Reads `assets`, `asset_connections`, `consumers`, `maintenance_records`, `telemetry`, `telemetry_latest`, `org_units` and (optional, introspected) `alerts`, `outages`. Writes only `assets.health_score` (calculated by the insight health producer). Nine `dashboard.*` rows are added to `app_settings` (see docs/05 §7 DASH).

### REPORTS (report history, saved configurations, schedules)
`report_runs(run_id UNIQUE "RPT-yyyymmdd-xxxxxxxx", report_id, title, fmt pdf|xlsx|csv|zip, params JSON, resolved JSON {range,from,to,scope_type,scope_id,scope_label,empty}, status queued|running|done|failed, error, file_name, file_path (under REPORTS_DIR), media_type, size_bytes, checksum "sha256:…", row_counts JSON {table title: rows}, window_from, window_to, duration_ms, requested_by, user_id, schedule_id, created_at, finished_at)` ·
`saved_reports(name, report_id, params JSON, fmt, shared, owner, user_id, created_at, updated_at)` ·
`report_schedules(name, report_id, params JSON (relative range), fmt, frequency, hour, minute, weekday, day_of_month, enabled, recipients JSON, owner, user_id, last_run_at, next_run_at, last_run_id, last_status, last_error)`. Reports only READ the other modules' tables (assets, telemetry, alerts, outages, outage_affected, consumers, maintenance_records, billing_records, lf_studies/lf_results, ai_proposals — the optional ones are probed with `to_regclass`); the only writes are the three tables above and `notifications` rows.

### ANALYTICS (`app/modules/analytics/models.py`)
| Table | Columns |
|---|---|
| `analytics_results` | `id, kind (overloads\|health\|anomalies\|forecast…), scope_key ('all' for the unscoped default), params_hash, payload JSON, status ok\|error, error, history_hours, n_items, duration_ms, computed_at`; unique `(kind, scope_key, params_hash)` — latest result per query so heavy analytics are served instantly after a restart. |
Everything else is computed from `assets`, `asset_connections` (section length/R), `telemetry` (cumulative `energy_kwh` registers, hourly means), `consumers` and INTEG's `billing_records`. Settings added (`app_settings`): `threshold.loss.{dt,substation,network}_{warn,critical}_pct`, `energy.tariff.{grid,solar,bess}_rs_per_kwh` (assumptions), `analytics.theft.{billing_ratio_min,low_utilisation_pct,dt_unexplained_pp,peer_z}`, `analytics.refresh_min`, `analytics.forecast.{history_days,limit_fraction,min_loading_pct}`.

### AGENTS tables (`modules/agents/models.py`)
| Table | Notes |
|---|---|
| `agent_definitions` | `key` (uniq), `kind` builtin\|custom, name, description, objective, instructions, `business_rules` JSON, `responsibilities`, `allowed_tools` JSON, in/out schema, `permission_level` read\|analyse\|propose (never execute), `playbook` JSON (custom), `enabled`, `version` |
| `agent_definition_versions` | immutable snapshot per edit: `agent_key, version, snapshot, changed_by, note` |
| `agent_runs` | `id` RUN-…, `workflow`, `agent_key`, objective, params, `trigger` manual\|alert\|schedule\|chat, `status` queued\|running\|awaiting_approval\|completed\|failed\|cancelled, `cancel_requested`, plan, summary, result, `confidence`+`confidence_basis`, error, user, correlation_id, asset_id, llm_used, timestamps |
| `agent_steps` | `(run_id, seq)` unique; `parent_seq` (delegation), `agent`, `tool`, `kind` read\|analyse\|propose\|execute\|plan\|delegate, input/output/evidence JSON, confidence, `data_class`, status ok\|error\|denied\|skipped\|running, error, duration_ms |
| `agent_artifacts` | run files (PDF/Markdown reports) stored as bytes |
| `ai_proposals` | `id` PRP-…, type, title, summary, severity, target asset, `payload` JSON (`actions[]` switching\|publish\|advice, optional `verify`), **`payload_hash`** (sha256 of type+target+payload), expected_impact, alternatives, evidence, confidence(+basis), data_class, `status` pending\|approved\|executing\|executed\|rejected\|failed\|expired, `required_permissions`, `expires_at`, decided_by/at, `approval_ref`, `execution` JSON (per-action results, verification) |
| `ai_approvals` | `proposal_id`, approver (+roles), `decision`, comment, `approval_ref` APR-…, `payload_hash` seen by the approver, `consumed_at` (single-use) |
| `agent_schedules` | name, workflow\|agent_key\|objective, params, `interval_min` or `daily_at` (IST), enabled, next/last run, created_by |

### COPILOT tables (module `copilot`)
* Conversations reuse AI-CORE `chat_sessions` (`kind='copilot'`) / `chat_messages`; Copilot context lives in `chat_sessions.state['copilot']` = `{focus_asset, last{intent,tool,source,title,columns,rows(≤200),asset_ids,run_id,explain{method,sources,as_of,data_class,sql}}, nlq_session}`. `nlq_session` is a hidden (`archived=true`, `kind='nlq'`) child session that keeps the NLQ follow-up state; it is deleted with the conversation.
* `copilot_feedback(id, message_id, session_id, user_id, rating ±1, comment, ts)` — one vote per user and message.
* `copilot_tool_calls(id, session_id, message_id, user_id, tool, kind, args JSON, status ok|empty|error|denied, duration_ms, summary, origin rules|llm, ts)` — trace of every tool call (also written to `audit_log` as `copilot.tool`; answers as `copilot.answer`).
* `copilot_artifacts(id, session_id, message_id, user_id, kind, title, files JSON{format:{path,size,sha256,media_type,filename}}, created_at)` — generated reports, files stored under `REPORTS_DIR/copilot`.
