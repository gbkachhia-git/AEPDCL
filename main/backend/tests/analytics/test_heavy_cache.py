"""Regression (QA-UI): the first /analytics/overloads call after a cold start blocked for minutes (120 s client timeout) while the machine was busy.
`cache.heavy` must never block the request beyond `wait_s`, must share ONE computation between concurrent callers and must serve stale values while refreshing."""
from __future__ import annotations

import threading
import time

from app.modules.analytics import cache as C


def _fresh_key(name: str) -> str:
    return f"{name}-{time.time_ns()}"


def test_first_call_returns_computing_quickly_then_the_result_is_cached():
    kind, calls = _fresh_key("slow"), []

    def compute(_db):
        calls.append(1)
        time.sleep(1.5)
        return {"items": [1, 2, 3]}

    t0 = time.time()
    payload, meta = C.heavy(kind, "scope-x", {"p": 1}, 600.0, compute, wait_s=0.2)
    assert payload is None and meta["computing"] is True and meta["retry_after_s"] > 0
    assert time.time() - t0 < 1.0                                   # did not wait for the 1.5 s computation
    # a second request while it is still running joins it instead of starting another one
    payload2, meta2 = C.heavy(kind, "scope-x", {"p": 1}, 600.0, compute, wait_s=0.0)
    assert payload2 is None and meta2["computing"] is True
    time.sleep(2.0)
    payload3, meta3 = C.heavy(kind, "scope-x", {"p": 1}, 600.0, compute, wait_s=0.0)
    assert payload3 == {"items": [1, 2, 3]} and meta3["cached"] is True and not meta3.get("stale")
    assert len(calls) == 1                                           # single flight


def test_concurrent_callers_share_one_computation():
    kind, calls = _fresh_key("shared"), []

    def compute(_db):
        calls.append(1)
        time.sleep(0.6)
        return {"v": 42}

    results: list = []
    ts = [threading.Thread(target=lambda: results.append(C.heavy(kind, "scope-y", {}, 600.0, compute, wait_s=5.0))) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(calls) == 1 and all(p == {"v": 42} for p, _m in results)


def test_stale_value_is_served_immediately_while_one_background_refresh_runs():
    kind, state = _fresh_key("stale"), {"n": 0}

    def compute(_db):
        state["n"] += 1
        time.sleep(0.5)
        return {"n": state["n"]}

    first, _ = C.heavy(kind, "scope-z", {}, 0.01, compute, wait_s=5.0)
    assert first == {"n": 1}
    time.sleep(0.05)                                                  # now older than ttl → stale
    t0 = time.time()
    stale, meta = C.heavy(kind, "scope-z", {}, 0.01, compute, wait_s=5.0)
    assert stale == {"n": 1} and meta["stale"] is True and meta["refreshing"] is True and time.time() - t0 < 0.3
    time.sleep(0.9)
    fresh, meta2 = C.heavy(kind, "scope-z", {}, 600.0, compute, wait_s=5.0)
    assert fresh == {"n": 2} and not meta2.get("stale") and state["n"] == 2


def test_failed_computation_reports_an_error_not_a_hang():
    kind = _fresh_key("boom")

    def compute(_db):
        raise RuntimeError("engine exploded")

    payload, meta = C.heavy(kind, "scope-e", {}, 600.0, compute, wait_s=5.0)
    assert payload is None and meta["computing"] is False and "engine exploded" in meta["error"]
