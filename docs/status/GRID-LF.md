# GRID-LF status — Load Flow (M5), What-If/Analysis mode, Fault levels, RMS monitoring (M6)

_Status: IN PROGRESS (updated incrementally; sections marked ✔ were actually run)._

## 1. How to run (dev, no Docker)
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"; $py = "$dev\venv-main-lf\Scripts\python.exe"
cd "D:\Google Drive\RFP\APEPDCL\setup\main\backend"
$env:DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_lf'; $env:JWT_SECRET='lf-dev-secret-lf-dev-secret-lf-dev-secret-01'
# one-off: load the live simulator's network + 48 h telemetry into my DB through the public bulk-upsert API / telemetry repository
& $py -W ignore -m tests.loadflow.sim_loader --hours 48
# dev server (core + loadflow/whatif/rms only; production app mounts all modules)
& $py -m uvicorn tests.loadflow.lf_dev_app:app --port 8050
```
Frontend: `cd main\frontend` → Vite on :3050 proxying :8050 (see README of the shell). DB `discom_main_lf` is mine; `discom_main` (:8000) is reserved for integration.

## 2. Modelling assumptions (builder: `app/modules/loadflow/model_builder.py`)
Everything below is also returned with every run (`build.assumptions`, `build.fallbacks`) and shown in the UI.
* Busbars → buses (33 kV, 11 kV sections A/B/C); each feeder → one head bus after its breaker+isolator; each DT → 11 kV tap bus + LV bus + 2-winding trafo.
* Breakers/isolators/sectionalising and tie switches are **series devices**: collapsed into the connection around them and become pandapower switches on the resulting line (open ⇒ de-energised downstream; normally-open ties are open lines you can close in What-if).
* Line impedance/length: connection `length_km/r/x` → feeder `attrs.r_ohm_per_km/x_ohm_per_km` → ACSR library (Rabbit 11 kV, Dog 33 kV) ; missing length → DT `seg_length_km` → great-circle × 1.25 (flagged) → 1 km (flagged). Rated current from feeder `rated_a`.
* PTR/DT trafo data from asset attrs (`z_pct`, `pcu_kw`→`vkr`, `pfe_kw`, `i0_pct`, taps); defaults flagged.
* **Loads** = measured DT LT-side `p_kw/q_kvar` at the snapshot (simulator DT telemetry is *net of rooftop PV*, so rooftop PV output is added back as gross load and modelled as a DER on the LV bus; ground PV sits on the 11 kV tap; BESS on its 11 kV section bus). No telemetry ⇒ fallback load = 50 % of kVA at pf 0.92, **flagged**.
* **Slack** = ideal source on each 33 kV bus at the *measured* 33 kV side voltage of its PTRs (fallback 1.00 pu, flagged). **PTR taps** = measured `tap_pos`, modelled as an LV-side ratio changer (simulator convention: +tap raises LV voltage). Verified (see §4): HV-side convention is off by ~0.31 kV.
* Topology = the registry's *current* switch states (switching history is not versioned), loads/voltages/taps = telemetry at the requested timestamp (latest, or newest sample ≤ ts within a tolerance, default 30 min).
* Loading % is current-based (pandapower) — not S/Sn like the simulator's `loading_pct`; the validation panel reports that systematic +1.4 pp DT bias instead of hiding it.

## 3. Built
Backend (`main/backend/app/modules/{loadflow,whatif,rms}`; endpoint tables in docs/05 §7):
* `loadflow/model_builder.py` registry+telemetry → `NetworkModel` (scopes network/substation/feeder; latest or historical snapshot; all fallbacks flagged). `service.py` (agent-facing Python API: `run_load_flow`, `save_run/load_study`, `overlay_for`, `compare_studies`, `feeder_profile`, `restoration_options`, `overload_relief_options`, `voltage_improvement_options`). `timeseries.py` (per-step real load flow; `measured` and `fast` modes). `validation.py` (calculated vs measured). `exports.py` (PDF/XLSX/CSV/ZIP via ENGINES-B). Tables `lf_studies`, `lf_results`.
* `whatif/` sandbox "Analysis mode" studies (`whatif_studies`): catalog of 14 edit operations, preview/save/update/duplicate/merge (conflict detection), optimisers (capacitor, tap, DER hosting, FLISR/restoration, overload relief), multi-year growth + equivalent load, model JSON export, comparison report export. Never writes to the asset registry.
* `rms/` live RMS API: classified latest values (configurable thresholds + derived unbalance), asset detail, trend with limit bands, asset/feeder/substation comparison and ranking, config (refresh interval).
* Fault levels: `GET /loadflow/faults` (IEC 60909 via ENGINES-A).
Frontend (`main/frontend/src/modules/{loadflow,whatif,rms}`): `/loadflow` (scope + snapshot picker, limits editor, 11 tabs: overview, voltage profile, buses/lines/transformers, power flow & losses, source-wise consumption, time series, compare, calculated-vs-measured, fault levels, studies, assumptions), `/whatif` (scenario builder, results with changed-region graph, optimisers, growth, saved studies), `/rms` (live table with WebSocket-driven detail, gauges, trends, compare & rank).
Dev-only support (not shipped): `tests/loadflow/{sim_loader,dev_feed,lf_dev_app}.py`, `main/frontend/vite.dev-lf.config.ts`.

## 4. Verified (evidence)
✔ **First end-to-end run on the real simulator network** (loader → `build_model` → ENGINES-A `run_ac_powerflow`, whole default network): 490 buses / 275 lines / 230 trafos / 200 loads / 12 DER / 5 shunts / 10 slacks; converged in 3 iterations; power balance mismatch 0.0 MW / 0.0 MVAr; load 47.80 MW; losses 1.39 MW (2.8 %); min voltage 0.948 pu; 1 undervoltage violation; no model-validation issues; 0 fallbacks.
✔ **Calculated vs simulator telemetry** (same snapshot; 200 DTs / 50 feeders / 30 PTRs): PTR LV voltage MAE 0.0095 kV (0.09 %), PTR LV P MAE 3.7 kW, feeder head P MAE 1.6 kW, Q MAE 1.4 kVAr, current MAE 0.11 A, DT LV voltage MAE 0.5 V, DT 11 kV tap voltage MAE 4.3 V, feeder losses MAE 0.18 kW; DT loading +1.4 pp (current- vs power-based definition). With the *wrong* (HV-side) tap convention the PTR voltage error is 0.31 kV — so the LV-side convention is the validated one.

✔ **Backend tests (pytest, real Postgres): 27 passed** — 24 hermetic (`tests/loadflow/test_loadflow_core.py`, `test_loadflow_studies.py`; factory network) + 3 on the live simulator (`test_real_network.py`, marker `sim`). Run as `python -m pytest tests/loadflow -q` (own DB `discom_main_lf_test`; run this directory on its own, not in one session with the platform tests). Passed across several runs (two assertions were corrected after the first run; the final changes were re-run individually, not as one 27-test session).
  * Physics re-computed independently from API output: power balance Σgen − Σload − Σlosses < 1e-6; every line segment re-solved with the model's R/X from its own sending-end P,Q (V_to = V_from − Z·conj(S/V), per phase) within 2e-4 pu; line loading = current / rating; DT loading within 6 pp of S/Sn; load attribution shares = 100 %.
  * Historical snapshot selection, open head-breaker ⇒ de-energised feeder + unserved load, tie closure restores it, per-run limit override, overload ⇒ critical in result AND overlay, studies persist/compare/baseline/delete, time-series steps equal individual snapshot runs (≤1e-9) and `fast` equals `measured`, PDF/XLSX/CSV/ZIP parsed back (pypdf/openpyxl), what-if never changes the registry (counts + max updated_at identical), merge conflicts, growth (loads follow (1+g)^y), RMS thresholds editable via `/settings`, validation statistics, RBAC (operator read-only, viewer none, unauthenticated 401).
  * **Real simulator network** (490 buses/275 lines/230 trafos/200 loads/12 DER/10 slacks): converges, mismatch < 1e-6, solved in < 5 s, and agrees with the simulator's measurements (PTR/DT/feeder voltages < 0.5 % MAE, feeder head P < 1.5 %, losses < 5 %, substation import < 1 %). **D4**: a `transformer_overload` scenario started in the simulator on DT-0001 → load flow shows DT-0001 > 100 % (critical, overlay critical), comparison vs the normal run reports the deviation, relief options returned as proposals, scenario stopped and loading returns < 100 %.
✔ **Frontend:** `tsc` clean for my modules; 23 Vitest tests (helpers: level mapping, chart builders, mod building, graph layout, gauges, live buffer). Driven in the built-in browser against the real backend as `engineer`: Load Flow (run substation SS01 → overview with balance mismatch ~1e-10, voltage profile chart with limit bands, bus/line/trafo tables, calculated-vs-measured table), What-If (+50 % load preset → min V 0.966 → 0.940, losses +75 %, impact in ₹/MWh), RMS (20 feeder rows, live WebSocket samples accumulating, 4 gauges, asset detail).
✔ **Runtimes** (whole default network, loaded dev box): model build 0.15–0.4 s, AC solve 0.6 s steady (1.1 s first call, incl. source tracing), API run 0.9–2.7 s, SS01 substation run 0.4–0.9 s, 18-step substation time series 5.6 s (`measured`) / 1.7 s (`fast`), capacitor optimiser 3.2 s, tap 1.4 s, growth (6 yrs) 1.7 s, fault levels 0.5 s, PDF export 2.6 s.

## 5. Known gaps / deviations (blunt)
* **Data source:** the registry/telemetry used for development came from my own dev loader/feeder (`tests/loadflow/sim_loader.py`, `dev_feed.py`), not from INTEG's hub (not yet available). The builder reads the generic registry (`assets` + `asset_connections`, devices as nodes or `via`), so it should work with INTEG's sync, but the representation INTEG chooses for sectionalising/tie switches is unverified: re-run `tests/loadflow/test_real_network.py` after INTEG lands (it loads via the same bulk-upsert API).
* Topology = *current* switch states (no switching history); loads/slack/taps are per-timestamp. A historical snapshot taken while the network was in a different configuration is not reproduced.
* Balanced positive-sequence load flow only (ENGINES-A): no per-phase unbalanced flow (unbalance is shown from RMS magnitudes). Loading % is current-based (DT bias +1.4 pp vs the simulator's S/rating, reported not hidden).
* The simulator generated a 37.7 km tie between feeders of different substations (SW-TIE-025); FLISR for FDR-SS01-01 therefore correctly reports `feasible:false` (non-convergence). That is a simulator network-generation oddity, not a load-flow bug (SIM-BE could shorten ties).
* Fault levels: IEC 60909 3-/2-/1-ph; inverter DER ignored; zero-sequence defaulted (`Dyn` vector group assumed).
* What-if economics use placeholder unit costs/energy price (₹7/kWh, loss load factor 0.35) — indicative only. Optimiser results are proposals (`requires_human_approval`).
* Overlay `GET /loadflow/overlay` is cached 20 s per (scope, ts) and recomputed on demand; GIS/SLD must treat it as `calculated`, not live telemetry.
* Not done: Docker/nginx specifics (shell's), an `alembic` revision for `lf_*`/`whatif_studies` (tables come from `create_all` like the platform), PostGIS/Timescale paths (not used by these modules), mobile-specific layouts (pages are responsive but only desktop width was visually checked).
* The hot-reload of Vite while other streams edit the shared tree reset my page state once during manual verification (not a defect of the pages).

## 6. Hand-off notes
* **GIS / SLD streams:** colour assets from `GET /loadflow/overlay?scope=network` (or a study's `/overlay`): `{asset_id:{level: normal|warning|high|critical|de_energized, color, loading_pct, vm_pu, vm_kv, p_kw, status}}`, `data_class: calculated`; keep it visually distinct from measured RMS colouring.
* **AI agents:** import `app.modules.loadflow.service` / `app.modules.whatif.service` (functions documented in docs/05 §7). `restoration_options`, `overload_relief_options`, `voltage_improvement_options` return proposals only; switching must go through the human-approval flow.
* **ALERTS:** deep-link `/loadflow?asset=<id>&run=1` (auto-resolves feeder/substation scope and runs) and `/whatif`; `/loadflow?scope=feeder&scope_id=…&ts=…` for a historical snapshot.
* **Dev servers I leave running:** none (backend :8050 and Vite :3050 stopped).
* Files outside my folders I created: `main/frontend/vite.dev-lf.config.ts` (dev only), `main/backend/requirements-all.txt` pin untouched.
