"""Sweep every parameter-less GET endpoint of the main API and report anything that answers 5xx.

    python tests/e2e/sweep_get.py [base_url=http://127.0.0.1:8000] [--json out.json]

Run it (a) against the populated canonical stack and (b) against an EMPTY database right after boot — a user can hit
any page before the first master sync has finished, and no endpoint may ever answer 500.
Required query/path parameters are skipped (path templates and endpoints with required query params).
"""
from __future__ import annotations

import json
import sys
import time

import requests


def sweep(base: str = "http://127.0.0.1:8000", user: str = "sysadmin", password: str = "Demo@12345") -> dict:
    r = requests.post(base + "/api/v1/auth/login", json={"username": user, "password": password}, timeout=30)
    r.raise_for_status()
    h = {"Authorization": "Bearer " + r.json()["access_token"]}
    spec = requests.get(base + "/openapi.json", timeout=30).json()
    results = []
    for path, item in sorted(spec["paths"].items()):
        op = item.get("get")
        if not op or "{" in path:
            continue
        if any(p.get("required") and p.get("in") == "query" for p in op.get("parameters", [])):
            continue
        t0 = time.time()
        try:
            resp = requests.get(base + path, headers=h, timeout=120)
            code, body = resp.status_code, resp.text[:300]
        except Exception as e:  # noqa: BLE001
            code, body = -1, f"{type(e).__name__}: {e}"
        results.append({"path": path, "status": code, "ms": int((time.time() - t0) * 1000), "body": body if code >= 400 or code < 0 else ""})
    by: dict[str, int] = {}
    for x in results:
        k = "5xx" if x["status"] >= 500 or x["status"] < 0 else "4xx" if x["status"] >= 400 else "2xx/3xx"
        by[k] = by.get(k, 0) + 1
    return {"base": base, "total": len(results), "by_class": by, "server_errors": [x for x in results if x["status"] >= 500 or x["status"] < 0],
            "client_errors": [x for x in results if 400 <= x["status"] < 500], "slowest": sorted(results, key=lambda x: -x["ms"])[:5]}


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out = sweep(args[0] if args else "http://127.0.0.1:8000")
    print(f"{out['total']} GET endpoints swept at {out['base']}: {out['by_class']}")
    for e in out["server_errors"]:
        print("  5xx", e["status"], e["path"], "|", e["body"][:200].replace("\n", " "))
    for e in out["client_errors"]:
        print("  4xx", e["status"], e["path"], "|", e["body"][:110].replace("\n", " "))
    print("slowest:", [(s["path"], s["ms"]) for s in out["slowest"]])
    if "--json" in sys.argv:
        open(sys.argv[sys.argv.index("--json") + 1], "w", encoding="utf-8").write(json.dumps(out, indent=2))
    sys.exit(1 if out["server_errors"] else 0)
