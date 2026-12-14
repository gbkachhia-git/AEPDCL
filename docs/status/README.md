# Per-stream status files

Each build stream keeps ONE file here, named after its stream (`SIM-BE.md`, `SIM-FE.md`, `MAIN-PLAT.md`, `ENGINES.md`, `MAIN-FE.md`, `INTEG.md`, `GRID.md`, `GISDASH.md`, `AI.md`, `REPORTS-ADMIN.md`, `DEVOPS.md`). Never edit another stream's file.

Required sections:
1. **How to run** (exact commands, ports, env vars)
2. **Built** — feature list mapped to RTM IDs in `docs/01_TRACEABILITY_MATRIX.md`
3. **Verified** — each claim with the evidence: test name + result, or a manual run with the observed output. If you did not run it, it is *not* verified.
4. **Known gaps / deviations from the contract** (be blunt)
5. **Hand-off notes** for other streams

The integration phase aggregates these into `docs/VERIFICATION_STATUS.md` and the final compliance matrix.

* `HIERARCHY-MAIN.md` — Region level + MSEDCL-style hierarchy in the main platform (2026-12-13).
