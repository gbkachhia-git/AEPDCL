"""E2E fixtures — run against the CANONICAL local stack (scripts/run_local_stack.py up --wait).

    <venv-e2e>\\Scripts\\python.exe -m pytest tests/e2e -v

Safety: every test that touches the shared simulator MUST use the `sim_guard` fixture (autouse for all e2e tests):
it records the original switch states + active scenarios and restores them afterwards.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Callable

import pytest
import requests

MAIN = os.environ.get("E2E_MAIN", "http://127.0.0.1:8000")
SIM = os.environ.get("E2E_SIM", "http://127.0.0.1:8001")
SIM_KEY = os.environ.get("SIM_API_KEY", "sim-demo-key-change-me")
PASSWORD = os.environ.get("SEED_DEFAULT_PASSWORD", "Demo@12345")


class Api:
    """Tiny requests wrapper with base URL, bearer/API-key auth and JSON helpers."""

    def __init__(self, base: str, headers: dict[str, str] | None = None, prefix: str = "/api/v1"):
        self.base, self.prefix = base, prefix
        self.s = requests.Session()
        self.s.headers.update(headers or {})

    def url(self, path: str) -> str:
        return self.base + (path if path.startswith(("/health", "/ws", "/api")) else self.prefix + path)

    def get(self, path: str, **kw) -> requests.Response:
        kw.setdefault("timeout", 60)
        return self.s.get(self.url(path), **kw)

    def post(self, path: str, json_body: Any = None, **kw) -> requests.Response:
        kw.setdefault("timeout", 120)
        return self.s.post(self.url(path), json=json_body, **kw)

    def put(self, path: str, json_body: Any = None, **kw) -> requests.Response:
        kw.setdefault("timeout", 60)
        return self.s.put(self.url(path), json=json_body, **kw)

    def delete(self, path: str, **kw) -> requests.Response:
        kw.setdefault("timeout", 60)
        return self.s.delete(self.url(path), **kw)

    def j(self, path: str, **kw) -> Any:
        r = self.get(path, **kw)
        assert r.status_code == 200, f"GET {path} -> {r.status_code}: {r.text[:300]}"
        return r.json()

    def pj(self, path: str, body: Any = None, ok: tuple[int, ...] = (200, 201, 202), **kw) -> Any:
        r = self.post(path, body, **kw)
        assert r.status_code in ok, f"POST {path} -> {r.status_code}: {r.text[:400]}"
        return r.json() if r.content else {}


def login(username: str, password: str = PASSWORD) -> Api:
    a = Api(MAIN)
    r = a.post("/auth/login", {"username": username, "password": password})
    assert r.status_code == 200, f"login {username}: {r.status_code} {r.text[:200]}"
    a.s.headers["Authorization"] = "Bearer " + r.json()["access_token"]
    a.token = r.json()["access_token"]  # type: ignore[attr-defined]
    return a


def wait_until(fn: Callable[[], Any], timeout: float = 60, interval: float = 1.0, what: str = "condition") -> Any:
    """Poll `fn` until it returns a truthy value; return it. Raises AssertionError with the last value on timeout."""
    end, last = time.time() + timeout, None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except AssertionError as e:  # allow assert-style probes
            last = e
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}; last={last!r}")


def canonical(o: Any) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_canonical(o: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(o).encode()).hexdigest()


@pytest.fixture(scope="session")
def sim() -> Api:
    a = Api(SIM, {"X-API-Key": SIM_KEY})
    r = a.get("/health")
    assert r.status_code == 200, "simulator not up — run scripts/run_local_stack.py up --wait"
    return a


@pytest.fixture(scope="session")
def anon() -> Api:
    return Api(MAIN)


@pytest.fixture(scope="session")
def operator() -> Api:
    return login("operator")


@pytest.fixture(scope="session")
def engineer() -> Api:
    return login("engineer")


@pytest.fixture(scope="session")
def sysadmin() -> Api:
    return login("sysadmin")


@pytest.fixture(scope="session")
def viewer() -> Api:
    return login("viewer")


@pytest.fixture(scope="session")
def assetmgr() -> Api:
    return login("assetmgr")


@pytest.fixture(scope="session")
def analyst() -> Api:
    return login("analyst")


@pytest.fixture(scope="session", autouse=True)
def stack_ready(sim: Api):
    r = requests.get(MAIN + "/health", timeout=10)
    assert r.status_code == 200, "main backend not up — run scripts/run_local_stack.py up --wait"


def _switch_states(sim: Api) -> dict[str, str]:
    d = sim.j("/switching/switches?limit=1000")
    items = d.get("items", d) if isinstance(d, dict) else d
    return {s["asset_id"]: s.get("state") for s in items}


def _active_scenarios(sim: Api) -> list[dict]:
    d = sim.j("/scenarios?state=active")
    return d.get("items", d) if isinstance(d, dict) else d


@pytest.fixture(scope="session", autouse=True)
def sim_guard(sim: Api):
    """Snapshot the simulator's default state; restore it after the whole session AND after any test using `restore_sim`."""
    baseline = _switch_states(sim)
    assert not _active_scenarios(sim), "simulator has active scenarios before the e2e run — stop them first"
    yield baseline
    restore_sim(sim, baseline)


def restore_sim(sim: Api, baseline: dict[str, str]) -> None:
    for sc in _active_scenarios(sim):
        sim.post("/scenarios/stop", {"scenario_id": sc["scenario_id"]})
    sim.put("/integration/receiver-config", {"mode": "normal"})
    # restore switch states: reclose breakers/sectionalisers first, then ties/isolators (order matters for the radial rule)
    now = _switch_states(sim)
    order = sorted(baseline, key=lambda k: (0 if k.startswith("CB-") else 1 if k.startswith("SW-FDR") else 2 if k.startswith("ISO") else 3, k))
    for _ in range(3):
        diff = [k for k in order if now.get(k) != baseline[k]]
        if not diff:
            break
        for k in diff:
            action = "open" if baseline[k] == "open" else "close"
            sim.post("/switching/command", {"asset_id": k, "action": action, "requested_by": "e2e-cleanup", "reason": "restore default state"})
        now = _switch_states(sim)


@pytest.fixture()
def restore(sim: Api, sim_guard):
    yield
    restore_sim(sim, sim_guard)
