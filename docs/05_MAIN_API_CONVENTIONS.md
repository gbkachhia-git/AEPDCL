# 05 — Main Platform API Conventions, RBAC, WebSocket, Settings

Base: `http://localhost:8000/api/v1` · WS `ws://localhost:8000/ws/live?token=<jwt>` · OpenAPI at `/docs`, `/openapi.json`.
Each module owns its own endpoints; this file fixes the **shared** contracts. Module authors append their endpoint tables in §7.

## 1. Auth
* `POST /auth/login {username,password}` → `{access_token, refresh_token, token_type:"bearer", expires_in, user}`
* `POST /auth/refresh {refresh_token}` · `POST /auth/logout` · `GET /auth/me` → `{id,username,full_name,email,roles:[..],permissions:[..],scope:{unit_id,level}|null}`
* `POST /auth/change-password`
* Seeded users (password `Demo@12345`, override with `SEED_DEFAULT_PASSWORD`): `sysadmin` (system_admin) · `discomadmin` (discom_admin) · `operator` (control_room_operator) · `engineer` (electrical_engineer) · `gisengineer` (gis_engineer) · `assetmgr` (asset_manager) · `viewer` (management_viewer) · `analyst` (ai_analyst).
* Dependency helpers (MAIN-PLAT provides, everyone uses): `current_user`, `require("perm:string")`, `scope_filter(user)`, `audit(action, entity_type, entity_id, before=None, after=None)`.

## 2. Roles → permissions (seeded; editable in `/admin/users`)
Permissions: `dashboard:read gis:read assets:read assets:write assets:delete assets:connectivity sld:read sld:edit sld:approve loadflow:read loadflow:run whatif:run telemetry:read alerts:read alerts:ack alerts:assign alerts:resolve alerts:configure outages:read outages:manage integration:read integration:manage integration:publish ai:copilot ai:nlq ai:agents:read ai:agents:run ai:agents:manage ai:approve ops:switch reports:read reports:generate knowledge:read knowledge:manage admin:users admin:roles admin:config audit:read`

| Role | Permissions |
|---|---|
| system_admin | **all** |
| discom_admin | all except `admin:roles` |
| control_room_operator | dashboard, gis, assets:read, sld:read, loadflow:read, telemetry:read, alerts:read/ack/assign/resolve, outages:read/manage, integration:read, ai:copilot, ai:nlq, ai:agents:read/run, **ai:approve**, **ops:switch**, reports:read/generate, knowledge:read |
| electrical_engineer | operator set minus `ops:switch` plus sld:edit, loadflow:run, whatif:run, assets:write, alerts:configure, integration:read, ai:agents:manage |
| gis_engineer | dashboard, gis, assets:read/write/connectivity, sld:read/edit, telemetry:read, integration:read, reports:read, ai:copilot |
| asset_manager | dashboard, gis, assets:read/write/delete/connectivity, sld:read/approve, outages:read, reports:read/generate, ai:copilot, ai:nlq |
| management_viewer | dashboard, gis, assets:read, alerts:read, outages:read, reports:read/generate, ai:copilot, ai:nlq, knowledge:read |
| ai_analyst | dashboard, gis, assets:read, loadflow:read, telemetry:read, ai:copilot, ai:nlq, ai:agents:read/run/manage, reports:read/generate, knowledge:read/manage |

## 3. Shared response conventions
* Errors/pagination: see `02_ARCHITECTURE.md` §6.
* Analytic/series responses carry provenance: `{"data_class":"measured|calculated|forecast|ai_inferred|simulator","source":"…","as_of":"…Z", …}`.
* Filters: `range=15m|1h|24h|7d|30d|custom` with `from`,`to` for custom (UTC ISO). Shared by dashboard, RMS, alerts, reports.
* Asset reference objects in responses always include `{asset_id, asset_type, name}` so the UI can deep-link `/assets/:asset_id`.

## 4. WebSocket `/ws/live`
Client → server: `{"action":"subscribe","channels":["telemetry","telemetry:FDR-SS01-01","telemetry:type:feeder","alerts","events","integration","agents","topology","sim"]}` · `{"action":"unsubscribe",…}` · `{"action":"ping"}`.
Server → client frames:
```json
{"channel":"telemetry","type":"telemetry","asset_id":"FDR-SS01-01","asset_type":"feeder","ts":"…Z","values":{…},"quality":"good","origin":"simulator"}
{"channel":"alerts","type":"alert_new|alert_update|alert_cleared","alert":{…}}
{"channel":"events","type":"event","event":{…}}
{"channel":"integration","type":"message_sent|message_acked|ingest_stats|connector_status","…":"…"}
{"channel":"agents","type":"run_started|step|run_finished|approval_required","…":"…"}
{"channel":"topology","type":"switch_state|asset_changed","…":"…"}
```
Telemetry frames are throttled per client (default ≤ 2 Hz per asset; batch frames `{"type":"telemetry_batch","items":[…]}` allowed). Auth by `token` query param; invalid ⇒ close 4401.

## 5. Settings (DB `app_settings`, editable at `/admin/config`, defaults seeded — never hard-code thresholds)
`threshold.voltage.normal_low=0.95 · normal_high=1.05 · warning_low=0.90 · warning_high=1.10` ·
`threshold.loading.normal_max=80 · warning_max=90 · high_max=100` (>100 = overloaded) ·
`threshold.frequency.low=49.5 · high=50.5 · critical_low=49.0 · critical_high=51.0` · `threshold.pf.min=0.90` ·
`threshold.loss.feeder_warn_pct=10 · feeder_critical_pct=15` · `threshold.temp.dt_warn_c=85 · dt_critical_c=95` ·
`telemetry.stale_after_s=120` · `ingest.store_interval_s.ht=60 · .meter=900` · `ingest.ws_throttle_hz=2` ·
`alerts.reminder_after_min=5 · alerts.escalate_after_min=15 · alerts.dedupe_window_s=300` ·
`loadflow.default_algorithm=nr · loadflow.max_iter=30 · loadflow.tolerance_mva=1e-8` ·
`ai.provider=none|openai_compatible|ollama · ai.base_url · ai.model · ai.temperature · ai.max_tool_steps` ·
`integration.sim.base_url · integration.sim.api_key · integration.mqtt.host/port/user` ·
`dashboard.refresh_s=5`.
Colour semantics (shared by GIS/SLD/RMS/LF UIs): Normal `#2e9e5b` green · Warning `#e6c229` yellow · High `#f08a24` orange · Critical/Overloaded `#d64545` red · No comms `#8b95a1` grey · De-energised `#4b5563` dark grey (dashed).
Loading classes: <80 normal · 80–90 warning · 90–100 high(orange) · >100 critical. Voltage classes per thresholds above.

## 6. UI contract for the shell (MAIN-FE)
Shell provides: auth guard, role-aware left nav (hide routes lacking permission), top bar (global asset search, notifications bell fed by `/ws/live` alerts, theme toggle, user menu, time-range selector), breadcrumbs, `useApi()` (Axios + TanStack Query, 401 → refresh/login), `useLive(channels)` WebSocket hook with auto-reconnect, shared components: `DataGrid` (server paging), `StatCard` (clickable, drill-down), `StatusChip`, `DataClassBadge`, `TimeRangePicker`, `EChart` wrapper (theme aware), `AssetLink`, `LoadingState/EmptyState/ErrorState`, `ConfirmDialog`, `JsonViewer`, `colorForLoading()/colorForVoltage()` honoring `/settings/thresholds`. Module pages register in `src/modules/registry.ts` (`{path, titleKey, icon, permission, lazy component}`) so slices can be added without editing the shell.

