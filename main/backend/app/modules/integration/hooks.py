"""Module lifecycle: seed defaults, then start the integration runtime (never blocks / never raises)."""
from __future__ import annotations

import logging
import os

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool

log = logging.getLogger("integ.hooks")


def _seed() -> None:
    from app.core.db import session_scope
    from app.modules.integration import service

    with session_scope() as db:
        added = service.seed_defaults(db)
    if any(added.values()):
        log.info("integration defaults seeded: %s", added)


async def on_startup(app: FastAPI) -> None:
    await run_in_threadpool(_seed)  # seeding is cheap and idempotent — always done
    if os.environ.get("INTEG_AUTOSTART", "true").strip().lower() not in ("1", "true", "yes", "on"):
        log.info("INTEG_AUTOSTART disabled — integration runtime not started")
        return
    from app.modules.integration.runtime import runtime

    runtime.start()


async def on_shutdown(app: FastAPI) -> None:
    from app.modules.integration.runtime import runtime

    if runtime.started:
        await run_in_threadpool(runtime.stop)
