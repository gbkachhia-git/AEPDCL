"""Thin client for the simulator's control API (the only place approved operations are ever executed).

The simulator stands in for the DISCOM's SCADA/ADMS here. Calls need the ``control`` scope of the API key. The base URL /
key come from the same settings the Integration Hub uses (``integration.sim.base_url`` / ``integration.sim.api_key``), so
the AI layer talks to exactly the system the rest of the platform is integrated with.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

import httpx

from app.core import settings_service as ss
from app.modules.agents.tools import ToolError

log = logging.getLogger("agents.sim")


class SimulatorClient:
    def __init__(self, base_url: Optional[str] = None, api_key: Optional[str] = None, timeout: float = 20.0,
                 transport: Optional[httpx.BaseTransport] = None):
        self.base_url = (base_url or str(ss.get_setting("integration.sim.base_url", "http://127.0.0.1:8001/api/v1"))).rstrip("/")
        self.api_key = api_key or ss.get_setting("integration.sim.api_key", "sim-demo-key-change-me")
        self.timeout = timeout
        self._transport = transport

    def _request(self, method: str, path: str, **kw: Any) -> Any:
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport, headers={"X-API-Key": str(self.api_key)}) as c:
                r = c.request(method, self.base_url + path, **kw)
        except httpx.HTTPError as e:
            raise ToolError(f"simulator unreachable at {self.base_url}: {type(e).__name__}: {e}") from e
        if r.status_code >= 400:
            try:
                body = r.json()
            except Exception:  # noqa: BLE001
                body = {"detail": r.text[:300]}
            raise ToolError(f"simulator {method} {path} -> HTTP {r.status_code}: {str(body)[:400]}")
        try:
            return r.json()
        except Exception as e:  # noqa: BLE001
            raise ToolError(f"simulator returned non-JSON for {path}") from e

    # ---- read
    def alternate_paths(self, feeder_id: str) -> dict[str, Any]:
        return self._request("GET", "/switching/alternate-paths", params={"feeder_id": feeder_id})

    def switches(self, feeder_id: Optional[str] = None, substation_id: Optional[str] = None) -> Any:
        params = {k: v for k, v in (("feeder_id", feeder_id), ("substation_id", substation_id)) if v}
        return self._request("GET", "/switching/switches", params=params)

    # ---- control (only ever called by execute-class tools behind the approval gate)
    def switching_command(self, *, asset_id: str, action: str, requested_by: str, reason: str, approval_ref: str,
                          dry_run: bool = False, command_id: Optional[str] = None) -> dict[str, Any]:
        body = {"command_id": command_id or f"AGT-{uuid.uuid4().hex[:12]}", "asset_id": asset_id, "action": action,
                "requested_by": requested_by, "reason": reason, "approval_ref": approval_ref, "dry_run": dry_run}
        return self._request("POST", "/switching/command", json=body)


_override: Optional[SimulatorClient] = None


def set_client(client: Optional[SimulatorClient]) -> None:
    """Tests inject a fake/mock-transport client here."""
    global _override
    _override = client


def get_client() -> SimulatorClient:
    return _override or SimulatorClient()
