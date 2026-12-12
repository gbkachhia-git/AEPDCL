# AI Configuration Guide — LLM provider, knowledge base, Text-to-SQL, agents

Evidence and limits are in `docs/status/AI-CORE.md`, `AGENTS.md`, `COPILOT.md`. Everything below was implemented and tested **in deterministic mode**; the LLM path was exercised only against a scripted stub model.

## 1. Deterministic mode is the default (no LLM, no API key)
`ai.provider = none` ⇒ rule-based intent routing, template/grammar Text-to-SQL, rule-based agents, BM25 retrieval. The application starts and every demo works. The UI shows a **mode badge** ("Deterministic engine" or "LLM: <model>") on the NLQ and Copilot pages. A missing key, a down provider or a provider error never blocks anything — the deterministic path answers instead.

## 2. Configuring a provider (optional)
Admin → Configuration → category **ai** (admin permission `admin:config`; secrets are write-only and masked):

| Setting | Meaning |
|---|---|
| `ai.provider` | `none` \| `openai_compatible` \| `ollama` |
| `ai.base_url` | e.g. `https://api.example.com/v1` (OpenAI-compatible) or `http://host:11434` (Ollama) |
| `ai.model` | model name served by that endpoint |
| `ai.api_key` | secret; may also be supplied as env `LLM_API_KEY` |
| `ai.temperature` | default 0.1 |
| `ai.max_tool_steps` | max tool-calling steps per request (default 12) |
| `copilot.llm_enabled` | `false` = Copilot always deterministic even if a provider is set |
| `copilot.history_messages`, `copilot.rate_limit_per_min`, `copilot.investigation_timeout_s` | Copilot context / throttling |
Read with defaults but **not yet in the settings registry** (not editable in the UI): `ai.nlq_mode` (`auto` / `deterministic`), `ai.use_embeddings` (embedding re-rank when the provider has an embeddings endpoint), `nlq.timezone`.
A *connection test* endpoint exists (`/api/v1/ai/…`, see `docs/api/main-api.md`). Provider calls are audited with a **hash** of the prompt, latency and provider — never the prompt text or key. Local models (Ollama, vLLM, llama.cpp servers exposing an OpenAI-compatible API) work the same way; no paid service is required.

**LLM output is untrusted.** It can only (a) propose SQL that passes the same validator/executor as every other query, (b) choose among whitelisted tools/workflows. A malicious or wrong result is blocked and the deterministic engine answers.

## 3. Knowledge base and RAG
* 15 seeded **synthetic** documents (SOPs for overload response, outage restoration, voltage regulation, safe-switching rules, asset maintenance, loss methodology, alert policy, KPI definitions, glossary, data dictionary…) are indexed at start. Retrieval is BM25 with title/section boost and acronym synonyms (+ optional embedding re-rank). Answers carry **citations** (document, section, page, snippet, score); when nothing matches, the answer says so — no fabrication.
* Manage under `/knowledge` (permission `knowledge:manage`): upload PDF/DOCX/XLSX/CSV/TXT/MD/JSON, delete, reindex, search with highlighted snippets.
* **Per-chat documents** (attach in Copilot/NLQ): visible only to that chat session, never added to the KB or other users' searches, deleted with the chat; outputs distinguish assumptions taken from the upload from enterprise data (RFP requirement).

