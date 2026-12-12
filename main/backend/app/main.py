"""FastAPI application factory."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.core import bootstrap
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.modules import include_routers, run_hooks
from app.core.ws_hub import hub

log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    hub.bind_loop(asyncio.get_running_loop())
    await run_in_threadpool(bootstrap.run_bootstrap)
    await run_hooks(app, "on_startup")
    log.info("application started")
    try:
        yield
    finally:
        await run_hooks(app, "on_shutdown")
        hub.loop = None


def create_app() -> FastAPI:
    s = get_settings()
    configure_logging(s.log_level, s.log_json)
    app = FastAPI(title=s.app_name, version=s.version, lifespan=lifespan, docs_url="/docs", openapi_url="/openapi.json")
    app.add_middleware(
        CORSMiddleware, allow_origins=s.cors_origin_list, allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Request-ID", "Content-Disposition"],
    )
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)
    include_routers(app, "/api/v1")

    def health() -> dict:
        db_ok = True
        try:
            with get_engine().connect() as c:
                c.execute(text("SELECT 1"))
        except Exception:
            db_ok = False
        return {
            "status": "ok" if db_ok else "degraded", "version": s.version, "time": datetime.now(timezone.utc).isoformat(),
            "db": db_ok, "features": bootstrap.FEATURES, "ws": hub.stats(),
        }

    app.add_api_route("/health", health, methods=["GET"], tags=["system"])
    app.add_api_route("/api/v1/health", health, methods=["GET"], tags=["system"])
    return app


app = create_app()
