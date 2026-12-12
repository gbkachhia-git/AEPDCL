"""Adapters for the seven DISCOM IT/OT systems, implemented against the simulator's REST façades (docs/04 §5).
Any real system exposing the same shapes can be plugged in by pointing a connector's `config.base_url` at it."""
from __future__ import annotations

import socket
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.modules.ingestion.mqtt_hub import mqtt_hub
from app.modules.ingestion.pipeline import pipeline
from app.modules.integration import sync
from app.modules.integration.connectors.base import BaseConnector, ExternalSystemError, RunResult, global_sim_settings, touch_connector

_cursors: dict[str, Any] = {}  # per-connector incremental cursors (in-memory; a restart re-reads a bounded window)


class _RestSystem(BaseConnector):
    """Common behaviour: outbound `push` to the system's inbox endpoint."""

    supports = frozenset({"push"})
    probe_path = "/sim/status"
    probe_params: dict[str, Any] = {}

    def _probe(self) -> None:
        self.client.get_json(self.probe_path, self.probe_params or None)

    def push(self, body: dict[str, Any]) -> dict[str, Any]:
        path = self.cfg.get("inbox_path") or "/integration/receive-insight"
        t0 = time.perf_counter()
        r = self.client.post_json(path, body)
        try:
            data: Any = r.json()
        except Exception:  # noqa: BLE001
            data = {"raw": r.text[:500]}
        return {"http_status": r.status_code, "body": data, "latency_ms": round((time.perf_counter() - t0) * 1000, 2), "endpoint": f"{self.client.base_url}{path}"}


class SimGis(_RestSystem):
    adapter, system = "sim_gis", "gis"
    supports = frozenset({"sync_master", "push"})
    probe_path = "/gis/layers"

    def sync_master(self, db: Session, actor=None) -> RunResult:  # noqa: ANN001
        return sync.sync_gis(db, self.client, self.key, by=getattr(actor, "username", None) or "system")


class SimAmi(_RestSystem):
    adapter, system = "sim_ami", "ami"
    supports = frozenset({"sync_master", "pull", "push"})
    probe_path, probe_params = "/ami/meters", {"limit": 1}

    def sync_master(self, db: Session, actor=None) -> RunResult:  # noqa: ANN001
        return sync.sync_ami(db, self.client, self.key, by=getattr(actor, "username", None) or "system")

    def pull(self, db: Session, since: str | None = None) -> RunResult:
        """Interval readings (hourly register reads) → `telemetry` rows for the smart-meter assets."""
        t0 = time.perf_counter()
        run = sync.begin_run(db, self.key, "poll", "scheduler")
        cursor = since or _cursors.get(self.key)
        if cursor is None:
            try:
                st = self.client.get_json("/sim/status")
                now = datetime.fromisoformat(str(st["sim_time"]).replace("Z", "+00:00"))
            except Exception:  # noqa: BLE001
                now = datetime.now(timezone.utc)
            cursor = (now - timedelta(hours=int(self.cfg.get("initial_hours", 48)))).strftime("%Y-%m-%dT%H:%M:%SZ")
        read = stored = 0
        try:
            while True:
                data = self.client.get_json("/ami/readings", {"since": cursor, "limit": 5000})
                items = data.get("items", [])
                if not items:
                    break
                msgs = [{"msg_id": f"ami:{r['meter_id']}:{r['ts']}", "seq": 0, "ts": r["ts"], "source": "SIM-AMI", "asset_id": r["meter_id"],
                         "asset_type": "smart_meter", "quality": "good", "historical": True,
                         "values": {"energy_kwh": r.get("register_kwh"), "energy_kvarh": r.get("register_kvarh"), "demand_kw": r.get("demand_kw"),
                                    "p_kw": r.get("demand_kw"), "v_ll_kv": r.get("voltage_ll_kv"), "pf": r.get("pf"),
                                    "interval_kwh": r.get("interval_kwh")}} for r in items]
                res = pipeline.process([("telemetry", m, self.key, "ami-rest") for m in msgs], store_all=True)
                read += len(items)
                stored += res["rows"]
                nxt = data.get("next_since")
                if not nxt or nxt == cursor:
                    break
                cursor = nxt
                if len(items) < 5000:
                    break
            _cursors[self.key] = cursor
            return sync.end_run(db, run, RunResult(read=read, ok=read, detail={"rows_stored": stored, "cursor": cursor}), t0, self.client)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            return sync.end_run(db, run, RunResult(read=read, ok=stored, error=f"{type(e).__name__}: {e}"), t0, self.client)


