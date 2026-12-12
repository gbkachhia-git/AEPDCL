"""Background runtime of the alerts module.

* telemetry consumer — drains batches published on the bus topic `telemetry.batch` and feeds the rule engine
  (a bounded queue keeps the ingestion thread fast; if the engine falls behind the OLDEST batches are dropped and counted)
* scheduler — communication check, escalation/reminders, housekeeping and the analytics evaluators at their rule-defined
  intervals (analytics run on a single worker so a slow forecast never delays escalation timing)
Disable with env `ALERTS_WORKERS=false` (tests call the functions directly).
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import select

from app.core import settings_service as ss
from app.core.db import session_scope
from app.models.base import utcnow
from app.modules.alerts import analytics, notifications as nt
from app.modules.alerts.models import AlertRule
from app.modules.alerts.rules import ENGINE, evaluate_comm_failure

log = logging.getLogger("discom.alerts.workers")


def workers_enabled() -> bool:
    return os.environ.get("ALERTS_WORKERS", "true").lower() not in ("0", "false", "no")


class Runtime:
    def __init__(self) -> None:
        self.q: queue.Queue[list[dict]] = queue.Queue(maxsize=500)
        self.stop_evt = threading.Event()
        self.threads: list[threading.Thread] = []
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="alert-analytics")
        self.dropped = 0
        self.enqueued = 0
        self.jobs: dict[str, dict[str, Any]] = {}
        self.running: set[str] = set()
        self._intervals: dict[str, float] = {}
        self._intervals_at = 0.0
        self.started_at: str | None = None

    # ---------------------------------------------------------------- bus → queue
    def enqueue(self, topic: str, payload: Any) -> None:
        rows = payload if isinstance(payload, list) else [payload]
        rows = [r for r in rows if isinstance(r, dict) and r.get("asset_id")]
        if not rows:
            return
        try:
            self.q.put_nowait(rows)
        except queue.Full:
            try:
                self.q.get_nowait()
                self.dropped += 1
                self.q.put_nowait(rows)
            except Exception:  # noqa: BLE001
                self.dropped += 1
        self.enqueued += 1

    # ---------------------------------------------------------------- threads
    def start(self) -> None:
        if self.threads:
            return
        self.stop_evt.clear()
        self.started_at = utcnow().isoformat()
        for name, fn in (("alert-engine", self._consume), ("alert-scheduler", self._schedule)):
            t = threading.Thread(target=fn, name=name, daemon=True)
            t.start()
            self.threads.append(t)
        log.info("alerts workers started")

    def stop(self) -> None:
        self.stop_evt.set()
        for t in self.threads:
            t.join(timeout=5)
        self.threads.clear()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="alert-analytics")

    def _consume(self) -> None:
        while not self.stop_evt.is_set():
            try:
                rows = self.q.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                for _ in range(20):  # coalesce a burst
                    rows = rows + self.q.get_nowait()
            except queue.Empty:
                pass
            try:
                ENGINE.process_rows(rows)
            except Exception:  # noqa: BLE001
                ENGINE.stats["errors"] += 1
                log.exception("rule engine batch failed")

    # ---------------------------------------------------------------- scheduler
    def _analytics_intervals(self) -> dict[str, float]:
        if time.monotonic() - self._intervals_at > 60 or not self._intervals:
            with session_scope() as db:
                self._intervals = {r.code: float((r.params or {}).get("interval_s", 600)) for r in db.scalars(select(AlertRule).where(AlertRule.kind == "analytics", AlertRule.enabled.is_(True)))}
                c = db.scalar(select(AlertRule).where(AlertRule.code == "COMM_FAIL", AlertRule.enabled.is_(True)))
                self._comm_interval = float((c.params or {}).get("interval_s", 30)) if c else 30.0
            self._intervals_at = time.monotonic()
        return self._intervals

    def _due(self, name: str, every: float) -> bool:
        last = self.jobs.get(name, {}).get("_mono")
        return last is None or time.monotonic() - last >= every

    def _run(self, name: str, fn: Callable[[Any], Any]) -> None:
        if name in self.running:
            return
        self.running.add(name)
        t0 = time.monotonic()
        rec = self.jobs.setdefault(name, {"runs": 0, "errors": 0})
        rec["_mono"] = t0
        try:
            with session_scope() as db:
                res = fn(db)
            rec.update(last_run=utcnow().isoformat(), last_ms=round((time.monotonic() - t0) * 1000), last_result=res, last_error=None)
        except Exception as e:  # noqa: BLE001
            rec["errors"] += 1
            rec["last_error"] = str(e)[:300]
            log.exception("alert job %s failed", name)
        finally:
            rec["runs"] += 1
            self.running.discard(name)

    def _schedule(self) -> None:
        time.sleep(3)  # let the application finish starting
        while not self.stop_evt.is_set():
            try:
                intervals = self._analytics_intervals()
                if bool(ss.get_setting("alerts.engine.enabled", True)):
                    if self._due("comm_failure", getattr(self, "_comm_interval", 30.0)):
                        self._run("comm_failure", lambda db: evaluate_comm_failure(db))
                    if self._due("escalation", 30):
                        self._run("escalation", lambda db: nt.run_escalation_cycle(db))
                    if self._due("housekeeping", 600):
                        self._run("housekeeping", lambda db: nt.housekeeping(db))
                if bool(ss.get_setting("alerts.analytics.enabled", True)):
                    for code, every in intervals.items():
                        if code not in self.running and self._due(f"analytics:{code}", every):
                            self.jobs.setdefault(f"analytics:{code}", {"runs": 0, "errors": 0})["_mono"] = time.monotonic()  # prevent double submit
                            self.pool.submit(self._run, f"analytics:{code}", lambda db, c=code: analytics.run_rule(db, c))
            except Exception:  # noqa: BLE001
                log.exception("scheduler loop error")
            self.stop_evt.wait(2.0)

    # ---------------------------------------------------------------- introspection
    def status(self) -> dict[str, Any]:
        return {"enabled": workers_enabled(), "running": bool(self.threads) and all(t.is_alive() for t in self.threads), "started_at": self.started_at,
                "queue_depth": self.q.qsize(), "enqueued_batches": self.enqueued, "dropped_batches": self.dropped,
                "jobs": {k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in self.jobs.items()}}


RUNTIME = Runtime()


def status() -> dict[str, Any]:
    return RUNTIME.status()
