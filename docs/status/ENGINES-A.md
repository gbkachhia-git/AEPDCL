# ENGINES-A status — network model, limits, load flow, faults, what-if

_Status: BUILT + VERIFIED — 76 tests green after the final change (15 s), incl. the optimiser speed-up (see §5)._

## 1. How to run
```powershell
# venv lives OUTSIDE the Drive folder
$py = "$env:LOCALAPPDATA\discom-dev\venv-main-engines-a\Scripts\python.exe"
cd "D:\Google Drive\RFP\APEPDCL\setup\main\backend"
& $py -m pytest tests/engines/test_limits.py tests/engines/test_loadflow_math.py tests/engines/test_faults.py tests/engines/test_whatif.py -q -p no:cacheprovider -W ignore
```
Pure Python (no DB / FastAPI). Dependencies: `main/backend/requirements-engines.txt`.
**Tested versions:** Python 3.12.3 · pandapower **3.5.6** · numpy **2.4.6** · pandas **2.3.3** · scipy 1.18.1 · networkx 3.7 · pytest 9.2.0.
**Pinning constraint (read from the installed package metadata):** pandapower 3.5.6 *requires* `pandas~=2.3`, `numpy>=1.26,<2.5`, `scipy>=1.15`, `networkx~=3.6`. A **pandas 3.x environment (ENGINES-B reported 3.1) cannot install pandapower 3.5.6** — the integrated backend must pin `pandas>=2.3,<3` (tested 2.3.3) and ENGINES-B code must run on pandas 2.3.

## 2. Public API (all in `app.engines`)
```python
# network_model.py
NetworkModel(name, base_mva, f_hz, buses, lines, trafos, loads, ders, shunts, ext_grids, switches, meta)
  .to_dict() / NetworkModel.from_dict(d) / .copy() / .validate() -> list[Issue] / .is_valid
  .graph() / .islands() / .supplied_buses() / .unsupplied_buses() / .path_to_source(bus) / .radial_parents(src)
  .subnetwork(bus_ids) / .substation_scope(ext_grid_id) / .summary() / .get(kind, id)
build_sample_network(n_substations=1, trafos_per_substation=3, feeders_per_substation=5, dts_per_feeder=4, seed=7, with_ties=True, n_solar=0, ...)  # n_substations=10 -> default demo scale
from_feeder_chain(n_dt=4, dt_kva=500, dt_load_fraction=0.7, pf=0.92, segment_km=1.5, conductor="Dog", pt_mva=10, with_pt=True, ...)
# limits.py
Limits(...)  Limits.from_settings({"threshold.voltage.normal_low": ...})  classify_voltage/loading/frequency/pf/temperature(x, limits=None)
voltage_direction, worst, colour_for, loading_colour, voltage_colour, COLOURS
# loadflow/
run_ac_powerflow(model, options: PFOptions=None, limits: Limits=None, built: BuiltNet=None) -> dict      # docs/03 §3 schema + load_attribution, branch_attribution, bus_source_shares, source_tracing
run_timeseries(model, timestamps, *, load_scale=None, load_vectors=None, load_q_vectors=None, der_vectors=None, der_q_vectors=None, options=None, limits=None, bus_ids=None, line_ids=None, trafo_ids=None, warm_start=True) -> dict
compare_cases(base, scenario, labels=("base","scenario"), top_n=15) · voltage_profile(result, path_buses, model=None) · feeder_path(model, end_bus)
current_unbalance_pct / voltage_unbalance_pct / voltage_unbalance_factor_pct · build_pandapower_net(model, short_circuit=False, include_der=True) -> BuiltNet · trace_sources(...)
# faults/
short_circuit(model, fault_types=("3ph","2ph","1ph"), case="max"|"min", bus_ids=None, r_fault_ohm=0, x_fault_ohm=0) -> dict   # IEC 60909 I''k, S''k per bus
fault_duty_violations(result, rating_ka_by_vn=None, margin_pct=0) · open_phase_indicator(i_r,i_y,i_b, v_r=None,...) · source_impedance(model, head_bus)
estimate_fault_location(model, head_bus, i_fault_ka, fault_type="3ph", *, v_prefault_ll_kv=None, voltage_factor=1.0, z_source_ohm=None, z0_ratio=3.0, end_tolerance=0.01) -> dict(candidates[], ambiguous, status)
# whatif/
apply_modifications(model, mods) -> WhatIfOutcome(model, diff, proposed, warnings)      # ops listed in whatif/modifications.py docstring; input never mutated; new elements proposed=True
compare_results(base, scenario, diff=None, *, energy_price_inr_per_kwh=7, loss_load_factor=0.35, cost_table=None) · estimate_cost(diff, cost_table=None) · run_whatif(model, mods, ...)
suggest_capacitor_placement(model, *, candidate_buses=None, sizes_mvar=(0.1,0.2,0.3,0.6), max_banks=3, max_candidates=10, scope_buses=None, ...) · suggest_tap_setting(model, trafo_ids=None, *, tap_window=4)
der_hosting_capacity(model, bus_id, *, max_mw=5, tolerance_mw=0.01, allow_reverse_flow=True)
restoration_options(model, faulted, *, max_rounds=3) · flisr_options(model, feeder_id) · overload_relief_options(model, trafo_id, *, target_loading_pct=100)
equivalent_load_factor(growth, discount, years) · apply_equivalent_load(...) · WhatIfSession (in-place switch/tap/rating/DER/shunt edits, warm-start solves)
```
Every result dict carries `data_class: "calculated"`; switching proposals carry `requires_human_approval: true` (nothing is executed here).

