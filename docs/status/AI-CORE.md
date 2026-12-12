# AI-CORE — status (LLM provider layer · RAG knowledge base · Text-to-SQL NLQ · /nlq · /knowledge)

Owner scope: `main/backend/app/modules/ai/**`, `main/backend/tests/ai/**`, `main/backend/requirements-ai.txt`, `main/frontend/src/modules/{nlq,knowledge}/**`.
Endpoint table: `docs/05_MAIN_API_CONVENTIONS.md` §7 (AI-CORE) · table notes: `docs/03_DATA_MODEL.md` §4 (AI-CORE).
*(This file is updated incrementally — see the "Progress log" at the bottom for what was last verified.)*

## 1. How to run
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"
& "$dev\venv-devstack\Scripts\python.exe" scripts\devstack.py up                     # Postgres :55432 (+MQTT) — already running
# one-time: venv + dev DB
python -m venv $dev\venv-main-ai ; & $dev\venv-main-ai\Scripts\python.exe -m pip install -r main\backend\requirements-all.txt
# tests (own DB discom_main_test_ai, created/dropped by the fixtures; ~3-4 min)
cd main\backend ; & $dev\venv-main-ai\Scripts\python.exe -m pytest tests/ai -q -p no:cacheprovider
# dev backend on :8070 against the seeded dev DB discom_main_ai (deterministic dataset, see tests/ai/seed_data.py)
$env:DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_ai"
& $dev\venv-main-ai\Scripts\python.exe -m tests.ai.dev_seed                           # idempotent seed
& $dev\venv-main-ai\Scripts\python.exe -m uvicorn app.main:app --port 8070
# UI: cd main\frontend ; $env:VITE_API_PROXY="http://127.0.0.1:8070" ; npm run dev -- --port 3070
```
Optional LLM (never required): set `ai.provider` (`openai_compatible` | `ollama`), `ai.base_url`, `ai.model`, `ai.api_key` in `/admin/config`.
`ai.nlq_mode` (not in the seeded registry; `get_setting` default `auto`): `deterministic` forces the planner even when a provider is configured.
`ai.use_embeddings=true` enables embedding rerank in RAG when the provider has an embeddings endpoint.

## 2. Built (RTM)
| Capability | RTM | Where |
|---|---|---|
| Provider interface `none` (default) / `openai_compatible` / `ollama`: chat, complete, embed, tool-calling, JSON mode, retries/back-off, timeouts, connection test, per-call audit (prompt **hash** only), settings-driven, never required to start | X2.3b/d, rule 7 | `ai/llm/*` |
| Knowledge base: ≥15 seeded **synthetic** SOP/policy/KPI/glossary/data-dictionary documents, heading-aware chunking, BM25 (title/section boost, acronym synonyms), optional embedding rerank, uploads (PDF/DOCX/XLSX/CSV/TXT/MD/JSON) with section/page citations, extractive answer with sources | X2.3b | `ai/rag/*`, `ai/kb_seed/*.md` |
| **Per-chat documents** — stored with the session, searchable only in that session, never in KB search/listing, deleted with the chat; parameter/assumption extraction from the upload | RFP agent §iii | `rag.service.search_chat_docs / retrieve`, `router.py` |
| Text-to-SQL: schema catalog (allow-list, introspected), deterministic planner (8 BRIEF examples, D5 chain, ~12 intents), LLM path (schema-grounded prompt + few-shot + previous query, one repair attempt, planner fallback), sqlglot validator, AST-level org-scope injection, read-only role + READ ONLY txn + timeout + row cap, table/ECharts chart recommendation, explanations, provenance, CSV/XLSX export, sessions/history/audit | X2.4a/b/c, A11, A12 | `ai/nlq/*`, `ai/chat/*` |
| `/nlq` and `/knowledge` pages | X2.4, X2.3b | `main/frontend/src/modules/{nlq,knowledge}` |

## 3. Verified (all run on 2026-11-12 against real PostgreSQL 16, pandas 2.3.3)
**Backend `pytest tests/ai` → 148 passed** (~81 s; DB `discom_main_test_ai`):
| File | Tests | What it proves |
|---|---|---|
| `test_security.py` | 54 | 43 blocked statement classes (DML/DDL/COPY/SET/SELECT INTO/FOR UPDATE/EXPLAIN/DO/CALL, multi-statement, users/audit/app_settings/connector tables, system catalogs, `pg_sleep`/`set_config`/`pg_read_file`/`lo_import`/`dblink`, unknown/secret columns, cartesian joins, empty/syntax) each with its exact error code; comments cannot hide a payload (SQL is re-generated from the AST); LIMIT enforced/clamped; **executor refuses writes even when the validator is bypassed**; statement timeout; read-only role cannot read `users`; row cap; `%` in LIKE; `/nlq/sql` blocks + audits (`denied`); 401/403 |
| `test_nlq_queries.py` | 24 | the 8 BRIEF examples, the D5 chain and Copilot-style questions, each **cross-checked against independently computed pandas/SQL** (same ids, order and values); follow-ups keep context (filter keeps top-N + chart; "their" pins the previous 9 assets; yesterday's value equals the raw sample at t−24 h); new question is not treated as follow-up; clarification instead of guessing; configurable voltage band via settings; export CSV/XLSX; history/audit; session isolation; **org-scope** (zone-1 user sees only Zone 1 incl. raw SQL path and cannot escape via "Zone 2") |
| `test_kb.py` | 29 | 16 procedure questions retrieve the right document in top-3 (≥12/16 at top-1 asserted), citations carry doc/section/page/snippet/score; unknown topic → no results (no fabrication); RBAC; upload of md/txt/csv/xlsx/docx/pdf (PDF page citation); corrupt/unsupported → 422; **per-chat documents isolated** from KB, other chats and other users, parameters extracted, deleted with the chat |
| `test_llm.py` | 23 | provider layer (none/OpenAI-compatible/Ollama, JSON mode, tool-calls, retries/401/timeouts, embeddings, connection test, audit stores hash not prompt/key, settings-driven, key masked); **LLM-backed NLQ against a stub model**: valid SQL accepted, 6 kinds of malicious SQL blocked → deterministic fallback, repair attempt, provider-down fallback, org scope applies to LLM SQL, follow-up context passed to the model |
| `test_planner_units.py` / `test_bootstrap.py` | 18 / 3 | slot extraction, follow-up merging, time windows (IST day boundaries on the data clock); startup without an LLM, KB seeded (15 docs), catalog allow-list |
**Frontend**: Vitest 17 passed (chart builder incl. grouped/pivot/null gaps, formatters, highlighting, markdown view); `tsc` clean for `modules/nlq` and `modules/knowledge`.
**Browser (own tab, built-in pane, real backend :8070 + Vite :3070, seeded dev DB)**: login as `operator` → `/nlq`: "Run 3-step demo" executed the D5 chain — step 1 bar chart of 10 feeders (FDR-SS04-02 at 104 % first), step 2 "Refining previous query: top 10 feeders by loading · added filter: Zone 1" (9 rows, all Zone 1), step 3 "kept the same 9 assets", grouped now-vs-yesterday chart; canvases painted on all three; chart toggle bar→pie works; SQL panel shows the validated SQL; typing `DROP TABLE assets` in Edit & run shows the validator error; reload restores the 3-answer conversation from the server; `/knowledge`: 15 documents, search "what should I do when a distribution transformer is overloaded?" → SOP-01 first with highlighted terms, viewer drawer with the synthetic-material banner, upload/reindex hidden for the operator; no horizontal overflow at 375 px on either page. (Screenshots were throttled by the window compositor, so charts were verified through the DOM/canvas pixels.)

## 4. Known gaps / deviations (be blunt)
* **Data is the deterministic test dataset (`tests/ai/seed_data.py`), not simulator data**: `discom_main_integ` did not exist when I worked. Planner SQL assumes INTEG's mapping (feeders/DTs may lack `org_unit_id` → substation fallback is implemented; `outages` queries use the ALERTS schema `outages`/`outage_affected`). Re-run `pytest tests/ai` + the D5 chain on the integrated DB during the e2e phase.
* The LLM path was tested only against a stub OpenAI-compatible double; no real model was used, so prompt quality with real LLMs is unmeasured. Deterministic mode is the verified path.
* Planner coverage is ~12 intents (rank/list, profile, compare (now-vs-previous and window), count_events, losses (feeder/substation), stale, inventory, alerts, total, peak, energy_total, voltage violations). Questions outside them get a clarification with suggestions, never a guess. "Overloaded" with a top-N is interpreted as "highest loading" (stated in the answer notes).
* Technical loss = feeder energy − Σ DT energy over cumulative registers (labelled `calculated`; approximate at 15-min resolution boundaries).
* Windows > 72 h use `telemetry_hourly` when populated (the dataset exercises it only via rollups; INTEG must keep rollups scheduled). Local-day boundaries use a fixed UTC offset computed in Python (exact for Asia/Kolkata; DST zones would be off by an hour across DST changes) because the embedded Postgres lacks a tz database.
* Embedding rerank is implemented but only unit-reachable via a provider with `/embeddings`; not exercised end-to-end.
* PostGIS/Timescale untouched. `deploy/postgres/init/01-databases.sh` was edited by this stream: removed `ALTER DEFAULT PRIVILEGES … GRANT SELECT` (it would have granted the read-only role every future table, defeating the allow-list); the backend grants explicitly at startup.
* `ai.nlq_mode`, `ai.use_embeddings`, `nlq.timezone` are read with defaults but are **not** in the seeded settings registry (MAIN-PLAT file), so they are not yet editable in `/admin/config`.
* ConfirmDialog/Browser: a Vite dev server run inside the Drive tree is very slow while `main/frontend/node_modules.old-delete` exists (the watcher scans it); I used a temporary config to ignore it and deleted that config afterwards. No `npm install` was run.

## 5. Hand-off notes
* **AI-AGENTS / Copilot**: import `nlq.service.answer` (returns the structured payload incl. `state`, `provenance`, chart option), `rag.service.retrieve(db, q, session_id)` (kb vs chat sources kept separate so answers can attribute assumptions), `llm.get_provider()` (check `.available`; tool-calling supported), `chat.store` (sessions of `kind="copilot"` work with the same per-chat document endpoints). Every NLQ/LLM/tool call should keep using `audit.record`.
* **Dashboard/GRID**: the executor/validator (`nlq.validator.validate`, `executor.execute`) can be reused for safe read-only analytics SQL.
* **DEVOPS**: run the backend as a role that may `CREATE ROLE`/`GRANT` (or pre-create `discom_ro` as in `deploy/postgres/init/01-databases.sh`); env `NLQ_RO_USER/NLQ_RO_PASSWORD` must match. If the role is unavailable the executor falls back to `READ ONLY` transactions (reported in `/ai/status`).
* **Requirements**: `requirements-ai.txt` (python-docx) is included from `requirements-all.txt`.

## Progress log
* 2026-11-12 — complete: backend 148/148, frontend 17/17, browser verification as above.
