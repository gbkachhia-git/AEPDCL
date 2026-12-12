"""History-generation jobs and accelerated playback.

History generation runs in a SEPARATE, LOWER-PRIORITY WORKER PROCESS (`python -m app.cli history --job-id …`), never in a thread of the API
process: its CSV building / numpy work would otherwise contend for the GIL with the event loop and request threads, and (on a busy machine) for
CPU with the API process — the API/MQTT/WebSocket then stall for the duration of the job. The worker updates the `history_jobs` row itself; a
watcher thread in the API process only waits for it, reloads the runtime and restores the previous simulator state.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from .. import models as m
from ..db import get_engine, session_scope
from ..envelopes import SOURCE, iso_ms, iso_sec, topic_for
from ..models import BOOL_COLS, VALUE_COLS
from .generator import generate_history

log = logging.getLogger("sim.history.jobs")
BACKEND_DIR = Path(__file__).resolve().parents[2]


def _set_job(jid: str, **fields) -> None:
    with session_scope() as s:
        j = s.get(m.HistoryJob, jid)
        if j:
            for k, v in fields.items():
                setattr(j, k, v)


def run_job(jid: str, days: int, resolution_min: int, include_meters: str, seed: int | None) -> int:
    """Execute a job IN THE CURRENT PROCESS (this is what the worker process runs). Returns the process exit code."""
    try:
        _set_job(jid, state="running", started_at=datetime.now(timezone.utc))
        last = [0.0]

        def prog(pct: float, rows: int) -> None:
            if time.time() - last[0] < 1.0 and pct < 99:
                return
            last[0] = time.time()
            _set_job(jid, progress_pct=round(pct, 1), rows_written=rows)

        info = generate_history(days=days, resolution_min=resolution_min, include_meters=include_meters, seed=seed, progress=prog)
        with session_scope() as s:
            j = s.get(m.HistoryJob, jid)
            j.state, j.progress_pct, j.rows_written, j.finished_at = "done", 100.0, info["rows_written"], datetime.now(timezone.utc)
            j.params = {**j.params, "result": info}
        return 0
    except Exception as e:  # pragma: no cover
        log.exception("history job failed")
        _set_job(jid, state="failed", error=str(e), finished_at=datetime.now(timezone.utc))
        return 1


def _spawn(cmd: list[str], logfile) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BACKEND_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    kw: dict = dict(cwd=str(BACKEND_DIR), env=env, stdout=logfile, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    if os.name == "nt":
        kw["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW   # yield CPU to the API process
    elif shutil.which("nice"):
        cmd = ["nice", "-n", "10"] + cmd
    return subprocess.Popen(cmd, **kw)


def start_job(rt, days: int, resolution_min: int, include_meters: str, seed: int | None) -> str:
    jid = f"HJOB-{uuid.uuid4().hex[:8]}"
    with session_scope() as s:
        s.add(m.HistoryJob(job_id=jid, state="queued", params={"days": days, "resolution_min": resolution_min, "include_meters": include_meters, "seed": seed}))
    prior = rt.state
    rt.stop()                                   # live state is frozen while history is replaced (registers/clock are rewritten by the job)
    cmd = [sys.executable, "-m", "app.cli", "history", "--days", str(days), "--resolution-min", str(resolution_min), "--meters", include_meters,
           "--job-id", jid] + (["--seed", str(seed)] if seed is not None else [])
    logpath = Path(tempfile.gettempdir()) / f"sim-history-{jid}.log"
    logfile = open(logpath, "ab")
    proc = _spawn(cmd, logfile)
    rt.history_job = {"job_id": jid, "state": "running", "pid": proc.pid, "days": days}
    _set_job(jid, params={"days": days, "resolution_min": resolution_min, "include_meters": include_meters, "seed": seed, "worker_pid": proc.pid,
                          "worker_log": str(logpath)})

    def watch() -> None:
        rc = proc.wait()
        logfile.close()
        try:
            with session_scope() as s:
                j = s.get(m.HistoryJob, jid)
                if j and j.state not in ("done", "failed"):
                    j.state, j.error, j.finished_at = "failed", f"worker process exited with code {rc} (see {logpath})", datetime.now(timezone.utc)
                ok = bool(j and j.state == "done")
                info = (j.params or {}).get("result") if j else None
            rt.load()
            if ok:
                rt.emit_event("history_job", "info", None, None, f"History generation finished: {info['rows_written']} rows, {days} day(s)", info)
        except Exception:  # pragma: no cover
            log.exception("history job post-processing failed")
        finally:
            rt.history_job = None
            if prior == "running" and rt.loaded:
                try:
                    rt.start()
                except Exception:  # pragma: no cover
                    pass

    threading.Thread(target=watch, name=f"history-watch-{jid}", daemon=True).start()
    return jid


class Playback:
    def __init__(self, rt):
        self.rt = rt
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, t_from: datetime, t_to: datetime, minutes_per_minute: float, types: list[str] | None = None) -> dict:
        rt = self.rt
        if self._thread and self._thread.is_alive():
            raise RuntimeError("a playback is already running")
        types = types or ["substation", "power_transformer", "feeder", "distribution_transformer", "solar_pv", "bess"]
        with get_engine().connect() as c:
            stamps = [r[0] for r in c.execute(text("SELECT DISTINCT ts FROM telemetry_history WHERE ts>=:f AND ts<=:t AND asset_type = ANY(:ty) ORDER BY ts"),
                                              {"f": t_from, "t": t_to, "ty": types}).all()]
        if not stamps:
            raise ValueError("no stored history in the requested range")
        step_min = (stamps[1] - stamps[0]).total_seconds() / 60.0 if len(stamps) > 1 else 15.0
        delay = max(0.0, step_min / float(minutes_per_minute) * 60.0)
        prior = rt.state
        rt.state = "playback"
        rt.playback = {"state": "running", "from": iso_sec(stamps[0].timestamp()), "to": iso_sec(stamps[-1].timestamp()), "steps_total": len(stamps),
                       "steps_done": 0, "current_ts": None, "minutes_per_minute": float(minutes_per_minute), "step_delay_s": round(delay, 2)}
        self._stop.clear()

        def run():
            try:
                for i, ts in enumerate(stamps):
                    if self._stop.is_set():
                        break
                    with get_engine().connect() as c:
                        rows = c.execute(text("SELECT * FROM telemetry_history WHERE ts=:ts AND asset_type = ANY(:ty)"), {"ts": ts, "ty": types}).mappings().all()
                    envs = []
                    with rt.lock:
                        for r in rows:
                            rt.seq += 1
                            vals = {k: r[k] for k in VALUE_COLS + BOOL_COLS if r.get(k) is not None}
                            envs.append({"msg_id": str(uuid.uuid4()), "seq": rt.seq, "ts": iso_sec(ts.timestamp()), "emitted_at": iso_ms(time.time()),
                                         "source": SOURCE.get(r["asset_type"], "SIM-SCADA"), "asset_id": r["asset_id"], "asset_type": r["asset_type"],
                                         "quality": "good", "retained": False, "playback": True, "values": vals})
                        strs = rt.ring.push_many(envs)
                        for e, s_ in zip(envs, strs):
                            rt.latest[e["asset_id"]] = e
                            if rt.mqtt:
                                rt.mqtt.publish(topic_for(e), s_)
                            rt._push_ws(e["asset_type"], e["asset_id"], s_)
                    rt.playback.update(steps_done=i + 1, current_ts=iso_sec(ts.timestamp()))
                    waited = 0.0
                    while waited < delay and not self._stop.is_set():
                        time.sleep(min(0.25, delay - waited))
                        waited += 0.25
            finally:
                rt.playback["state"] = "stopped" if self._stop.is_set() else "finished"
                rt.state = prior if prior != "playback" else "stopped"
                rt.last_wall_tick = time.time()

        self._thread = threading.Thread(target=run, name="playback", daemon=True)
        self._thread.start()
        return dict(rt.playback)

    def stop(self) -> dict:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        return dict(self.rt.playback or {"state": "idle"})
