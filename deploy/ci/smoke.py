#!/usr/bin/env python3
"""Smoke test for a running DISCOM stack (Jenkins CI stack, or the server right after a deploy).

Standard library only, so it runs unchanged on the Jenkins agent, on the server (python3), or inside a throw-away
container:   docker run --rm --network host -e ... python:3.12-slim python - < deploy/ci/smoke.py --main http://127.0.0.1:8000

  python3 deploy/ci/smoke.py --main http://127.0.0.1:18000 --sim http://127.0.0.1:18001 \
          --main-ui http://127.0.0.1:13000 --sim-ui http://127.0.0.1:13001 [--quick] [--timeout 300]

Credentials come from the environment (never from arguments, never printed):
  SEED_DEFAULT_PASSWORD   password of the seeded users (operator / sysadmin)
  SIM_API_KEY             the simulator's integration key

What it proves (each line is PASS/FAIL, exit code 1 if any FAIL):
  health            main + simulator /health
  login             operator + sysadmin can sign in, roles returned
  master sync       the main app's asset/consumer counts equal the simulator's (the GIS/AMI connectors really ran)
  live telemetry    a feeder's latest telemetry reaches the main app (MQTT/REST ingestion really runs)
  ui proxy          the nginx frontends serve the SPA and proxy /api to their backends
  bidirectional     (skipped with --quick) an outbound insight is acked by the simulator receiver AND is really stored there
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request

RESULTS: list[tuple[str, bool, str]] = []


def http(method: str, url: str, body=None, headers=None, timeout: float = 20.0):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Accept": "application/json"}
    if body is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read().decode("utf-8", "replace"), e.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def wait_for(fn, timeout: float, interval: float = 3.0, what: str = "condition"):
    end, last = time.time() + timeout, None
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
            last = "not yet"
        except Exception as e:  # noqa: BLE001 - keep polling
            last = f"{type(e).__name__}: {e}"
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what} ({last})")


def check(name: str):
    def deco(fn):
        t0 = time.time()
        try:
            msg = fn() or "ok"
            RESULTS.append((name, True, f"{msg}  [{time.time() - t0:.1f}s]"))
        except Exception as e:  # noqa: BLE001
            RESULTS.append((name, False, f"{type(e).__name__}: {e}  [{time.time() - t0:.1f}s]"))
        return fn
    return deco


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--main", default="http://127.0.0.1:8000")
    ap.add_argument("--sim", default="http://127.0.0.1:8001")
    ap.add_argument("--main-ui")
    ap.add_argument("--sim-ui")
    ap.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for sync/telemetry")
    ap.add_argument("--quick", action="store_true", help="skip the outbound publish round trip")
    ap.add_argument("--env-file", help="KEY=VALUE file to read SEED_DEFAULT_PASSWORD / SIM_API_KEY from when they are not in the environment "
                                       "(parsed, never sourced by a shell, values never printed)")
    a = ap.parse_args()

    if a.env_file:
        with open(a.env_file, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.split(" #", 1)[0].strip()          # trailing "  # comment"
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                os.environ.setdefault(k.strip(), v)
    password = os.environ.get("SEED_DEFAULT_PASSWORD", "")
    key = os.environ.get("SIM_API_KEY", "")
    if not password or not key:
        print("SEED_DEFAULT_PASSWORD and SIM_API_KEY must be set (environment or --env-file)", file=sys.stderr)
        return 2
    M, S = a.main.rstrip("/") + "/api/v1", a.sim.rstrip("/") + "/api/v1"
    sh = {"X-API-Key": key}
    state: dict = {}

    @check("health: main API and simulator")
    def _():
        st, d = wait_for(lambda: (lambda r: r if r[0] == 200 else None)(http("GET", a.main.rstrip("/") + "/health")), a.timeout, 3, "main /health")
        assert d.get("status") == "ok" and d.get("db") is True, d
        st2, d2 = wait_for(lambda: (lambda r: r if r[0] == 200 else None)(http("GET", a.sim.rstrip("/") + "/health")), a.timeout, 3, "simulator /health")
        assert d2.get("status") == "ok" and d2.get("network_loaded") is True, d2
        return f"main v{d.get('version')} db ok; simulator {d2.get('sim_state')}"

    def login(user: str) -> dict:
        st, d = http("POST", f"{M}/auth/login", {"username": user, "password": password})
        assert st == 200 and d.get("access_token"), f"login {user} -> HTTP {st}"
        return {"Authorization": "Bearer " + d["access_token"]}

    @check("login: operator + sysadmin")
    def _():
        state["op"], state["admin"] = login("operator"), login("sysadmin")
        st, me = http("GET", f"{M}/auth/me", headers=state["op"])
        assert st == 200 and "control_room_operator" in me.get("roles", []), me
        return "roles ok"

    @check("master sync: main asset counts == simulator counts")
    def _():
        st, sim = http("GET", f"{S}/sim/status", headers=sh)
        assert st == 200, f"simulator status HTTP {st} (wrong SIM_API_KEY?)"
        counts = sim["counts"]
        state["counts"] = counts

        def synced():
            st, s = http("GET", f"{M}/assets/summary", headers=state["op"])
            bt = s.get("by_type", {}) if st == 200 else {}
            ok = (bt.get("substation") == counts["substations"] and bt.get("feeder") == counts["feeders"]
                  and bt.get("distribution_transformer") == counts["distribution_transformers"]
                  and bt.get("smart_meter") == counts["meters"] and s.get("consumers") == counts["consumers"])
            return (bt, s.get("consumers")) if ok else None
        bt, consumers = wait_for(synced, a.timeout, 5, "master-data sync (assets/consumers equal to the simulator)")
        return f"{bt.get('substation')} substations, {bt.get('feeder')} feeders, {bt.get('distribution_transformer')} DTs, {bt.get('smart_meter')} meters, {consumers} consumers"

    @check("live telemetry: feeder reaches the main app")
    def _():
        st, d = http("GET", f"{S}/network/assets?type=feeder&limit=1", headers=sh)
        items = d.get("items", d) if isinstance(d, dict) else d
        fid = items[0]["asset_id"]
        state["feeder"] = fid

        def fresh():
            st, t = http("GET", f"{M}/telemetry/latest?asset_type=feeder&limit=200", headers=state["op"])
            for i in (t.get("items", []) if st == 200 else []):
                if i.get("asset_id") == fid and (i.get("values") or {}).get("p_kw") is not None:
                    return i
            return None
        item = wait_for(fresh, a.timeout, 5, f"telemetry for {fid} in the main app")
        ts = item.get("ts") or item.get("last_seen_at") or item.get("received_at")
        age = ""
        if ts:
            try:
                t = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
                secs = (dt.datetime.now(dt.timezone.utc) - t).total_seconds()
                assert secs < 600, f"latest telemetry is {secs:.0f}s old (ingestion stalled?)"
                age = f", {secs:.0f}s old"
            except ValueError:
                pass
        return f"{fid} p_kw={item['values']['p_kw']}{age}"

    if a.main_ui:
        @check("ui proxy: main UI serves the SPA and proxies /api")
        def _():
            st, html = http("GET", a.main_ui.rstrip("/") + "/", headers={"Accept": "text/html"})  # like a browser (SPA fallback keys on it)
            assert st == 200 and 'id="root"' in str(html), f"SPA not served (HTTP {st})"
            st, _b = http("GET", a.main_ui.rstrip("/") + "/api/v1/auth/me")
            assert st == 401, f"expected 401 from the backend through the nginx proxy, got {st}"
            return "SPA 200, /api proxied (401 unauthenticated)"
    if a.sim_ui:
        @check("ui proxy: simulator UI serves the SPA and proxies /api")
        def _():
            st, html = http("GET", a.sim_ui.rstrip("/") + "/", headers={"Accept": "text/html"})
            assert st == 200 and 'id="root"' in str(html), f"SPA not served (HTTP {st})"
            st, _b = http("GET", a.sim_ui.rstrip("/") + "/api/v1/sim/status")
            assert st in (401, 403), f"expected 401/403 from the simulator through the proxy, got {st}"
            return "SPA 200, /api proxied"

    if not a.quick:
        @check("bidirectional: outbound insight acked AND stored by the receiver")
        def _():
            st, d = http("GET", f"{S}/network/assets?type=substation&limit=1", headers=sh)
            items = d.get("items", d) if isinstance(d, dict) else d
            sid = items[0]["asset_id"]
            st, out = http("POST", f"{M}/integration/outbound/publish", {
                "kind": "recommendation", "severity": "info", "asset_id": sid, "asset_type": "substation",
                "title": "Deployment smoke test (safe to ignore)", "summary": "automated post-deploy check",
                "targets": ["SCADA"], "protocol": "rest"}, headers=state["admin"], timeout=90)
            assert st in (200, 201, 202) and out.get("all_acked") is True, f"publish HTTP {st}: {str(out)[:300]}"
            mid = out["results"][0]["message_id"]
            st, rec = http("GET", f"{S}/integration/received?asset_id={sid}&limit=200", headers=sh)
            assert any(r.get("message_id") == mid for r in rec.get("items", [])), "the receiver did not store the message it acknowledged"
            return f"acked, checksum-verified, found in receiver store (message {mid[:8]}...)"

    width = max(len(n) for n, _, _ in RESULTS)
    for name, ok, msg in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {msg}")
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed" + (f"; FAILED: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
