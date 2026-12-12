"""CLI: python -m app.cli generate|history|serve|reset"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.cli", description="DISCOM simulator CLI")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="(re)generate the synthetic network (destructive)")
    g.add_argument("--config", help="JSON string overriding network config keys", default="{}")
    g.add_argument("--history-days", type=int, default=0)
    h = sub.add_parser("history", help="generate historical telemetry")
    h.add_argument("--days", type=int, default=7)
    h.add_argument("--resolution-min", type=int, default=15)
    h.add_argument("--meters", choices=["hourly", "daily", "none"], default="hourly")
    h.add_argument("--seed", type=int, default=None)
    h.add_argument("--job-id", default=None, help="(internal) update this history_jobs row — used by the API's worker process")
    s = sub.add_parser("serve", help="run the API server")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8001)
    sub.add_parser("reset", help="drop all tables (DANGEROUS)")
    rt_ = sub.add_parser("retie", help="re-plan tie switches of the EXISTING network in place (removes ties longer than the cap, adds realistic ones; history untouched)")
    rt_.add_argument("--cap-km", type=float, default=None)
    ct = sub.add_parser("calibrate-taps", help="choose DT off-load taps from the base-case load flow and store them (attrs only, IDs unchanged)")
    ct.add_argument("--low", type=float, default=0.96)
    ct.add_argument("--high", type=float, default=1.045)
    a = p.parse_args(argv)

    if a.cmd == "serve":
        import uvicorn
        uvicorn.run("app.main:app", host=a.host, port=a.port, log_level="info")
        return 0
    from .db import init_db
    init_db()
    if a.cmd == "generate":
        from .runtime import runtime
        from .seed import regenerate_network
        print(json.dumps(regenerate_network(runtime, json.loads(a.config), a.history_days), indent=2, default=str))
    elif a.cmd == "history":
        if a.job_id:
            from .history.jobs import run_job
            return run_job(a.job_id, a.days, a.resolution_min, a.meters, a.seed)
        from .history.generator import generate_history
        print(json.dumps(generate_history(a.days, a.resolution_min, a.meters, a.seed), indent=2))
    elif a.cmd == "calibrate-taps":
        from .db import session_scope
        from .network.taps import calibrate_taps
        with session_scope() as s:
            print(json.dumps(calibrate_taps(s, a.low, a.high), indent=2))
    elif a.cmd == "retie":
        from .db import session_scope
        from .network.ties import retie_network
        with session_scope() as s:
            print(json.dumps(retie_network(s, a.cap_km), indent=2))
    elif a.cmd == "reset":
        from .db import get_engine
        from .models import Base
        Base.metadata.drop_all(get_engine())
        print("dropped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
