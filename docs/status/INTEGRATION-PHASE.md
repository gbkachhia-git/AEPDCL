# Integration-phase log (owned by the orchestrator)

Facts established while merging the parallel streams. Each line is something that was actually run.

## 2026-11-12 — merged engine environment
* `main/backend/requirements-all.txt` (merges core + engines-A + engines-B + paho-mqtt/requests/sqlglot) installs cleanly into `%LOCALAPPDATA%\discom-dev\venv-main-all`.
  Resolved versions: pandas 2.3.3 · numpy 2.4.6 · scipy 1.18.1 · pandapower 3.5.6 · scikit-learn 1.9.1 · SQLAlchemy 2.1.8 · FastAPI 0.162.4 · matplotlib 3.11.2 · reportlab 5.1.0 · paho-mqtt 2.2.0 · sqlglot 30.31.0.
* `pytest tests/engines` in that venv → **157 passed** (ENGINES-A 76 + ENGINES-B 81), 41 s. This closes the "ENGINES-B was developed on pandas 3.1, pandapower needs pandas<3" risk: B's suite passes on pandas 2.3.3. Remaining warnings are pandapower-internal FutureWarnings.

## 2026-11-12 — repo hygiene
* Both frontends had **real** `node_modules` directories inside the Google-Drive tree (the streams' inline junction attempts had not held). Moved out with robocopy to `%LOCALAPPDATA%\discom-dev\nm\{main_frontend,simulator_frontend}` and replaced by directory junctions via `scripts/link_node_modules.py` (the `.ps1` variant is blocked by PowerShell Constrained Language Mode on this machine). `react`/`vite` resolve through the junctions.
* Tree scan after the fix: 302 source files, no venvs/dist/caches/logs/pycache inside the project tree.

## 2026-11-12 — node_modules incident (second occurrence) and the permanent layout
* A stream's `npm install` (GRID-SLD adding `html-to-image`, `jspdf`) replaced the `main/frontend/node_modules` junction with a real directory (56 266 files, 257 MB) inside the Drive tree.
* SIM-FE also found my first junction layout (target = flat folder) breaks Node's transitive resolution (react-dom → scheduler); the target must be a folder literally named `node_modules`.
* Fix: copied to `%LOCALAPPDATA%\discom-dev\nm\main_frontend\node_modules` (56 266 files, parity verified), renamed the real dir to `node_modules.old-delete`, created the junction with `scripts/link_node_modules.py`. Verified through the junction: `react-dom/server`, `echarts`, MUI, `html-to-image`, `jspdf`, `@xyflow/react` resolve; `vite 6.4.6` and `tsc 5.6.3` run. The old directory is being purged in the background with an empty-dir robocopy mirror (Drive deletes are slow: >9 min).
* Rule communicated to all streams: no `npm install`/`npm ci` in a linked frontend; ask the orchestrator.
* Cleanup still to do once nothing uses them: stray stores `nm\_old_main_frontend_flat` contents inside `nm\main_frontend`, `nm\node_modules`, `nm\admin-sandbox`, `nm\simulator_frontend_root` (simulator frontend junction already points to `nm\simulator_frontend_root\node_modules`, which is the correct layout).

## Known environment facts
* No Docker on the dev machine → `docker-compose.yml` is validated statically only.
* PostGIS / TimescaleDB unavailable locally (embedded PG16 + system PG17 have neither) → those code paths are unverified.
* `app/core/bus.py` (in-process event bus) added by the orchestrator; unit-checked (exact + wildcard delivery, handler-error isolation, unsubscribe).
