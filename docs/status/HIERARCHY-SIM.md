# HIERARCHY-SIM — MSEDCL-style organisation hierarchy in the simulator (2026-12-13)

Scope: simulator backend + simulator portal only. `main/**` and `tests/e2e/**` untouched (the MAIN side is a separate task).

## What changed
* New **`region`** org level: `DISCOM → Region → Zone → Circle → Division → Sub-division → Substation`. Config key `regions` (default 1, 1 ≤ regions ≤ zones, zones split evenly, remainder to the first regions). Region ids `R1`, `R2`, …
* **ID stability:** the only new ids are the region units; every other org-unit id, asset id, connection and tie id is identical to the old 5-level generator for the default config (test against a captured baseline, `tests/data/baseline_ids_v1.json`). Only change in structure: each zone's `parent_id` = its region (was `DISCOM-01`), region's `parent_id` = `DISCOM-01`.
* **Names from an editable file:** `simulator/backend/app/network/names/msedcl_pune.json` (shipped default, placeholder names, `_note` says so) + loader `app/network/naming.py`. Env `SIM_NAMES_FILE` (absolute path) overrides; invalid/missing file -> warning + shipped default; short lists -> generic `Zone 3` / `Locality 11`. How to edit: `app/network/names/README.md`. Docker: mount the file read-only and set `SIM_NAMES_FILE` (documented in `simulator/backend/README.md`; compose not edited).
* **Pune default geography:** `centre_lat/centre_lon` = 18.5204 / 73.8567 (radius 25 km unchanged); GIS disclaimer, portal map default/disclaimer, mock server, docs updated.
* **API:** `/network/hierarchy` nests one level deeper, org nodes carry `level_label`, `substation_count`, `feeders`, `distribution_transformers`; root carries `level_labels`. `/network/config` returns `level_labels`, `names_source` and the config merged over defaults. Substation and feeder `attrs` gain `region` (substations also `subdivision`). Asset `org_unit_id` unchanged. Substation asset names: `SSnn <Locality> 33/11 kV S/S (synthetic)` (was `... 33/11 kV (synthetic)`). Contract: `docs/04` §5, §8, §10, §12 (2026-12-13).
* **Portal (Network page):** hierarchy tree shows Region level, level chips/title use `level_labels`, tree opens to depth 3; config form has a validated `Regions` input (whole number ≥ 1, ≤ zones) with labels from `level_labels`.

