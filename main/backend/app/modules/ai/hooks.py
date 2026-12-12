"""Startup for AI-CORE: seed the knowledge base (idempotent), build the BM25 index, create/refresh the read-only DB role.
Nothing here may prevent the application from starting."""
from __future__ import annotations

import logging

from fastapi.concurrency import run_in_threadpool

log = logging.getLogger("ai")


def _startup() -> None:
    from app.core.db import session_scope
    from app.modules.ai.nlq import executor
    from app.modules.ai.rag import service as rag

    try:
        with session_scope() as db:
            res = rag.seed_kb_if_needed(db)
        with session_scope() as db:
            stats = rag.reindex(db)
        log.info("knowledge base ready: seeded=%s index=%s", res, stats)
    except Exception:  # noqa: BLE001
        log.exception("knowledge-base seeding failed (continuing without it)")
    try:
        log.info("nlq read-only role: %s", executor.ensure_ro_role()["detail"])
    except Exception:  # noqa: BLE001
        log.exception("read-only role setup failed (falling back to READ ONLY transactions)")


async def on_startup(app) -> None:  # noqa: ANN001
    await run_in_threadpool(_startup)