## 7. Module endpoint tables
(Appended by owners as they build: `### <module>` with method/path/permission/purpose.)

### MAIN-PLAT — platform core (all under `/api/v1`; "any" = any-of permission; "auth" = any authenticated user)
| Method & path | Permission | Purpose |
|---|---|---|
| `GET /health`, `/api/v1/health` | public | `{status, version, db, features:{postgis,timescaledb}, ws:{clients,published,…}}` |
| `POST /auth/login` | public | `{username,password}` → `{access_token, refresh_token, token_type, expires_in, user}`; 5 failures ⇒ 429 `account_locked` for 15 min |
| `POST /auth/refresh` | public (refresh token) | rotates refresh token (single-use) |
| `POST /auth/logout` | auth | body `{refresh_token?, everywhere?}` |
| `GET /auth/me` | auth | `{id,username,full_name,email,roles,permissions,scope}` |
| `POST /auth/change-password` | auth | `{old_password,new_password}` → new token pair; all old tokens die |
| `GET /settings[?category=]` | auth | all settings (secrets masked unless `admin:config`) |
| `GET /settings/thresholds` | auth | structured thresholds + colour map (`voltage, loading, frequency, power_factor, loss, temperature, health, telemetry, colors`) |
| `PUT /settings` `{values:{key:val}}` · `PUT /settings/{key}` `{value}` | `admin:config` | validated (type/min/max/options + ordering rules), audited, effective immediately |
| `GET /admin/users` `?q&role&active&page&page_size` · `POST` · `GET/PUT/DELETE /admin/users/{id}` | `admin:users` | user CRUD; `PUT …/roles` `{roles}`; `POST …/activate|deactivate|reset-password`; escalation + last-admin guards |
| `GET /admin/roles` · `GET /admin/permissions` | any(`admin:users`,`admin:roles`) | |
| `POST /admin/roles` · `PUT/DELETE /admin/roles/{name}` | `admin:roles` | custom roles; built-ins undeletable; `system_admin` always full |
| `GET /admin/audit` `?actor&action(*wildcard)&entity_type&entity_id&outcome&from&to&q` | `audit:read` | paginated, newest first |
| `GET /admin/audit/actions` · `GET /admin/audit/export?format=csv|xlsx|json` | `audit:read` | filter lists / downloadable export (export is itself audited) |
| `GET /ws/stats` · **WS `/ws/live?token=`** | `admin:config` / authed | hub statistics / live channel (see §4) |
| `GET /assets` `?type(csv)&substation_id&feeder_id&org_unit&status&q&bbox&parent&container&health_below&source_system&sort&page` | `assets:read` | scoped, paginated |
| `GET /assets/summary` | any(`assets:read`,`dashboard:read`) | counts by type/status/health, capacity kVA, consumers |
| `GET /assets/search?q&limit&type` | any(`assets:read`,`gis:read`) | global search (id, name, feeder, substation, locality/address, consumers) |
| `GET /assets/geojson?type&bbox&substation_id&feeder_id&include_telemetry&limit` | any(`gis:read`,`assets:read`) | FeatureCollection (Points + LineStrings); with `include_telemetry=true` adds `status_class`, `color`, `live{…}`, `stale`, `loading_class`, `voltage_class` |
| `POST /assets` · `PUT/DELETE /assets/{id}` (`?force=true`) | `assets:write` / `assets:delete` (force also needs `admin:config`) | CRUD, history + audit, soft delete with dependency check (409 `asset_has_dependents`), revive on re-create |
| `GET /assets/{id}` | `assets:read` | detail: org_path, immediate upstream/downstream, contained counts, consumer_count, `latest_telemetry`, open maintenance |
| `GET /assets/{id}/history` · `/maintenance` · `POST /assets/{id}/maintenance` | `assets:read` / `assets:write` | |
| `GET /maintenance` · `PUT/DELETE /maintenance/{id}` | `assets:read` / `assets:write` | |
| `GET /assets/{id}/upstream|downstream?depth&include_open` | `assets:read` | traversal over `asset_connections` (closed edges/switches only; ties are bidirectional); returns nodes (depth, parent, blocked), `count_by_type`, `boundary` (open switches/edges) |
| `GET /assets/{id}/impact` | `assets:read` | downstream assets + affected DTs/meters/**consumers** (outage impact) |
| `GET /assets/{id}/source` | `assets:read` | is it energised + upstream roots |
| `POST /assets/{id}/switch` `{action:open|close, allow_parallel?, reason?}` | any(`assets:connectivity`,`ops:switch`) | operates the switch in the network **model** (radial/loop rule for tie switches ⇒ 409 `loop_closure`); returns impact when opening |
| `GET /connections?asset_id&connection_type` · `POST /connections` · `POST /connections/validate` · `DELETE /connections/{id}` · `POST /connections/{id}/state` | `assets:read` / `assets:connectivity` | rule-validated connectivity (type matrix, voltage compatibility, no duplicate, single-parent radial, no supply loops) — 422 `invalid_connection` with the full check report |
| `GET /hierarchy/tree?root&depth&limit` | any(`assets:read`,`dashboard:read`) | DISCOM→Region→Zone→Circle→Division→Sub-division→substation→(PTR/bus/CB/ISO/feeder/switch/cap)→feeder→DT→meters+consumers, rolled-up `counts`, lazy via `root` |
| `GET/POST /org-units` · `PUT/DELETE /org-units/{unit_id}` | any(`assets:read`,`dashboard:read`) / `assets:write` / `assets:delete` | `level` ∈ `discom|region|zone|circle|division|subdivision`; `GET` returns `{items (hierarchy order), level_labels}`, filters `?level=&parent=`; `/hierarchy/tree` also returns `level_labels`. `depth=6` from the root reaches the substation nodes (DISCOM, region, zone, circle, division, sub-division, substation), `depth=7` its equipment. Scope types accepted by reports/analytics: `network|region|zone|circle|division|subdivision|substation|feeder|asset`. |
| `GET /consumers` `?q&category&dt_id&feeder_id&substation_id` · `GET /consumers/{id}` | `assets:read` | |
| `POST /assets/bulk-upsert` `{source_system, org_units[], assets[], connections[], consumers[], dry_run}` | `integration:manage` | **Integration Hub sync**: idempotent (`inserted/updated/skipped/errors` per entity), merge semantics (absent fields unchanged), per-record validation errors, `dry_run` |
| `GET /telemetry/latest?asset_ids&asset_type&substation_id&feeder_id&limit` | any(`telemetry:read`,`dashboard:read`) | `{items:[{asset_id,asset_type,name,ts,last_seen_at,age_s,stale,quality,origin,seq,values}], stale_after_s}` |
| `GET /telemetry/series?asset_id&fields&range|from&to&bucket&agg&minmax` | same | bucketed series (`bucket=auto|raw|1m|5m|15m|30m|1h|6h|1d`; cumulative registers aggregate with MAX) |
| `GET /telemetry/compare?field&asset_ids|asset_type(+substation_id|feeder_id)&range&bucket` | same | one field across assets (asset/feeder/substation-wise comparison) |
| `GET /telemetry/coverage` · `/telemetry/fields` | same | data extent / allowed fields, buckets, ranges |

Relative `range` values (`15m,1h,6h,12h,24h,7d,30d,90d`) anchor on `max(wall-clock, newest telemetry ts)` so an accelerated simulator never falls outside the window.

### Python APIs other streams call (not HTTP)
`app.core.ws_hub.hub.publish(channel, payload)` · `app.modules.telemetry.repository` (`normalize_message, bulk_insert, upsert_latest, latest, series, compare, rollup, mark_stale, resolve_range, time_anchor`) · `app.modules.assets.bulk.bulk_upsert` · `app.modules.assets.connectivity` (`traverse, impact, upstream_roots, validate_connection, switch_asset`) · `app.core.settings_service` (`get_setting, thresholds, classify_*`) · `app.core.audit.record` · `app.core.deps` (`require, require_any, current_user, scope_unit_ids, PageParams`).

### MAIN-FE — verification of the UI shell against the live MAIN-PLAT backend (2026-11-11)
Verified OK (UI works against the real server): `POST /auth/login`, `/auth/refresh` (single-flight, rotating), `/auth/logout`, `GET /auth/me`, `GET /health` (+`db`, `features`, `ws` shown on System Status), `GET /settings/thresholds`, `GET /assets/search`, WS `/ws/live` (invalid token ⇒ close **4401**, valid ⇒ `hello`/`subscribed`/`unsubscribed`/`pong`), 401 error envelope `{error:{code,message,details}}`.

* `MISMATCH (resolved in UI, no backend change):` `GET /settings/thresholds` groups are `power_factor.*` and `temperature.*` (UI had assumed `pf.*`/`temp.*`). UI parser now accepts both; covered by a test using the real payload.
* `MISMATCH (resolved in UI, no backend change):` list sorting is a single `sort=[-]field` param (e.g. `sort=-name`), not `sort_by`/`sort_dir`. `usePagedQuery`/`ServerDataGrid` now send `sort=[-]field`; pagination is `page` (1-based) + `page_size`.
* `MISMATCH (resolved in UI, no backend change):` global search uses `GET /assets/search?q&limit` (rows `{kind,id,asset_id,asset_type,name,feeder_id,substation_id,lat,lon}`; consumer rows deep-link via their `asset_id`), not `GET /assets?q=`.
* `NOTE (docs gap):` §4 does not list the server **control frames** — they carry no `channel`: `{"type":"hello","user","throttle_hz","channels":[…]}` on connect, `{"type":"subscribed|unsubscribed","channels","denied":[…],"subscriptions":[…]}` after each action, `{"type":"pong","ts"}`. The UI treats them as protocol frames (not data) and surfaces `denied` channels (RBAC) on System Status.
* `OPEN (unverifiable today):` no telemetry/alert frames or asset rows existed in the live DB during verification (no simulator sync yet), so the `telemetry`/`alerts` **data-frame** shapes and `GET /assets` item shape were verified only against the dev mock and docs, not live data. Re-verify when INTEG ingests.
* `NOTE:` `/settings/thresholds` also returns a `colors` block and `health`/`data_class` keys; the UI ignores them (its palette is identical to docs/05 §5). If admins can edit colours, the UI should read `colors`.

### ALERTS — alerts & event management, outages & fault analytics (all under `/api/v1`; scope-filtered by org unit, every mutation audited)
Alerts (`alerts:*`): severity ∈ `critical|high|medium|low`; lifecycle `open → acknowledged → assigned → resolved → closed` (+ `condition_active=false` when the condition cleared; `active` = condition present and not resolved/closed). Timestamps are **platform wall-clock**.
| Method & path | Permission | Purpose |
|---|---|---|
| `GET /alerts` | alerts:read | list; filters `severity,category,state` (csv) `active,unacknowledged,asset_id,feeder_id,substation_id,assigned_to,source,q,range(15m…90d|all),from,to`, `sort=[-]raised_at\|last_seen_at\|severity\|state\|category\|asset_id`, paging |
| `GET /alerts/summary?range=` | alerts:read | `{totals{all,active,unacknowledged,critical_active,escalated_active,raised_in_range}, by_severity, by_category, by_state, oldest_unacknowledged_min, top_assets[]}` — dashboard cards |
| `GET /alerts/categories` | alerts:read | categories (label, delivery, mitigation, trend field), severities, colours |
| `GET /alerts/{id}` | alerts:read | detail: `evidence`, `timeline[]`, `comments[]`, `trend{field,points[],limits[]}` (measured series around the event + the rule's limits), `related[]`, `links{gis,sld,loadflow,asset,rms}`, `mitigation[]` |
| `POST /alerts/{id}/ack` `/assign{assignee,note}` `/resolve{note≥3}` `/close` `/reopen` `/escalate` `/comments{body}` | alerts:ack / assign / resolve / (assign) / any of ack,assign,resolve | lifecycle; invalid transitions → 409 `invalid_transition` |
| `POST /alerts/bulk-ack {ids[]}` | alerts:ack | `{acknowledged[], skipped[{id,reason}]}` |
| `GET /alerts/assignees` | alerts:assign\|ack | users that can be assigned |
| `GET /alerts/rules`, `GET/PUT /alerts/rules/{id}`, `POST /alerts/rules/{id}/reset`, `POST /alerts/rules`, `DELETE /alerts/rules/{id}` | read: alerts:read · write: alerts:configure | rule CRUD; levels `{severity,op,value\|setting}` — `setting` = live `app_settings` key; `resolved_levels` returns concrete numbers |
| `GET /alerts/engine/status`, `POST /alerts/engine/run?rule=` | alerts:read / alerts:configure | engine counters, worker jobs; run analytics evaluators (`PRED_OVERLOAD, ANOM_CONSUMPTION, LOAD_TREND, VOLT_TREND, LOSS_ABNORMAL, HEALTH_INDEX, GEN_TREND`) / `COMM_FAIL` now |
| `GET /alerts/notifications?unread=`, `POST /alerts/notifications/read`, `GET/PUT /alerts/notification-prefs` | alerts:read | my in-app notifications; channel preferences (admin constraints: critical always in-app; escalations always in-app+e-mail+SMS) |

Outages (`outages:*`): states `active|partially_restored|restored`; times are **telemetry (simulator) time** except manual operations.
| Method & path | Permission | Purpose |
|---|---|---|
| `GET /outages` | outages:read | list; `state`(csv) `kind,source,feeder_id,substation_id,asset_id,q,range|from,to,sort` |
| `GET /outages/active` | outages:read | **GIS/SLD overlay feed**: `items[{…, affected_asset_ids[]}]` (assets still without supply) + `totals` |
| `GET /outages/summary` | outages:read | `{active_outages, customers_without_supply, started_24h, restored_24h}` |
| `GET /outages/reliability?range&feeder_id&substation_id&min_duration_min&top_n` | outages:read | SAIFI/SAIDI/CAIDI/ASAI/MTTR, customer-minutes, `worst_feeders[]`, `by_day[]` (`data_class: calculated`) |
| `GET /outages/faults` , `GET /outages/report` | outages:read | fault ranking / MTBF / repeat offenders; table-ready report data (Reports module) |
| `GET /outages/{id}`, `GET /outages/{id}/affected` | outages:read | detail incl. `restoration_options[]` (candidate tie switches — decision support only); affected assets with per-row restoration |
| `POST /outages`, `PATCH /outages/{id}`, `POST /outages/{id}/restore`, `POST /outages/evaluate` | outages:manage | register (planned/reported), crew/cause/notes, manual restoration, re-evaluate from telemetry |

WebSocket: channel `alerts` frames `alert_new | alert_update | alert_cleared {alert}` and per-user `notification {notification}`; channel `events` frames `{type:"event", event:{kind:"outage_started|outage_updated|outage_restored", outage}}`. Frames are scope-filtered server-side (routing hints `_ancestors/_user_ids` are stripped).
Bus topics: subscribes `telemetry.batch, source.alarm, source.event, topology.changed`; publishes `alert.raised, alert.updated` (payload has `event: alert_new|alert_update|alert_cleared`), `outage.started, outage.restored`.
Python API: `from app.modules.alerts.service import raise_alert, clear_alert, Emitter`; `from app.modules.outages.service import create_outage, affected_breakdown, reliability, active_overview`.


### AI-CORE — LLM layer, knowledge base (RAG), Natural-language querying (all under `/api/v1`)
| Method & path | Permission | Purpose |
|---|---|---|
| `GET /ai/status` | any(`ai:nlq`,`ai:copilot`,`knowledge:read`,`admin:config`) | `{llm:{provider,model,available}, mode:"llm"\|"deterministic", mode_label, nlq:{tables, read_only_role}, knowledge:{documents,chunks}}` |
| `POST /ai/llm/test` | `admin:config` | connection test of the configured provider (never raises; audited) |
| `GET /nlq/examples` · `GET /nlq/catalog` | `ai:nlq` | example/follow-up/demo-chain questions · allow-listed schema (tables, columns, joins) |
| `GET/POST /nlq/sessions` · `GET/PATCH/DELETE /nlq/sessions/{id}` | `ai:nlq` | private conversations (owner only; delete also removes chat-scoped documents) |
| `POST /nlq/ask` `{question, session_id?, chart?}` | `ai:nlq` | **Text-to-SQL.** Returns `{status ok\|empty\|clarify\|blocked\|error, mode deterministic\|llm\|llm+fallback, mode_label, interpretation, refined_from, changes[], sql, executed_sql, scope_applied, columns[{name,label,unit,kind}], rows, row_count, truncated, exec_ms, chart{type,x,y,series,alternatives,option(ECharts)}, explanation, notes[], provenance{data_class,sources,as_of,time_zone}, state, suggestions[], error{code,message,hint}, session_id, message_id}` |
| `POST /nlq/sql` `{sql}` | `ai:nlq` | run an (edited) SELECT through the SAME validator + org-scope + read-only executor; blocked attempts are audited (`nlq.sql_blocked`, outcome `denied`) |
| `GET /nlq/messages/{id}/export?format=csv\|xlsx` | `ai:nlq` | download the stored result (owner only; audited) |
| `GET /nlq/history` | `ai:nlq` | own executed questions (sql, status, rows, exec_ms, mode) |
| `GET /knowledge/documents[?q&category]` · `GET /knowledge/documents/{id}` | `knowledge:read` | KB documents (never chat-scoped ones) · full text + sections |
| `POST /knowledge/documents` (multipart `file`, `title?`, `category?`) · `DELETE /knowledge/documents/{id}` · `POST /knowledge/reindex` | `knowledge:manage` | PDF/DOCX/XLSX/CSV/TXT/MD/JSON ingestion (≤12 MB, 422 `unsupported_document`) |
| `GET /knowledge/search?q&k&category` | `knowledge:read` | BM25 passages with citations `{doc_id,key,title,section,page,snippet,score,scope,synthetic}` + extractive `answer` |
| `POST/GET /chat/sessions/{sid}/documents` · `DELETE …/{doc_id}` · `GET …/search?q` | any(`ai:nlq`,`ai:copilot`) | **per-chat documents**: used only inside that conversation (owner only), never in KB search/listing; returns extracted `parameters[{name,value,unit}]` |

Python APIs for the Copilot/Agents streams: `app.modules.ai.nlq.service.answer(db, user, question, session_id=None, chart=None)` and `run_user_sql(db, user, sql)` · `app.modules.ai.rag.service.search_kb / search_chat_docs / retrieve(db, query, session_id=None) / extractive_answer` · `app.modules.ai.llm.get_provider()` (`.available`, `.chat(messages, tools=…)`, `.complete`, `.embed`) · `app.modules.ai.chat.store` (sessions/messages; `kind` = `nlq` \| `copilot`).
Settings used (docs/05 §5): `ai.provider|base_url|model|api_key|temperature`; optional `ai.nlq_mode` (`auto`/`deterministic`), `ai.use_embeddings`, `nlq.timezone` (default Asia/Kolkata).

### GRID-LF — load flow, what-if, fault levels, RMS (all `data_class: calculated` except `/rms/*` = `measured`)
| Method & path | Permission | Purpose |
|---|---|---|
| `GET /loadflow/scopes` | `loadflow:read` | substations (+feeders) for pickers, telemetry time extent, effective limits, `network_scope_allowed` (org-scoped users may not run the whole network) |
| `GET /loadflow/limits` | `loadflow:read` | effective operating limits (from `app_settings`) |
| `POST /loadflow/run` `{scope: network\|substation\|feeder, scope_id, ts?, save?, name?, baseline?, options?, limits?, build_options?, include_tracing?}` | `loadflow:run` | **real AC load flow** (pandapower) on the registry network + telemetry snapshot (`ts` omitted = latest). Returns `{study_id, converged, snapshot, fallbacks[], assumptions[], timings_ms, focus_counts, result{summary,bus_results,line_results,trafo_results,load_results,der_results,source_contribution,power_balance,losses,violations,load_attribution}, study}`. Every run is stored (transient unless `save`) |
| `GET /loadflow/studies` `?kind&scope&scope_id&limit&offset` · `GET/PATCH/DELETE /loadflow/studies/{id}` · `POST …/rerun` | read / run | named studies (snapshot, timeseries); PATCH `{name,description,is_baseline,saved}`; one baseline per scope |
| `GET /loadflow/studies/{id}/overlay` · `GET /loadflow/overlay?scope&scope_id&ts&refresh` | `loadflow:read` | **per-asset calculated state for GIS/SLD colouring** `{asset_id:{level,color,loading_pct,vm_pu,vm_kv,p_kw,status,data_class}}`; the live variant is cached (`loadflow.overlay_ttl_s`, default 20 s) |
| `GET /loadflow/studies/{id}/profile?feeder_id&end_bus` | read | voltage profile (pu/kV vs km) + limit lines |
| `GET /loadflow/studies/{id}/validation` | read | **calculated vs measured** per quantity (n, bias, MAE, RMSE, MAE %, worst assets, scatter points) — DT loads flagged as model inputs |
| `POST /loadflow/compare` `{study_ids[2..8], labels?}` · `GET /loadflow/compare/export?study_ids=a,b&format=` | read | consolidated comparison (headline, buses, lines, trafos, loads, sources; value per study + Δ vs baseline) |
| `POST /loadflow/timeseries` `{scope, scope_id, from, to, step_min, mode: measured\|fast, save?}` | `loadflow:run` | real load flow at every step (≤200 steps); `measured` rebuilds each step from its telemetry; response also carries separate *measured* aggregates |
| `GET /loadflow/studies/{id}/export?format=pdf\|xlsx\|csv\|zip` | read | real-data report (audited) |
| `GET /loadflow/faults?scope&scope_id&case=max\|min` | read | IEC 60909 I″k/S″k per bus (3-ph, 2-ph, 1-ph) + breaker-duty violations |
| `GET /loadflow/options/restoration?feeder_id` · `/options/overload-relief?trafo_id` · `/options/voltage?scope` | read | load-flow-verified **proposals** (`requires_human_approval:true`; nothing is executed) |
| `GET /whatif/mode` · `GET /whatif/catalog?scope&scope_id` | read | Analysis-mode statement; 14 edit operations + pickable elements |
| `POST /whatif/preview` · `POST/PUT /whatif/studies` · `GET /whatif/studies[/{id}]` · `DELETE …` · `POST …/rerun` | `whatif:run` (read for GET) | sandbox scenario: baseline + scenario load flows, comparison, impact, indicative cost, changed-region graph. **Never writes to assets** |
| `POST /whatif/studies/{id}/duplicate` · `POST /whatif/studies/merge` · `GET …/model` · `GET …/export` | run / read | named copy, merge of two studies (conflict report), scenario model JSON, comparison report |
| `POST /whatif/optimise` `{kind: capacitor\|tap\|hosting\|restoration\|flisr\|relief, scope, params}` · `POST /whatif/growth` | `whatif:run` | optimisers and multi-year growth/equivalent load |
| `GET /rms/config` · `/rms/latest` · `/rms/summary` · `/rms/asset/{id}` · `/rms/trend` · `/rms/compare` · `/rms/rank` | `telemetry:read` or `dashboard:read` | live RMS values with per-field class/colour (configurable thresholds), derived unbalance, trends with limit bands, asset-/feeder-/substation-wise comparison and ranking |
Python API for agents: `app.modules.loadflow.service` (`run_load_flow`, `restoration_options`, `overload_relief_options`, `voltage_improvement_options`, `overlay_for`, `compare_studies`, `feeder_profile`) and `app.modules.whatif.service` (`preview`, `run_study`, `optimise`, `growth_analysis`).

### INTEG — Integration Hub (all under `/api/v1/integration`; read = `integration:read`, manage = `integration:manage`, publish = `integration:publish`; every mutation audited)
| Method & path | Perm | Purpose |
|---|---|---|
| `GET /overview` | read | dashboard: connector status counts + items, live ingestion stats (+ last 90 ten-second samples), API p50/p95, outbound totals, records processed/failed/pending, external-data counts, backfill state, MQTT state, seq gaps |
| `GET /stats?minutes=` | read | persisted 10-s ingestion samples + live counters |
| `GET/POST /connectors` · `GET/PUT/DELETE /connectors/{key}` | read / manage | connector registry (7 systems × REST/MQTT/WS/CSV). Secrets (`api_key`,`password`) masked as `********`; echoing the mask back keeps the stored value. Built-ins cannot be deleted. |
| `POST /connectors/{key}/test` · `/sync` `{kind: auto\|sync_master\|pull}` · `/enable` · `/disable` | manage | test connection (updates status), run a sync/pull now (synchronous result), enable/disable |
| `GET /runs?connector_key&kind&status` | read | sync / poll / backfill / csv_import run history |
| `GET /messages?direction&system&status&kind&asset_id&verified&q&from&to` · `GET /messages/{id}` | read | request/response log. Detail adds request/response bodies, `request_checksum`, `ack_checksum`, `checksum_match`, per-attempt log |
| `POST /messages/{id}/retry` | publish | re-send a failed outbound message with the SAME `message_id` (receiver is idempotent) |
| `POST /outbound/publish` `{kind,severity,asset_id,asset_type,title,summary,recommendation,evidence,targets?,protocol?}` | publish | UI test publisher → `{results:[PublishResult], all_acked}` |
| `GET /dead-letters?status&entity` · `POST /dead-letters/{id}/replay` · `/discard` | read / manage | quarantined records (telemetry replayable; `csv:*` must be re-imported) |
| `GET/POST/PUT/DELETE /mappings` · `GET /mappings/meta` · `POST /mappings/test` | read / manage | field mappings (rename, unit, scale, offset, default, enum, cast, trim, upper, lower, round, clamp, template); `test` runs stored or ad-hoc rules on a sample |
| `GET/POST/PUT/DELETE /routes` | read / manage | insight kind × min severity → target system (SCADA/OMS/GIS/MDMS/ERP/ASSET/BILLING) × protocol (rest/mqtt/both) |
| `POST /sync/master` `{systems?, wait?}` · `GET /backfill` · `POST /backfill` `{days, meter_hours}` | manage | master-data re-sync (gis→ami→billing→assetmgmt→oms→erp) and history backfill (newest day first) |
| `GET /import/csv/entities` · `/import/csv/template/{entity}` · `POST /import/csv/preview` · `POST /import/csv` (multipart `file, entity, mapping?, dry_run?`) | read / manage | CSV import: assets, consumers, connections, telemetry; auto column mapping; per-row validation; bad rows → dead letters with line numbers |
| `POST /ingest/{system}` `{entity: telemetry\|event\|alarm\|asset\|consumer, connector?, records[]}` | manage | generic JSON/REST push through the same pipeline (mappings of `connector` applied) |
| `GET /data/{events\|alarms\|outages\|work-orders\|billing}` | read | browse ingested external records |

**Python API for other streams** (`app.modules.integration.publisher`): `publish_insight(*, kind, severity, asset_id, asset_type, title, summary, recommendation=None, evidence=None, data_class="ai_inferred", generated_by, approved_by=None, approval_ref=None, correlation_id=None, targets=None, created_by=None) -> list[PublishResult]` (blocking, never raises; success only when the receiver acks, `stored` is true and `checksum` equals SHA-256 of our canonical body) · `publish_insight_async(**same) -> Future` · `retry_message(log_id)`. Bus topics emitted by INTEG: `telemetry.batch` (live rows, aware-datetime `ts`), `source.event`, `source.alarm`, `topology.changed`, `integration.acked`. WebSocket channels: `telemetry`, `events` (events+alarms from SCADA), `topology` (switch_state), `integration` (`ingest_stats`, `message_acked`, `message_failed`).

### GRID-SLD — Digital single-line diagrams (`/api/v1/sld`; read=`sld:read`, edit=`sld:edit`, approve=`sld:approve`)
| Method & path | Perm | Purpose |
|---|---|---|
| `GET /sld/rules` · `/sld/schema` | read | grid rules for client-side drag validation (ALLOWED_CONNECTIONS matrix, ports, default sizes, voltage tolerance) · diagram JSON schema |
| `GET /sld` `?q&scope_type&status&page` · `POST /sld` `{name,doc?}` | read / edit | list (org-scoped) / create blank |
| `POST /sld/generate` `{scope:{type:substation\|feeder\|network,id}, name?, save?, include_dts/loads/der/meters, max_dts_per_feeder}` | edit | auto-generate from registry topology (v1 = approved baseline); `save:false` = preview |
| `GET\|PUT\|DELETE /sld/{id}` · `POST /sld/{id}/regenerate` | read / edit | diagram + selected version doc (+ caller's draft info) · rename · soft delete · redraw from current topology |
| `GET /sld/{id}/versions` · `GET /sld/{id}/versions/{n}` · `POST /sld/{id}/versions` `{comment, doc?}` | read / edit | immutable versions; save snapshots the caller's draft (or the posted doc) |
| `POST /sld/{id}/versions/{n}/restore` · `GET /sld/{id}/compare?from=&to=` | edit / read | restore as new version · structural diff + topology changes |
| `GET /sld/{id}/versions/{n}/review` | approve or edit | change set vs published baseline + validation + **dry-run applicability** (never persists) |
| `POST …/versions/{n}/submit` · `/withdraw` · `/approve` `{comment?}` · `/reject` `{comment}` | edit / edit / approve / approve | approval workflow; approve applies connectivity changes **atomically** (409 `topology_conflict` lists every conflict, nothing changes); maker-checker (403 `self_approval`; system_admin exempt); layout-only versions publish without approval |
| `GET /sld/approvals?decision=` | approve or edit | approvals queue |
| `POST /sld/validate` `{doc}` · `/sld/check-connection` · `/sld/check-operation` | read | authoritative grid-rule validation (engine) |
| `POST /sld/live` `{doc}` · `GET /sld/{id}/live` | read | operational overlay (levels, values, gaps, energisation, alarms) — `data_class: measured` |
| `GET\|PUT\|DELETE /sld/{id}/draft` · `POST /sld/{id}/draft/ops` `{label,do,undo}` · `/draft/undo` · `/draft/redo` | edit | per-user server-side working copy with **persistent undo/redo** (patch op log) |
| `POST /sld/ops/insert-node` · `/move-circuit` · `/rotate-circuit` · `/rotate-node` | edit | circuit operations returning `{patch, undo_patch, validation}` |
| `GET /sld/{id}/report.pdf?version=` | read | title block + component inventory + validation findings + version history |

Bus: approval publishes `topology.changed {reason:"sld_approval", diagram_id, version, asset_ids, approved_by}` and WS `topology`. Tables: `sld_diagrams, sld_versions, sld_approvals, sld_drafts, sld_ops`.

### DASH — dashboard & asset registry view (all under `/api/v1`)
| Method & path | Permission | Purpose |
|---|---|---|
| `GET /dashboard/summary?range=15m\|1h\|6h\|12h\|24h\|7d\|30d\|90d\|custom&from&to` | `dashboard:read` | `{as_of, range{key,from,to,bucket,hours}, default_view, stale, coverage, kpis{id→{label,value,unit,data_class,status,drilldown{route,query,fallback[]},detail,stale,method,as_of}}, groups{infrastructure,electrical,operational→[ids]}, lists{overloaded_transformers,high_loaded_transformers,low_voltage,high_voltage,comm_failures,faulty_feeders,outages,maintenance}, thresholds, definitions}` — org-scoped; cached 3 s (+ range part stale-while-revalidate 15 s) |
| `GET /dashboard/timeseries?range…` | `dashboard:read` | `demand_generation[]`, `energy_by_source[]`, `loading_distribution{transformers,feeders}`, `voltage_distribution{…}`, `alarms_over_time` |
| `GET /dashboard/insights[?refresh=true]` | `dashboard:read` | AI insights `{status ready\|computing\|pending\|error, items[{id,kind,severity,title,summary,asset,data_class,method,confidence,evidence,recommendation{text,actions[]},horizon_h}], producers{…}, disclaimer}` — background-computed, org-scoped |
| `GET /dashboard/export?format=pdf\|xlsx\|csv&range…&view=executive\|operational\|engineering` | `dashboard:read` | downloadable snapshot of the same figures; audited (`dashboard.export`) |
| `GET /dashboard/assets` `?type(csv)&substation_id&feeder_id&org_unit&status&q&parent&container&health_below&source_system&loading_gt&loading_lt&voltage_lt&voltage_gt&comm=ok\|stale\|never&de_energised&health=good\|fair\|poor\|critical\|unknown&sort[-]field&page&page_size` | `assets:read` | registry rows + `live{loading_pct,v_pu,p_kw,…,loading_class,voltage_class,stale,de_energised}`, `comm`, `health_class`; sort fields incl. `loading_pct`, `v_pu` |
| `GET /dashboard/assets/export?<same filters>` | `assets:read` | CSV of the filtered registry (audited) |
Settings used (all editable): `dashboard.refresh_s`, `dashboard.cache_ttl_s`, `dashboard.range_cache_s`, `dashboard.insights.{ttl_s,horizon_h,lookback_days,top_n,anomaly_recent_h,voltage_margin_pu,assumed_age_years}`, plus all `threshold.*`.

### REPORTS (M12 — 12 reports, PDF / Excel / CSV) — all under `/api/v1`
Request `params` (all endpoints that take a report): `{range: 15m|1h|6h|12h|24h|7d|30d|90d|custom, from, to (ISO UTC; custom only), scope_type: network|region|zone|circle|division|subdivision|substation|feeder|asset, scope_id, options:{…per report…}}`. The scope is always intersected with the caller's own org-unit scope; a scope outside it is refused with **403 `out_of_scope`** (never silently widened).

| Method / path | Permission | Purpose |
|---|---|---|
| `GET /reports/catalog` | `reports:read` | the 12 reports: `{id,title,domain(Grid\|Network\|Operations\|Energy\|AI & Assets),description,scope_types,options[{key,label,type,default,min,max,options}],default_range,ranges,formats,data_sources,heavy}` |
| `POST /reports/preview {report_id, params}` | `reports:read` | the data the file will contain as JSON: `kpis`, `sections` (`table`{columns,rows≤300,total_rows,totals}, `chart`{chart_type,series,sankey}, `text`), `data_classes`, `disclaimer`, `window`, `scope`, `empty`, `compute_ms`; every table/chart has `provenance{data_class,source,as_of}` |
| `POST /reports/generate {report_id, params, format: pdf\|xlsx\|csv\|zip, async?}` | `reports:generate` | **sync**: the file (headers `Content-Disposition`, `X-Report-Run-Id`, `X-Report-Checksum`); **`async:true`**: `202` + run row to poll. Invalid scope/range is rejected before any run is created. Stored under `REPORTS_DIR` with SHA-256; audited (`report.generate`) |
| `GET /reports/runs?report_id&status&page&page_size` | `reports:read` | run history — own runs; everyone's with `audit:read` |
| `GET /reports/runs/{run_id}` · `GET …/download` · `DELETE …` | `reports:read` · `reports:read` · `reports:generate` | status/params/resolved window/size/checksum/row counts · re-download (checksum re-verified; tampering ⇒ 422 `checksum_mismatch`, audited `report.download`) · delete row+file |
| `GET/POST /reports/saved` · `PUT/DELETE /reports/saved/{id}` | read / `reports:generate` | named parameter sets (`shared:true` ⇒ visible to others, editable only by the owner) |
| `GET/POST /reports/schedules` · `PUT/DELETE /reports/schedules/{id}` · `POST …/{id}/run` | read / `reports:generate` | recurring runs (`frequency` hourly\|daily\|weekly\|monthly, `hour`/`minute` in **IST**, `weekday` 0=Mon, `day_of_month` 1–28, relative `range` only, `recipients[]`); the scheduler thread (`REPORTS_WORKERS`, interval `REPORTS_SCHEDULER_INTERVAL_S`) runs due schedules under the owner's identity, stores the file and writes `notifications` rows (`kind=report`) |

Reports (ids): `grid_performance`, `substation_performance`, `feeder_performance`, `transformer_loading`, `load_flow`, `voltage_violation`, `power_loss`, `outage`, `energy_consumption`, `der_generation`, `ai_insights`, `asset_health`. Every report starts with a **Key figures** table (so it also appears in CSV), ends with *Basis, method and data availability*, and states a data class per section. Definitions: energy = trapezoidal integral of active power between consecutive samples ≤ 2 h apart; exposure hours are interval-weighted (each sample counts until the next sample, ≤ 2 h); demand = Σ over assets of the mean kW per 15-min bucket (buckets with < 50 % of assets excluded); outage indices follow the Outages module (IEEE-1366 style); days are IST calendar days. `load_flow` shows a saved study of the window, else runs a fresh AC load flow, else states it is not available (an empty or non-converged solution is never presented as results). `power_loss` uses `billing_records` when present. Report options: `top_n`, `kind` (transformers), `include_meters` (voltage), `min_duration_min` (outage), `peak_start_h/peak_end_h` (energy), `study_id`/`fresh_run` (load flow).
Env: `REPORTS_DIR` (stored files; default `<tmp>/discom_reports` — mount a volume in Docker), `REPORTS_WORKERS=false` disables the scheduler thread.

### ANALYTICS — power-loss analytics, source-wise energy, forecast/anomaly/health (all under `/api/v1/analytics`; read = `dashboard:read` **or** `telemetry:read`; org-scope filtered; JSON is strictly NaN-free)
Common query params for windowed endpoints: `range=15m|1h|6h|12h|24h|48h|72h|7d|30d|mtd|ytd|custom` (+`from`,`to`). Energy windows are **whole hours** clamped to stored data; every response carries `window{from,to,hours,coverage_pct,warnings}` — a period longer than the stored history is reported with its real coverage, never extended.
| Endpoint | Purpose | data_class |
|---|---|---|
| `GET /losses/summary?scope=network\|zone:Z1\|substation:SS01\|feeder:ID` | KPIs (input, billed, total/technical/commercial/AT&C), severity counts per level, region tables (zone/circle/division), **`validation`** (estimator vs measured stage loss), billing basis, warnings, thresholds | calculated |
| `GET /losses/ranking?level=feeder\|dt\|substation&sort=-loss_pct&severity=&q=&zone=&substation_id=&page=&page_size=` | paged loss table with facets | calculated |
| `GET /losses/hotspots?level=&top_n=&min_severity=` | engine hotspot ranking: evidence, suspected cause, recommended checks, `gis_link` | calculated |
| `GET /losses/node/{asset_id}` | one node: stage/technical/commercial, children, hourly feeder stage-loss trend | calculated |
| `GET /losses/sankey?scope=&depth=1..3` | energy-balance Sankey (flow-conserving; `balance_violations` must be empty) | calculated |
| `GET /losses/trend?bucket=auto\|hour\|day` | per-hour/day input, delivered, stage losses (PTR / HT line / DT+LT), technical estimate | calculated |
| `GET /losses/screens?limit=` | theft/metering screens: billing shortfall, DT unexplained/negative balance, low consumption, flat/dead meters, DTs excluded for supply interruption | ai_inferred |
| `GET /losses/load-factor?scope=` | peak/mean/min, load factor, loss-load factor, load-duration curve, hourly series | calculated |
| `GET /losses/regions?group_by=zone\|circle\|division` · `GET /losses/geo?level=feeder\|dt\|substation` | region report · GeoJSON (feeder routes, DT/substation points) coloured by severity | calculated |
| `GET /losses/export?level=&format=csv\|xlsx` | export of the ranking (audited) | calculated |
| `GET /energy/summary?scope=` | grid / solar / battery energy, renewable share, blended cost (**assumed tariffs**), timeline, IST hourly profile | calculated |
| `GET /energy/periods?scope=` | 24 h / 7 d / MTD / YTD side by side **with coverage** | calculated |
| `GET /energy/der` · `GET /energy/categories?month=` · `GET /energy/loadflow-sources` · `GET /energy/export` | DER performance + reverse flow · billing month by category · AC-load-flow source tracing (guarded; needs GRID-LF) · CSV/XLSX | calculated / measured |
| `GET /forecast?scope=<asset id\|network\|zone:..\|substation:..>&metric=p_kw\|q_kvar\|s_kva\|loading_pct\|v_pu&horizon_h=24..96&history_days=` | hourly forecast + interval, metrics, factors. `validated:true` only with ≥14 days (engine); otherwise `seasonal_profile_projection`, `validated:false`, `confidence:low` | forecast |
| `GET /overloads?horizon_h=&min_risk=&types=` | predicted overloads + `closest_to_limit` (cached 10 min, persisted) | forecast |
| `GET /anomalies?kind=voltage\|loading\|consumption\|losses&limit=` | anomaly scan (cached) | ai_inferred |
| `GET /health?kind=all\|power\|distribution&risk=&q=&limit=` · `GET /health/{asset_id}` | transformer health ranking · full explanation (components, drivers, recommendations, indicative life) | calculated |
| `GET /status` · `POST /refresh` (`admin:config` or `alerts:configure`, 202) | data coverage, forecast mode, cached-result table · recompute caches in the background | — |
Python entry points for other modules (reports, agents): `app.modules.analytics.losses.get_bundle(db, user, rng, frm, to)` → `LossBundle` (`.analysis` = engine `LossAnalysis`, `.window`, `.validation`, `.warnings`) used with the module functions `losses.kpis(b)`, `losses.regions(b, level)`, `losses.sankey_for(b, scope, depth)`, `losses.trend(b, bucket)`, `losses.load_factor(db, b, scope)`, `screens.theft_screens(b)`, `energy.source_mix(db, user, rng, frm, to, scope)`, `forecasting.run_forecast / overload_screen / anomaly_scan / health_scan`.
Env: `ANALYTICS_AUTOSTART=false` disables the scheduler thread (default on; first run 20 s after start, then every `analytics.refresh_min`).

### AGENTS — Agentic AI (M8) · module `modules/agents` · all under `/api/v1`
RBAC: `ai:agents:read` view · `ai:agents:run` start/cancel runs, re-open proposals · `ai:agents:manage` builder, schedules, enable/disable, see all runs · `ai:approve` decide proposals (**+ `ops:switch` when the proposal contains a switching action**). Users without manage/approve see only their own runs. Everything is scope-filtered (org unit of the target asset) and audited.

| Method & path | Perm | Purpose |
|---|---|---|
| `GET /agents/catalog` | read | the 10 built-in agents (responsibilities, tool whitelist, level, in/out schema, enabled), custom agents, workflow catalogue, AI mode (`deterministic`/`llm`), governance flags |
| `GET /agents/tools` | read | tool registry (execute-class tools only listed for `ai:approve` holders) |
| `GET /agents/status` | read | run counts by status, pending proposals, scheduler alive |
| `POST /agents/runs` `{workflow? , objective? , params , agent_key?}` → 202 | run | start a run in the background (`workflow` ∈ transformer_overload, high_power_loss, voltage_violation, feeder_outage, executive_summary, investigate; or free-text `objective` → router; or `agent_key` → single built-in skill / custom playbook) |
| `GET /agents/runs` (`status,workflow,trigger,asset_id,mine,page,page_size`) | read | history |
| `GET /agents/runs/{id}?after_seq=` | read | run + ordered steps (input/output/evidence/confidence/data_class/duration/status) + delegation graph + proposals + artefacts; `after_seq` for incremental polling |
| `POST /agents/runs/{id}/cancel` | run | cooperative cancel (checked between steps) |
| `GET /agents/runs/{id}/artifacts/{aid}` | read | download PDF/Markdown report |
| `GET /agents/proposals` (`status,run_id,asset_id`) · `GET /agents/proposals/{id}` | read | proposals with payload, hash, expected impact, alternatives, evidence, approvals, execution result |
| `POST /agents/proposals/{id}/approve` `{comment}` | approve (+ops:switch) | persists the approval (`APR-…`), then executes on the worker pool (single-use); 403 `approval_forbidden` if permissions are missing; 409 if not pending / replay / payload modified |
| `POST /agents/proposals/{id}/reject` `{comment}` | approve | final; can be re-proposed |
| `POST /agents/proposals/{id}/reopen` | run | new PENDING proposal with the same payload (a new human decision is required) |
| `POST /agents/definitions/validate` · `POST /agents/definitions` · `PUT /agents/definitions/{key}` · `PATCH /agents/definitions/{key}/enabled` · `DELETE /agents/definitions/{key}` · `GET /agents/definitions/{key}/versions` | manage (versions: read) | Agent Builder: custom agents = allowed-tool subset + playbook (templating `{{params.x}}`, `{{steps.s1.output.y}}`, optional `if`); execute-class tools are rejected (422); every edit stores a version; built-ins are read-only (409) |
| `GET/POST /agents/schedules` · `PUT/DELETE /agents/schedules/{id}` · `POST /agents/schedules/{id}/run-now` | read / manage / run | interval (minutes) or daily (HH:MM IST) runs; executed as the creator; completion notification (in-app) |

**WebSocket** channel `agents` (perm `ai:agents:read`): `run_started`, `step` (`seq,agent,tool,kind,status,summary,duration_ms`), `run_finished`, `approval_required` (`proposal_id,title,severity,required_permissions`), `proposal_updated` (`status`).
**Bus topics:** subscribes `alert.raised` (only when `agents.auto_investigate=true`: investigation-only run as the restricted `system:agents` principal, de-duplicated per asset); publishes `ai.approved` `{proposal_id, approval_ref, approver, type, target_asset_id}`.
**Settings (category ai):** `agents.auto_investigate` (default **false**), `agents.auto_investigate_dedupe_min`, `agents.proposal_ttl_min`, `agents.verify_timeout_s`, `agents.worker_threads`, `agents.max_issues_in_summary`.

**Python API for the Copilot** (`app.modules.agents.service`; every call enforces RBAC/scope; `user` is a `Principal`):
`start_run(db, user, *, workflow=None, objective=None, params=None, agent_key=None, trigger="manual", wait=False, sim=None)` · `get_run(db, user, run_id, steps=True, after_seq=0)` · `list_runs(...)` · `cancel_run(db, user, run_id)` · `list_pending_proposals(db, user)` · `get_proposal(db, user, id)` · `approve(db, user, id, comment=None, wait=False, sim=None)` · `reject(db, user, id, comment=None)` · `ask_agent(db, user, agent_key, question, wait=True)`. Use `trigger="chat"` from the Copilot. Execution happens only inside `approve()` (after the human decision is persisted).

### COPILOT — conversational assistant (all under `/api/v1/copilot`; permission `ai:copilot`; each tool additionally needs its own permission)
| Method / path | Purpose |
|---|---|
| `POST /chat` `{message, session_id?, stream?}` | Ask. `stream=false` → one JSON assistant message. `stream=true` → **Server-Sent Events**: `meta` {session_id} · `status` {text} · `tool` {tool,status running\|ok\|empty\|error\|denied,duration_ms} · `agent_run` {run_id} · `agent_step` {run_id, step} (re-sent when a step's status changes) · `delta` {text} · `done` {full message} \| `error` {code,message,status}. Rate limit (`copilot.rate_limit_per_min`, default 30) → HTTP 429 `rate_limited` before the stream starts. |
| `GET /sessions` · `POST /sessions` · `GET /sessions/{id}` · `PATCH /sessions/{id}` `{title}` · `DELETE /sessions/{id}` | Conversations (private to the owner; deleting also removes attached chat documents, generated artifacts and the hidden NLQ context session). |
| `GET /sessions/{id}/export?format=md\|json` | Transcript with data and provenance. |
| `POST /messages/{id}/feedback` `{rating:-1\|1, comment?}` · `GET /messages/{id}/trace` | Thumbs; list of tool calls (tool, args, status, duration, origin rules\|llm) behind an answer. |
| `GET /suggestions` · `GET /status` | The 15 example prompts with per-role availability (`requires` lists the missing permission); mode (deterministic / LLM), tools allowed/denied for the caller, `can_approve`, `can_run_agents`. |
| `GET /artifacts/{id}/download?format=pdf\|xlsx\|csv` | Files generated in chat (Critical Grid Events report); owner or `admin:config`; `X-Checksum-Sha256` header. |
Attachments reuse AI-CORE: `POST/GET/DELETE /chat/sessions/{sid}/documents` (per-chat only, never added to the KB).
Assistant message payload: `{answer, status ok\|empty\|clarify\|denied\|error, ok, intent, cards[], notes[], followups[], provenance{sources,as_of,data_class,method,tools[],mode,mode_label,intent,total_ms}, tool_calls[], mode, mode_label, error, session_id, message_id}`. Card types: `kpis · table · chart (ECharts option) · assets · citations · sql · agent_run · proposals · report · text`.
**Tools** (whitelist; kinds read/analyse/propose — there is no execute kind): `grid.status · grid.transformer_loading · grid.voltage_violations · grid.communication · grid.solar · grid.peak_demand · grid.compare_energy · grid.feeder_loading · grid.losses · asset.status · outages.ranking · outages.active · alerts.list · nlq.query (ai:nlq) · kb.search · ops.loadflow (loadflow:run) · ops.investigate (ai:agents:run) · ops.pending_proposals (ai:agents:read) · report.generate / report.critical_events (reports:generate)`.
Python API: `app.modules.copilot.service.answer(db, user, message, session_id=None, emit=None, sim=None) -> dict` (same payload). Settings: `copilot.rate_limit_per_min`, `copilot.investigation_timeout_s`, `copilot.history_messages`, `copilot.llm_enabled`.
