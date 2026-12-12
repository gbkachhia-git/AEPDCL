# ADMIN-UI — status (Administration UI of the main application)

Owner scope: `main/frontend/src/modules/admin/**`, `main/backend/app/modules/admin/**` (additive only), `main/backend/tests/admin/**`, this file.
Nav group **Administration** (registered by `src/modules/admin/module.ts`, permission-gated): Users & Roles · Audit Log · Configuration.

## 1. How to run
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"
# own backend (venv + DB created per the brief)
python -m venv "$dev\venv-main-admin"; & "$dev\venv-main-admin\Scripts\python.exe" -m pip install -r main\backend\requirements-all.txt
#   CREATE DATABASE discom_main_admin   (devstack.py's `psql` sub-command does not forward `-c` on Windows: call the devstack psql.exe via subprocess)
$env:DATABASE_URL = "postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_admin"
$env:PYTHONPYCACHEPREFIX = "$dev\pycache-admin"            # keep .pyc out of the Drive tree
cd main\backend; & "$dev\venv-main-admin\Scripts\python.exe" -m uvicorn app.main:app --port 8030
# frontend (port/target override from the CLI; vite.config.ts untouched)
cd main\frontend; $env:VITE_PROXY_TARGET="http://localhost:8030"; node node_modules\vite\bin\vite.js --port 3030 --strictPort
# tests
cd main\frontend; npx vitest run src/modules/admin
cd main\backend;  $env:TEST_DB_NAME="discom_main_admin_test"; python -m pytest tests/admin -q -p no:cacheprovider   # isolated DB, see §5
```
Seeded users (`Demo@12345`): sysadmin, discomadmin, operator, engineer, gisengineer, assetmgr, viewer, analyst. Servers were stopped at the end of the run.

## 2. Built
**/admin/users** (`admin:users` or `admin:roles`)
* Users tab: server-paged/sorted table (`/admin/users?q&role&active&sort&page`), debounced search, role + status filters. Row menu: edit (profile, roles, org-unit scope, active), reset password (typed or generated, shown once, copy, all sessions revoked), force sign-out, unlock, deactivate / reactivate, delete (type-the-username confirm). Guards mirrored from the server: cannot delete/deactivate yourself, cannot change your own roles, only a system administrator may touch a system administrator; server errors shown inline per field (`username_taken`, `weak_password`, `privilege_escalation`, …).
* Create/edit dialog: username/e-mail/password-policy validation, password generator (crypto RNG), roles multi-select with description + permission count, org-unit scope picker (`/org-units`, hierarchy-ordered, grouped by level; falls back to a text field when `assets:read` is missing), active toggle.
* Roles & permissions tab: matrix of permissions (grouped by domain, sensitive ones flagged) × roles (built-in / custom, user counts). `system_admin` locked. With `admin:roles`: edit one role's column in place (per-cell + per-domain tri-state checkboxes, changed cells outlined), **review dialog** listing granted/revoked permissions, sensitive-grant warning and a **mandatory audit note**; create custom role (title→id slug, copy from existing role, grouped picker, note), duplicate, edit description, delete (blocked for built-in / in-use). View-only banner for `admin:users`-only users.

**/admin/audit** (`audit:read`, top-bar TimeRangePicker enabled)
* Filters: free-text, actor (autocomplete), action (autocomplete, `user.*` wildcards), entity type, entity id, outcome, "limit to selected time range / any time" switch; filters live in the URL (deep links such as `?action=settings.update`).
* Server-paged grid with outcome chips and a +added/−removed/~changed summary; detail drawer with summary, **before/after diff** (change table + side-by-side JSON), context (`detail`, incl. role-change notes), raw JSON, previous/next event.
* Export CSV / XLSX / JSON through the authenticated export endpoint (blob download, error envelope decoded); live auto-refresh toggle (5 s poll, "Updated Ns ago", "new" markers).

**/admin/config** (`admin:config`)
* Settings grouped into Operating thresholds · Telemetry & ingestion · Alerts & escalation · Load flow · AI provider · Integration · Dashboard (+ "Other" for settings registered by other modules) with sub-groups, canonical (ascending) ordering, typed inputs with units/ranges, client-side validation that mirrors the server (type, min/max, integer, select options, URL, **ordering rules fetched from the server**), server messages shown on the offending field, per-field **reset to default**, "modified / customised" markers, dirty bar with Discard / Review & save (diff dialog, atomic `PUT /settings`), unload guard.
* Threshold editor: **live colour preview** per quantity (voltage, loading, frequency, power factor, transformer temperature, feeder loss, asset health) — each strip is produced by sampling the shell's own `classifyLoading/Voltage/Frequency/PowerFactor/Temperature` with the draft values injected, with edge markers, legend swatches and a "try a value" probe.
* Secrets (AI key, simulator key, MQTT password) are write-only: the browser never receives the stored value (see backend change 3); Set / Replace / Clear / Keep current.
* Change history tab from the audit log (who/when/old→new), deep link to the audit page. Saving invalidates the shell's `['settings','thresholds']` query.

## 3. Backend changes (all additive unless marked; tests in `main/backend/tests/admin/test_admin_ui_endpoints.py`)
1. `GET /admin/users` — new `sort=[-]username|full_name|email|last_login_at|created_at|is_active` (was ignored).
2. `POST /admin/users/{id}/unlock` (clears lockout, audited `user.unlock`) and `POST /admin/users/{id}/revoke-sessions` (token_version bump + refresh tokens revoked, audited) — `app/modules/admin/extras.py`, mounted from `router.py`.
3. `GET /admin/config` (`admin:config`) — every setting with its seeded `default`, `has_default`, `is_default`, constraints, server `order_rules`; secrets **always masked** (`has_value` flag). Needed for "reset to default" and write-only secrets (`GET /settings` returns secrets in clear to `admin:config`).
4. `GET /admin/audit/actions` now also returns `actors` and `outcomes`.
5. Roles: optional `note` (≤500) on create/update/delete (`?note=` for DELETE) stored in audit `detail`; **fix**: `role.update` audit `after` was `{"permissions": []}` for description-only edits — now true before/after snapshots (create/delete also carry snapshots).
6. **Fix**: only a system administrator may deactivate a system administrator (`POST …/deactivate` and `PUT … {is_active:false}`); previously a `discom_admin` could (only the last-admin guard applied).
7. **Fix outside owned paths (one hunk, `app/core/settings_service.py::update_settings`)**: `PUT /settings` with ≳4 keys returned HTTP 500 — the joined key list overflowed `audit_log.entity_id varchar(128)`. Now `entity_id` is the key (or "first (+N more)") and the full list is in `detail.keys`. Required because the UI saves all dirty fields atomically.

## 4. Verified (evidence)
* `npx vitest run src/modules/admin`: **61 tests / 6 files pass** (JSON diff, permission grouping/sets/role-name rules, settings parsing + validation + ordering + canonical order, band sampling through the shell classifiers, audit filter/URL/time-window helpers, user validation + password generator + guards).
* `tsc --noEmit` (whole project): 0 errors at the end of the run (earlier errors came from other streams' half-written files); `vite build` succeeds (output to `%LOCALAPPDATA%\discom-dev\dist-admin`, not in the tree).
* Backend: `pytest tests/admin` **8 passed**; together with the existing `test_admin_audit.py`, `test_settings.py`, `test_auth.py` (regression for the touched code) **61 passed** in total (isolated DB `discom_main_admin_test`, 2026-11-12).
* Browser pane (tab `tab-2`, own dev servers :3030 → :8030, real backend):
  * sysadmin: Administration group shows 3 entries; created user `ui.tester` (Control Room Operator, scope Division 1) from the dialog → **logged in as that user** (nav without Administration, `/admin/users` shows the 403 page naming the missing permission, `/admin/*` APIs 403, `/auth/me` carries scope `Z1-C1-D1`); edited name, deactivate → reactivate → force sign-out, reset password with generator (new password logs in via API), delete with type-to-confirm; delete/deactivate of own account disabled in the menu.
  * **viewer**: no Administration nav, `/admin/users|audit|config` all 403.
  * Roles: created custom role `shift_supervisor` from a template, edited permissions (+2/−2, sensitive warning for `ops:switch`, empty note rejected, note saved) → audit row shows the +/− diff and the note under Context.
  * Audit: 2,294+ events listed, wildcard filter `role.*` (URL synced), drawer diff, **CSV export** (blob captured: `audit_*.csv`, 1,115 bytes, filtered rows only, toast), live toggle issued a request every 5 s.
  * Config: ordering violation (`95` > warning `91`) shown inline and blocks save, `abc` rejected, live preview boundaries moved (Normal 0–70), probe value classified Warning, reset-to-default, review dialog, save → **`GET /settings/thresholds` returned `loading.normal_max=70, warning_max=90, frequency.low=49.5`** and an audit entry (#2333, `settings.update`) appeared in both the audit log and the Change-history tab. Secret flow: set `ai.api_key` → DOM and `/admin/config` response never contained the value; chip "configured" → Clear → "Not set".
  * Dark and light themes checked; mobile (375 px): users, roles matrix, audit and config have **no page-level horizontal overflow** (`scrollWidth == innerWidth`), config sections become scrollable tabs.

## 5. Gaps / notes (blunt)
* **"Force password change at next login" is not possible**: `users` has no `must_change_password` column and adding one needs a schema change (no migrations yet; `create_all` does not alter tables). The UI offers reset (+ revokes all sessions) and tells the admin to ask the user to change it afterwards.
* The audit endpoint has no `range` parameter, so the UI converts the shell range to `from`/`to` (relative ranges send only `from`, rounded to the minute).
* The voltage/health previews show 3 colours (the shell's `classifyVoltage` has no "high" band); loading/temperature show 4.
* Settings other than those seeded by MAIN-PLAT (e.g. `alerts.*` added by the alerts stream) appear with `has_default=false`: editable, not resettable, never marked "customised". `json`-typed settings are edited as plain strings (none exist yet).
* Integration settings show a note that the hub may need a reconnect; no live "test connection" exists in the backend, so none is offered.
* Not unit-tested (browser-verified only): React components (dialogs, matrix, config page); server-error-to-field mapping on save is code-reviewed but the server rejections reachable from the UI are pre-empted by the client validation.
* Test isolation: parallel pytest runs from several streams drop/recreate the same `discom_main_test` DB and corrupt each other (I saw spurious failures from it); run with `TEST_DB_NAME=discom_main_admin_test` (supported by `tests/conftest.py`). Teardown noise ("Logging error … I/O operation on closed file") comes from the INTEG module's background jobs in the shared app, not from these tests.
* Environment findings (not in my scope): while building, other streams' half-written modules (`integration/module.ts` importing a missing page, `AlertPopups` selector returning a new array each render → "Maximum update depth", outages importing a non-existent `@mui/icons-material/GroupOff`) repeatedly blanked the shared Vite app, and a stream's `npm install` replaced the `node_modules` junction with a real directory in the Drive tree (since repaired by the coordinator). I verified the UI in a private Vite sandbox under `%LOCALAPPDATA%` (only the shell + `modules/admin`) and have deleted it. I also created and then removed a helper junction `%LOCALAPPDATA%\discom-dev\nm\node_modules`.
* My dev database `discom_main_admin` still contains the verification data (audit rows, no custom roles/users left; thresholds restored to defaults except none). INTEG/alerts modules also run inside that backend.
