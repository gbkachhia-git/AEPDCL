"""Startup/shutdown: seed the built-in agents, fail interrupted runs, start the scheduler + alert trigger (AGENTS_WORKERS=false disables)."""
from __future__ import annotations

import logging

from fastapi.concurrency import run_in_threadpool

log = logging.getLogger("agents")


def _startup() -> None:
    from app.modules.agents import scheduler as sch
    from app.modules.agents import tools_act, tools_analyse, tools_read, reporting  # noqa: F401  (register tools)

    try:
        n = sch.seed_builtin_agents()
        rec = sch.recover_after_restart()
        log.info("agents ready: seeded=%s recovered=%s", n, rec)
    except Exception:  # noqa: BLE001
        log.exception("agent bootstrap failed (continuing)")
    if sch.workers_enabled():
        sch.scheduler.start()


async def on_startup(app) -> None:  # noqa: ANN001
    await run_in_threadpool(_startup)


async def on_shutdown(app) -> None:  # noqa: ANN001
    try:
        from app.modules.agents import scheduler as sch

        sch.scheduler.stop()
    except Exception:  # noqa: BLE001
        pass
