# DISCOM Grid Intelligence Platform — main backend (platform core)

FastAPI + SQLAlchemy 2 + PostgreSQL. This package is the **MAIN-PLAT** stream: security, assets/connectivity, telemetry storage, WebSocket hub.
Other streams add modules under `app/modules/<name>/` (auto-discovered) and engines under `app/engines/`.

## Run (no Docker — devstack)
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"
& "$dev\venv-devstack\Scripts\python.exe" scripts\devstack.py up           # Postgres :55432 + MQTT :1883 (idempotent)
python -m venv "$dev\venv-main-be"; & "$dev\venv-main-be\Scripts\python.exe" -m pip install -r requirements.txt
cd main\backend
& "$dev\venv-main-be\Scripts\python.exe" -m uvicorn app.main:app --port 8000
```
Swagger: http://localhost:8000/docs · health: `/health`. First start creates the schema and seeds permissions, roles,
settings and the 8 demo users (`sysadmin, discomadmin, operator, engineer, gisengineer, assetmgr, viewer, analyst`; password
`Demo@12345`, override with `SEED_DEFAULT_PASSWORD`).

## Tests (real Postgres; creates/drops `discom_main_test`)
```powershell
& "$dev\venv-main-be\Scripts\python.exe" -m pytest tests -q --ignore=tests/engines
```

## Layout
```
app/core/        config, db, logging, middleware, errors, security (argon2/JWT), deps (current_user/require/scope), audit,
                 settings_service (thresholds), ws_hub, bootstrap (schema+seed), modules (auto-discovery), permissions
app/models/      core tables (users/RBAC/audit/settings, org+assets+connections+history+maintenance+consumers, telemetry*)
app/modules/     auth · admin (users/roles/audit) · settings · ws · assets (registry, connectivity, hierarchy, geo, bulk) · telemetry
app/engines/     (ENGINES stream — pure libraries)
alembic/         migration environment (baseline revision generated during integration)
```

## Building a new module (other streams)
* Create `app/modules/<name>/` with `models.py` (optional), `router.py` (`router = APIRouter(prefix="/<x>")`, optional `ws_router`),
  `hooks.py` (`on_startup(app)`, `on_shutdown(app)` — start/stop workers). Nothing else to register.
* Auth/RBAC: `user: Principal = Depends(require("alerts:ack"))` / `require_any(...)`. Org scoping: `scope_unit_ids(db, user)`,
  `app.modules.assets.service.scoped_filter(db, user)` (SQL predicate on `Asset.org_unit_id`).
* Audit: `audit.record(db, user, "alert.ack", "alert", alert.id, before, after)` inside your transaction (commit yourself).
* Thresholds: `settings_service.get_setting(key)` / `thresholds()` / `classify_loading()` / `classify_voltage()` — never hard-code.
* Live push: `from app.core.ws_hub import hub; hub.publish("alerts", {"type": "alert_new", "alert": {...}})` (thread-safe).
* Telemetry write path: `repository.normalize_message(envelope)` → `bulk_insert(db, rows)` + `upsert_latest(db, rows)`;
  read path: `latest / series / compare / rollup / mark_stale`. Asset sync: `POST /assets/bulk-upsert` (or `bulk.bulk_upsert`).
