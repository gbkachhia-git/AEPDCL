# REPORTS stream status (saved by the orchestrator from the stream's final report — the stream itself could not write this file)

All figures below are the stream's own claims; the orchestrator has NOT re-run them.

## 1. How to run
Backend module `main/backend/app/modules/reports/**`; tests `main/backend/tests/reports/**` (real Postgres, `TEST_DB_NAME` override, `INTEG_AUTOSTART=false`). Frontend `main/frontend/src/modules/reports/**` (route `/reports`). Env: `REPORTS_DIR` (stored files, default outside the project tree), `REPORTS_WORKERS`, `REPORTS_SCHEDULER_INTERVAL_S`. Endpoints: docs/05 §7; tables: docs/03 §4.

## 2. Built (RTM: M12, A19)
* 12 reports — Grid Performance, Substation Performance, Feeder Performance, Transformer Loading, Load Flow Analysis, Voltage Violation, Power Loss, Outage, Energy Consumption, DER Generation, AI Insights, Asset Health — each as **PDF, Excel and CSV** via the ENGINES-B renderer. Every report starts with a Key-figures table, carries a data-class label per section, a basis-and-method note and a synthetic-data disclaimer.
* API: preview, sync + async generate, run history with SHA-256 checksums (download re-verifies), saved configurations, IST schedules with a scheduler thread; RBAC (`reports:read|generate`), scope filtering (out-of-scope → 403), audit.
* UI: catalog by domain, scope picker, option forms, live preview (tables, charts, Sankey), three download buttons, run history, saved configs, schedule editor.

## 3. Verified (stream-reported)
* Backend 71/71 on real Postgres: figures recomputed independently from fixture arrays/closed forms (SAIFI 0.5, SAIDI 100, CAIDI 200, loss 20.0 % and 5.0 %; Outage indices equal ALERTS' own calculation); every report parsed back from PDF/XLSX/CSV; a real AC load flow on the factory network cross-checked.
* UI helpers 18/18; `tsc` 0 errors project-wide.
* Browser against a clone of INTEG's real network: preview, 3 downloads (PDF 332 KB, XLSX 22 KB, CSV 5.7 KB), async path, run history, saved configuration, schedule run-now, no horizontal overflow at 375 px.
* Latency (full network, machine heavily loaded): previews 0.2–13 s, PDFs 2–16 s; Power Loss 12.9 s → 4.9 s after removing an O(n²) lookup.

## 4. Bugs found and fixed
Empty/non-converged load flow printed as zeros (now "not available"); rejected scope requests left a failed run row; counts printed as "10.00" in PDFs; Feeder "warning" count included critical feeders; Power Loss stage gaps computed from rounded values; two tests sent wrong settings payload shape.

## 5. Gaps / deviations
* Engine "auto" two-decimal format shows 0.9996 pu as "1.00" in PDF/XLSX (UI shows four decimals; CSV/XLSX cells hold exact values) — consider a per-column precision option in ENGINES-B's renderer.
* Power Loss billing table only appears when `billing_records` has data (real network does; tested with inserted rows).
* Forecast-based findings need 14 days of history; the integrated DB had ~3 days → labelled fallback.
* Not checked: opening the XLSX in Excel itself; Docker image.
* Verified against its own Vite with a stub config because another stream's unfinished page blanked the shared dev app.
