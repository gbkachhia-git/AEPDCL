# API documentation

| File | Content | How produced |
|---|---|---|
| [`main-api.md`](main-api.md) | every REST/WebSocket operation of the main platform (method, path, auth, **enforced RBAC permission**, summary) grouped by module | generated from the real FastAPI routes by `scripts/gen_api_docs.py` (permissions are read from each route's `require()` dependency) |
| [`simulator-api.md`](simulator-api.md) | every operation of the Grid Simulator (86) | generated from the simulator's `/openapi.json` |
| `../04_SIMULATOR_API_CONTRACT.md` | authoritative simulator ⇄ platform contract: message envelope, MQTT topics, scenarios, switching rules, insight/ack format | hand-written, maintained with a change log |
| `../05_MAIN_API_CONVENTIONS.md` | auth, RBAC matrix, WebSocket protocol, settings, per-module endpoint notes | hand-written by the module owners |

Interactive documentation (always current): main `http://localhost:8000/docs`, simulator `http://localhost:8001/docs`.

Regenerate after endpoint changes (main-backend venv; the simulator must be running for its half):
```
python scripts/gen_api_docs.py            # writes docs/api/main-api.md and docs/api/simulator-api.md
```
Conventions: base path `/api/v1`; JWT bearer auth (`/auth/login`, `/auth/refresh`); errors `{"error":{"code","message","details"}}`; pagination `?page=&page_size=` → `{items,total,page,page_size}`; time filters `range=15m|1h|24h|7d|30d|custom` with `from`/`to` (UTC ISO-8601); analytic responses carry `data_class` ∈ measured / calculated / forecast / ai_inferred / simulator.