## 3. Verified (evidence)
Final run (after all changes): **76 passed in 15.3 s** — `test_limits` 22 · `test_loadflow_math` 26 · `test_faults` 10 · `test_whatif` 18 (incl. equivalent load). (Before the optimiser rewrite the same 76 took 181 s under machine load.)
* Closed-form 2-bus (V, I, P/Q losses, 3 load levels) agrees with pandapower to 1e-6 rel (`test_two_bus_*`).
* Power balance Σgen − Σload − losses < 1e-6 MW/MVAr on a 30-bus radial feeder, a 1-substation 3-PTR network, and the 440-bus default network (`test_power_balance_*`, `test_default_network_scale_*`).
* Transformer loading = current-based (S/Sn)/V_pu, max of HV/LV side (`test_transformer_loading_equals_s_over_sn`); overload flagged critical.
* DER reverse flow gives negative head-of-feeder P; source tracing: per-source generation = served load + attributed losses (residual < 1e-6 MW), shares sum to 100 %.
* Islanding: open line/switch ⇒ `de_energized` buses, `unserved_load` violations, balance still closes; clear errors for missing slack / unknown bus / non-convergence.
* Time series equals individually-run snapshots (1e-5 rel). IEC 60909: 33 kV bus I''k = Sk/(√3·Un); 11 kV bus matches a hand calculation (K_T-corrected) within 1 %; I2=√3/2·I3; fault-location round-trip recovers T1/T3/T4 within 3 %.
* What-if outputs re-verified independently (apply the recommended modifications via `apply_modifications` → fresh load flow → identical numbers): capacitor placement, tap setting (+idempotent), tie restoration, overload relief (transfer / upgrade / shed), hosting capacity bisection (limit ok, limit+0.05 MW violates).
* Bug found by tests & fixed: feasibility used critical-violation *count*; now compares the *set* of new critical elements.

## 4. Known limitations
* Balanced positive-sequence AC power flow only (no per-phase unbalanced flow); unbalance helpers work on RMS magnitudes.
* Fault location: single-ended, positive-sequence, zero fault resistance, no load/DER infeed; ambiguous across laterals (returns all candidates).
* Short-circuit: inverter DER ignored; zero-sequence data defaulted (r0=3·r1 …) unless provided on elements.
* Optimisers are greedy / scan-based planning aids for a single load snapshot (not global optima). Costs are indicative placeholders (`DEFAULT_COSTS_INR`).
* Loading % is current-based like pandapower (not S/Sn). pandapower cold-solve overhead is ~25–30 ms per run on small nets.
* DB→`NetworkModel` builder is NOT here (GRID stream); `Bus.substation_id` should be filled by it (used for scoping).