class SimScada(_RestSystem):
    adapter, system = "sim_scada", "scada"
    supports = frozenset({"pull", "push"})
    probe_path, probe_params = "/scada/points", {"limit": 1}

    def pull(self, db: Session, since: str | None = None) -> RunResult:
        """Events + alarms (cursor-based) — also the polling path when MQTT is unavailable."""
        t0 = time.perf_counter()
        run = sync.begin_run(db, self.key, "poll", "scheduler")
        n_ev = n_al = 0
        try:
            ev_cur = _cursors.get(f"{self.key}:ev")
            al_cur = _cursors.get(f"{self.key}:al")
            if ev_cur is None:  # first run: newest N events, oldest first
                d = self.client.get_json("/events", {"limit": 200})
                items = list(reversed(d.get("items", [])))
            else:
                d = self.client.get_json("/events", {"since_id": ev_cur, "limit": 500})
                items = d.get("items", [])
            if items:
                pipeline.process([("event", {**e, "source": "SCADA"}, self.key, "rest") for e in items])
                _cursors[f"{self.key}:ev"] = max(int(e["event_id"]) for e in items)
                n_ev = len(items)
            elif ev_cur is None:
                _cursors[f"{self.key}:ev"] = 0
            if al_cur is None:
                d = self.client.get_json("/alarms", {"state": "all", "limit": 300})
                alarms = list(reversed(d.get("items", [])))
            else:
                d = self.client.get_json("/alarms", {"state": "all", "since_id": al_cur, "limit": 500})
                alarms = d.get("items", [])
            active = self.client.get_json("/alarms", {"state": "active", "limit": 500}).get("items", [])  # refresh state changes
            seen = {a["alarm_id"] for a in alarms}
            alarms += [a for a in active if a["alarm_id"] not in seen]
            if alarms:
                pipeline.process([("alarm", {**a, "source": "SCADA"}, self.key, "rest") for a in alarms])
                _cursors[f"{self.key}:al"] = max(int(a["alarm_id"]) for a in alarms)
                n_al = len(alarms)
            elif al_cur is None:
                _cursors[f"{self.key}:al"] = 0
            res = RunResult(read=n_ev + n_al, ok=n_ev + n_al, detail={"events": n_ev, "alarms": n_al})
            if n_ev + n_al == 0:  # quiet poll: keep the connector healthy but don't flood the run history
                db.delete(run)
                db.commit()
                touch_connector(self.key, ok=True, latency_ms=self.client.avg_ms, detail="polling events/alarms — nothing new")
                return res
            return sync.end_run(db, run, res, t0, self.client)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            return sync.end_run(db, run, RunResult(read=n_ev + n_al, ok=n_ev + n_al, error=f"{type(e).__name__}: {e}"), t0, self.client)


class SimScadaMqtt(BaseConnector):
    adapter, system = "sim_scada_mqtt", "scada"
    supports = frozenset({"subscribe"})

    def test_connection(self) -> dict[str, Any]:
        g = global_sim_settings()
        host, port = self.cfg.get("host") or g["mqtt_host"], int(self.cfg.get("port") or g["mqtt_port"])
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=3):
                pass
            return {"ok": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "detail": f"broker {host}:{port} reachable; subscriber connected={mqtt_hub.connected}"}
        except OSError as e:
            return {"ok": False, "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "detail": f"broker {host}:{port}: {e}"}

    def subscribe(self) -> None:
        mqtt_hub.start()


class SimScadaWs(BaseConnector):
    adapter, system = "sim_scada_ws", "scada"
    supports = frozenset({"subscribe"})

    def _probe(self) -> None:
        self.client.get_json("/sim/status")


class SimOms(_RestSystem):
    adapter, system = "sim_oms", "oms"
    supports = frozenset({"pull", "push"})
    probe_path, probe_params = "/oms/outages", {"limit": 1}

    def pull(self, db: Session, since: str | None = None) -> RunResult:
        return sync.pull_oms(db, self.client, self.key, by="scheduler")


class SimBilling(_RestSystem):
    adapter, system = "sim_billing", "billing"
    supports = frozenset({"sync_master", "pull", "push"})
    probe_path, probe_params = "/billing/consumers", {"limit": 1}

    def sync_master(self, db: Session, actor=None) -> RunResult:  # noqa: ANN001
        return sync.sync_billing_consumers(db, self.client, self.key, by=getattr(actor, "username", None) or "system")

    def pull(self, db: Session, since: str | None = None) -> RunResult:
        return sync.pull_bills(db, self.client, self.key, by="scheduler")


class SimErp(_RestSystem):
    adapter, system = "sim_erp", "erp"
    supports = frozenset({"pull", "push"})
    probe_path, probe_params = "/erp/work-orders", {"limit": 1}

    def pull(self, db: Session, since: str | None = None) -> RunResult:
        return sync.pull_erp(db, self.client, self.key, by="scheduler")


class SimAssetMgmt(_RestSystem):
    adapter, system = "sim_assetmgmt", "assetmgmt"
    supports = frozenset({"sync_master", "push"})
    probe_path, probe_params = "/assetmgmt/assets", {"limit": 1}

    def sync_master(self, db: Session, actor=None) -> RunResult:  # noqa: ANN001
        return sync.sync_assetmgmt(db, self.client, self.key, by=getattr(actor, "username", None) or "system")


ADAPTERS: dict[str, type[BaseConnector]] = {c.adapter: c for c in (SimGis, SimAmi, SimScada, SimScadaMqtt, SimScadaWs, SimOms, SimBilling, SimErp, SimAssetMgmt)}


def build(row) -> BaseConnector:  # noqa: ANN001
    adapter = (row.config or {}).get("adapter")
    cls = ADAPTERS.get(adapter)
    if cls is None:
        raise ExternalSystemError(f"connector '{row.key}' has unknown adapter '{adapter}' (known: {', '.join(ADAPTERS)})")
    return cls(row)
