"""Test doubles and data helpers for the agents tests."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable, Optional

import httpx

from app.modules.telemetry import repository as repo


class FakeSim:
    """Minimal control-system double: switching (dry-run + execute with simple state), alternate paths, switch inventory."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.state: dict[str, str] = {}
        self.alt_paths: list[dict[str, Any]] = [{"tie_switch_id": "SW-TIE-001", "tie_state": "open", "neighbour_feeder_id": "FDR-SS01-01", "neighbour_energised": True, "neighbour_loading_pct": 30.0,
                                                  "spare_capacity_kva": 3000.0, "restorable_dts": ["DT-0003", "DT-0004"], "restorable_load_kva": 600.0, "feasible": True, "would_overload": False, "notes": "capacity sufficient"}]
        self.reject: dict[str, str] = {}  # asset_id -> rejection reason

    # --- helpers
    def switching(self) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["method"] == "POST" and c["path"].endswith("/switching/command")]

    def executed(self) -> list[dict[str, Any]]:
        return [c for c in self.switching() if not c["body"].get("dry_run")]

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.calls.append({"method": request.method, "path": path, "body": body or {}, "params": dict(request.url.params), "key": request.headers.get("x-api-key")})
        if path.endswith("/switching/alternate-paths"):
            return httpx.Response(200, json={"feeder_id": request.url.params.get("feeder_id"), "paths": self.alt_paths})
        if path.endswith("/switching/command"):
            a, act = body["asset_id"], body["action"]
            if a in self.reject:
                return httpx.Response(200, json={"status": "rejected", "asset_id": a, "reasons": [self.reject[a]], "validation": [{"rule": "x", "passed": False, "message": self.reject[a]}]})
            if body.get("dry_run"):
                return httpx.Response(200, json={"status": "simulated", "asset_id": a, "validation": [{"rule": "ok", "passed": True, "message": "ok"}], "reasons": []})
            self.state[a] = "open" if act == "open" else "closed"
            return httpx.Response(200, json={"status": "executed", "asset_id": a, "new_state": self.state[a], "command_id": body.get("command_id"), "restored_assets": ["DT-0003"] if act == "close" else [],
                                             "de_energized_assets": [], "validation": [{"rule": "ok", "passed": True, "message": "ok"}], "reasons": [], "executed_at": datetime.now(timezone.utc).isoformat()})
        if path.endswith("/switching/switches"):
            return httpx.Response(200, json={"items": []})
        return httpx.Response(404, json={"detail": "not found"})

    def client(self):
        from app.modules.agents.simclient import SimulatorClient

        return SimulatorClient(base_url="http://fake-sim/api/v1", api_key="test-key", transport=httpx.MockTransport(self.handler))


class FakePublisher:
    """Stands in for integration.publisher.publish_insight: returns acked+verified results and records the call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_targets: set[str] = set()

    def __call__(self, **kw: Any):
        self.calls.append(kw)
        out = []
        for i, t in enumerate(kw.get("targets") or ["SCADA"]):
            sysname = t if isinstance(t, str) else t[0]
            ok = sysname not in self.fail_targets
            body = {"kind": kw["kind"], "title": kw["title"], "approval_ref": kw.get("approval_ref")}
            ck = "sha256:" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            res = {"message_id": f"m-{len(self.calls)}-{i}", "log_id": len(self.calls), "target_system": sysname, "protocol": "rest", "status": "acked" if ok else "failed", "verified": ok,
                   "attempts": 1, "latency_ms": 5.0, "receipt_id": f"RCP-T-{len(self.calls)}{i}" if ok else None, "ack": {"ack": ok, "checksum": ck} if ok else None, "error": None if ok else "boom"}
            out.append(SimpleNamespace(as_dict=lambda r=res: dict(r), **res))
        return out


# ------------------------------------------------------------------------------------------------ telemetry helpers
def feed(db, asset_id: str, asset_type: str, values: dict[str, Any], ts: Optional[datetime] = None, history: bool = False) -> None:
    ts = ts or datetime.now(timezone.utc)
    row = repo.normalize_message({"asset_id": asset_id, "asset_type": asset_type, "ts": ts.isoformat(), "values": values})
    if history:
        repo.bulk_insert(db, [row])
    repo.upsert_latest(db, [row])


def feed_series(db, asset_id: str, asset_type: str, hours: int, fn: Callable[[int], dict[str, Any]], end: Optional[datetime] = None, step_min: int = 15) -> None:
    """History rows every `step_min` minutes ending at `end`; fn(k) gives the values k steps before the end (k=0 → newest)."""
    end = end or datetime.now(timezone.utc)
    n = int(hours * 60 / step_min)
    rows = [repo.normalize_message({"asset_id": asset_id, "asset_type": asset_type, "ts": (end - timedelta(minutes=step_min * k)).isoformat(), "values": fn(k)}) for k in range(n, -1, -1)]
    repo.bulk_insert(db, rows)
    repo.upsert_latest(db, [rows[-1]])
    db.commit()