## 5. Performance (recorded; default-size network = 10 substations / 30 PTR / 50 feeders / 200 DT / 440 buses, Windows dev box, other streams running concurrently so figures vary ±2×)
| Operation | Time |
|---|---|
| `run_ac_powerflow` whole default network (build + solve + full result dict + source tracing) | **0.21 s** steady state, 0.33 s first call (requirement < 5 s ✔; asserted in `test_default_network_scale_converges_under_five_seconds`) |
| same without source tracing | 0.09 s |
| `run_timeseries`, 24 steps, whole network (net reused, warm start) | 0.7 s |
| `short_circuit` 3ph/2ph/1ph, all 440 buses | 0.5 s |
| `restoration_options` (line fault) / `flisr_options` (4 sections) | 0.26 s / 1.9 s |
| `overload_relief_options` (PTR at 105 %) | 0.6 s |
| `suggest_capacitor_placement` whole network, 3 banks / one-substation scope | 1.0–2.6 s / 0.8–1.7 s |
| `suggest_tap_setting` 3 PTRs of a substation / all 30 PTRs | 1.3 s / 5.7–10 s |
| `der_hosting_capacity` | 0.65 s |
| `run_whatif` (modify + 2 load flows + compare + cost) | 0.46 s |

How the optimisers were sped up (capacitor placement on a 14-bus feeder: **8.0 s → 0.55 s**, whole 440-bus network 1.0–2.6 s; results identical — same banks, loss difference vs an independent recomputation = 0.0):
1. Profiling showed 80 % of the time in `build_pandapower_net`/`create_empty_network` (a fresh net per candidate). Now: one net per study, edited **in place** (`WhatIfSession`: switches, service state, taps, ratings, DER output, shunt add/move/remove).
2. Inner loops use `session.solve(warm=True)` (pandapower `init="results"`, only while topology is unchanged) and `session.light()` (summary arrays read directly from `net.res_*`), not full result-dict extraction (reused-net evaluation ≈ 29 ms vs 217 ms).
3. Capacitor placement screens (bus, size) pairs with the classical loss-sensitivity estimate `Σ R_k(Q_k² − (Q_k − q)²)/V_k²` and verifies only the top `screen_top` (default 8) + the two lowest-voltage buses with a real load flow (`screen_top ≥ #pairs` ⇒ exhaustive).
4. Tap setting: steepest descent over integer taps (3–6 solves) instead of scanning the window — identical result to `exhaustive=True` on all 30 PTRs; fixes all voltage violations of the test network (0 buses out of band afterwards).
5. `build_pandapower_net` deep-copies a cached empty-net template (10 ms vs 90 ms) and uses bulk creators (0.1 s vs 11 s for 440 buses). Restoration re-uses one net for baseline and fault.
All **reported** numbers (before/after snapshots) still come from cold solves, so they equal an independent `apply_modifications` + `run_ac_powerflow` exactly (tests assert this).

## 6. Hand-off notes
* GRID stream: build `NetworkModel` from DB (`assets`, `asset_connections`, `telemetry_latest|telemetry@ts`); set `Bus.substation_id`, `Line.feeder_id`, `Trafo.feeder_id`, `Load.feeder_id` (used for scoping and loss-by-feeder), mark normally-open ties with `SwitchEl.normally_open=True` (tie = line + open line switch, or bus-bus switch).
* pandapower quirks handled in `loadflow/builder.py` (do not "simplify"): trafos need `tap_changer_type="Ratio"` or `tap_pos` is silently ignored; bulk creators can't take a string `vector_group` list; zero-length lines are clamped to 0.1 m.
* Pin for integration: `pandapower==3.5.6`, `numpy==2.4.6`, `pandas==2.3.3`, `scipy==1.18.1`, `networkx==3.7` (all tested together). pandas 3.x untested here.