## 4. Text-to-SQL security model (module `/nlq`)
Layers, all enforced server-side:
1. **Allow-list catalog** of tables/columns (assets, connections, consumers, org units, telemetry (+rollups), alerts, outages, …) with descriptions/synonyms. **Excluded:** users, credentials, audit log, settings, integration secrets, system catalogs.
2. **Validator (sqlglot):** exactly one statement; `SELECT`/`WITH` only; no DML/DDL/COPY/SET/EXPLAIN/DO/CALL; function allow-list (`pg_sleep`, `set_config`, `pg_read_file`, `lo_import`, `dblink`… blocked); unknown or secret columns rejected; cartesian-join heuristic; forced `LIMIT`; comments cannot smuggle payloads. Tested with 43 attack classes.
3. **Org-scope injection:** the user's organisation-unit scope is added to the query AST, so users only see data in their scope.
4. **Executor:** read-only database role `discom_ro` (SELECT on the allow-list only; created/refreshed at each app start by `ensure_ro_role`; env `NLQ_RO_USER` / `NLQ_RO_PASSWORD`; `default_transaction_read_only=on`), `READ ONLY` transaction, statement timeout, row cap. If the role cannot be created the executor falls back to read-only transactions (reported in `/ai/status`). The application's DB user must be able to `CREATE ROLE`/`GRANT`, or pre-create the role as in `deploy/postgres/init/01-databases.sh`.
5. Every answer shows the **generated SQL, status, execution time, row count, data source and timestamp**; export CSV/Excel.
Conversation context: a structured *query state* (entity, metric, filters, time window, previous result IDs) is stored per session so follow-ups ("Filter only Zone 1", "Compare their loading with yesterday") refine the previous query. Limits: ~12 intents; anything else gets a clarification with suggestions, never a guess. Local-day boundaries use a fixed UTC offset (exact for Asia/Kolkata).

## 5. Agents and human-in-the-loop governance
* **10 agents** (Grid Monitoring, Load Forecasting, Fault Detection, Power Loss Analytics, Asset Health, Voltage Optimization, Outage Management, Energy Analytics, Network Planning, Report Generation) over **32 typed tools**: 18 read, 11 analyse, 1 propose, 2 execute. Agents hold read/analyse/propose permissions only; **execute-class tools exist but no agent or orchestrator whitelist contains them**.
* **Workflows:** transformer overload, high power loss, voltage violation, feeder outage, executive summary ("investigate all critical issues…"), generic investigate. Every step is persisted (tool, input, output, evidence, confidence, `data_class`, duration) and shown live in `/agents`.
* **Approval gate:** agents only create **proposals** (with payload hash, expected impact, alternatives, expiry — `agents.proposal_ttl_min`, default 60). A human with `ai:approve` (plus `ops:switch` for switching) approves or rejects; approval is single-use. Execute-class tools re-check the persisted approval in the database on every call; tampered, expired, replayed or rejected proposals are refused (13 tests prove no execute without approval). A dry-run on the simulator precedes real switching; approved switching runs **on the simulator only**; effects are verified from live telemetry.
* **Alert-triggered investigations** (`agents.auto_investigate`, default **off**) run read-only as a restricted system principal that cannot approve anything.
* Other settings: `agents.worker_threads` (4), `agents.verify_timeout_s` (45), `agents.max_issues_in_summary` (5), `agents.auto_investigate_dedupe_min` (15). Env `AGENTS_WORKERS=false` disables the scheduler/alert subscription.
* **Agent Builder:** authorised users (`ai:agents:manage`) define agents without code — objective, instructions, business rules, allowed tool subset (never execute-class), a playbook of tool steps with `{{params.x}}` / `{{steps.s1.output.y}}` templating and `if`; versioned; schedulable (interval or daily IST). Scheduled runs execute as their creator.
* **Capacitor / tap-changer recommendations** are advice plus a verified publication to SCADA; the simulator exposes no set-point API, so they cannot be executed.

## 6. Labelling and explainability
Every result is labelled `measured / calculated / forecast / ai_inferred / simulator`; recommendations list evidence, confidence basis (statistical or rule-based — stated), and alternatives considered. Forecasts need ≥14 days of history; with less, a clearly labelled low-confidence seasonal projection is shown. Health-index weights and the assumed transformer age (10 years when commissioning date is unknown) are **uncalibrated heuristics**; remaining-life figures are indicative.

## 7. Audit
All logins, approvals, tool calls, publications, switching and provider calls are written to the append-only audit log (`/admin/audit`; updates and deletes are blocked by a database trigger).