## How to run
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"
& "$dev\venv-devstack\Scripts\python.exe" scripts\devstack.py up
cd simulator\backend
$env:SIM_AUTOSTART="true"; & "$dev\venv-sim-be\Scripts\python.exe" -m uvicorn app.main:app --port 8001     # fresh DB -> new hierarchy/names/Pune
# custom names:  $env:SIM_NAMES_FILE="C:\path\my_names.json"   (applied on (re)generation)
& "$dev\venv-sim-be\Scripts\python.exe" -m pytest tests -q                                                 # discom_sim_test
```
**Existing databases are NOT migrated.** A simulator DB seeded before this change keeps its stored config (Ahmedabad centre, 5 levels, old names) until the network is regenerated with the new defaults (portal: Network → Configuration → *Load defaults* → Regenerate; or `POST /network/generate` with the default config incl. `regions`, `centre_lat`, `centre_lon`). Regeneration clears history/events/alarms. The main app must then re-sync master data.

## Exact org-unit output for the default network (seed 20261111, shipped names file)
| unit_id | level | name | parent_id |
|---|---|---|---|
| DISCOM-01 | discom | MSEDCL (synthetic demo) |  |
| R1 | region | Pune Region | DISCOM-01 |
| Z1 | zone | Pune Zone | R1 |
| Z1-C1 | circle | Rastapeth Urban Circle | Z1 |
| Z1-C1-D1 | division | Rastapeth Division | Z1-C1 |
| Z1-C1-D1-S1 | subdivision | Shivajinagar Sub-division | Z1-C1-D1 |
| Z1-C1-D1-S2 | subdivision | Camp Sub-division | Z1-C1-D1 |
| Z1-C1-D2 | division | Nagar Road Division | Z1-C1 |
| Z1-C1-D2-S1 | subdivision | Kharadi Sub-division | Z1-C1-D2 |
| Z1-C1-D2-S2 | subdivision | Viman Nagar Sub-division | Z1-C1-D2 |
| Z1-C2 | circle | Ganeshkhind Urban Circle | Z1 |
| Z1-C2-D1 | division | Ganeshkhind Division | Z1-C2 |
| Z1-C2-D1-S1 | subdivision | Aundh Sub-division | Z1-C2-D1 |
| Z1-C2-D1-S2 | subdivision | Baner Sub-division | Z1-C2-D1 |
| Z1-C2-D2 | division | Kothrud Division | Z1-C2 |
| Z1-C2-D2-S1 | subdivision | Kothrud Sub-division | Z1-C2-D2 |
| Z1-C2-D2-S2 | subdivision | Warje Sub-division | Z1-C2-D2 |
| Z2 | zone | Baramati Zone | R1 |
| Z2-C1 | circle | Baramati Circle | Z2 |
| Z2-C1-D1 | division | Baramati Division | Z2-C1 |
| Z2-C1-D1-S1 | subdivision | Baramati Urban Sub-division | Z2-C1-D1 |
| Z2-C1-D1-S2 | subdivision | Baramati Rural Sub-division | Z2-C1-D1 |
| Z2-C1-D2 | division | Indapur Division | Z2-C1 |
| Z2-C1-D2-S1 | subdivision | Indapur Sub-division | Z2-C1-D2 |
| Z2-C1-D2-S2 | subdivision | Bhigwan Sub-division | Z2-C1-D2 |
| Z2-C2 | circle | Solapur Circle | Z2 |
| Z2-C2-D1 | division | Solapur Urban Division | Z2-C2 |
| Z2-C2-D1-S1 | subdivision | Solapur East Sub-division | Z2-C2-D1 |
| Z2-C2-D1-S2 | subdivision | Solapur West Sub-division | Z2-C2-D1 |
| Z2-C2-D2 | division | Pandharpur Division | Z2-C2 |
| Z2-C2-D2-S1 | subdivision | Pandharpur Sub-division | Z2-C2-D2 |
| Z2-C2-D2-S2 | subdivision | Mangalwedha Sub-division | Z2-C2-D2 |

Substations (asset `org_unit_id` = its sub-division; attrs carry region/zone/circle/division):

| asset_id | name | org_unit_id (sub-division) | region | zone | circle | division |
|---|---|---|---|---|---|---|
| SS01 | SS01 Hadapsar 33/11 kV S/S (synthetic) | Z1-C1-D2-S1 | R1 | Z1 | Z1-C1 | Z1-C1-D2 |
| SS02 | SS02 Kothrud 33/11 kV S/S (synthetic) | Z1-C2-D1-S1 | R1 | Z1 | Z1-C2 | Z1-C2-D1 |
| SS03 | SS03 Hinjewadi 33/11 kV S/S (synthetic) | Z1-C1-D1-S2 | R1 | Z1 | Z1-C1 | Z1-C1-D1 |
| SS04 | SS04 Wakad 33/11 kV S/S (synthetic) | Z1-C1-D1-S1 | R1 | Z1 | Z1-C1 | Z1-C1-D1 |
| SS05 | SS05 Baner 33/11 kV S/S (synthetic) | Z1-C2-D2-S1 | R1 | Z1 | Z1-C2 | Z1-C2-D2 |
| SS06 | SS06 Kharadi 33/11 kV S/S (synthetic) | Z2-C1-D1-S2 | R1 | Z2 | Z2-C1 | Z2-C1-D1 |
| SS07 | SS07 Pimpri 33/11 kV S/S (synthetic) | Z2-C1-D2-S1 | R1 | Z2 | Z2-C1 | Z2-C1-D2 |
| SS08 | SS08 Chinchwad 33/11 kV S/S (synthetic) | Z2-C2-D2-S1 | R1 | Z2 | Z2-C2 | Z2-C2-D2 |
| SS09 | SS09 Shivajinagar 33/11 kV S/S (synthetic) | Z2-C1-D1-S1 | R1 | Z2 | Z2-C1 | Z2-C1-D1 |
| SS10 | SS10 Katraj 33/11 kV S/S (synthetic) | Z2-C2-D1-S1 | R1 | Z2 | Z2-C2 | Z2-C2-D1 |

Counts: 1 DISCOM, 1 region, 2 zones, 4 circles, 8 divisions, 16 sub-divisions (31 org units), 10 substations, 50 feeders, 200 DTs, 2 000 meters/consumers, 10 solar, 2 BESS. Unit names are by-index placeholders and do NOT follow geography (e.g. "Kharadi" substation sits in "Baramati Zone"); they are not official MSEDCL names.

## Tests (venv-sim-be, Postgres :55432, MQTT :1883, DB `discom_sim_test`)
* New `tests/test_hierarchy_names.py` (23 test items): region level + parents; ID/link/connection stability vs baseline; Pune default; `regions: 2` and uneven 3-region split + invalid `regions`; determinism (org + assets + connections); default names file content; custom file via `SIM_NAMES_FILE`; short-list fallback; 7 invalid-file variants -> default + warning; missing file; edit pickup; `/network/hierarchy` nesting + counts + labels; `/network/config` (`regions`, labels, 422s); asset attrs/GIS.
* Updated `tests/test_api_contract.py`: hierarchy test (Region level), GIS coordinate/bbox checks (Pune).
* Frontend: `tsc --noEmit` clean; `vite build` to `%LOCALAPPDATA%\discom-dev\dist\sim-test` OK; `vitest run` 30/30 (28 + region validation + label tests).
* **Full simulator suite, one run: `pytest tests -q` -> 149 passed, 0 failed (5 min 44 s)** (previously 126; +23 new; output kept in `%LOCALAPPDATA%\discom-dev\pytest_hier_full.txt`).

## NOT verified
* Not run against a live :8001 simulator / regenerated live DB (stack was down by design); the portal Network page was type-checked and built but **not viewed in a browser**.
* `regions: 2` is verified at generator level only (no regenerate through the API/DB, no hierarchy endpoint on a 2-region DB).
* Names edited in the file after generation do not rename existing units until regenerate (by design); `level_labels` are read live.
* Docker / compose volume mount for `SIM_NAMES_FILE` documented, not run. Alembic: `org_units.level` is a plain string column, no migration needed (not run).
* Main-platform consumers (sync, GIS, org tree) not touched or tested; they still see `zone`-parented units only after re-sync, and old stored zone parent `DISCOM-01` vs new `R1`.
