"""DISCOM Grid Simulator — FastAPI application (independent of the main platform)."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import get_settings
from .routers import core, data, facades, integration, ops
from .routers import ws as ws_router
from .runtime import run_loop, runtime
from .seed import ensure_seeded

log = logging.getLogger("sim")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    logging.basicConfig(level=s.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, ensure_seeded, runtime)
    runtime.ws_count = lambda: ws_router.manager.count
    runtime.start_services()
    for _ in range(30):  # give the broker up to 3 s so the first ticks are not dropped
        if runtime.mqtt is None or runtime.mqtt.connected or not s.mqtt_enabled:
            break
        await asyncio.sleep(0.1)
    task = asyncio.create_task(run_loop(runtime, ws_router.manager))
    if s.autostart and runtime.loaded:
        runtime.start()
        log.info("simulator auto-started")
    yield
    task.cancel()
    runtime.stop_services()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="DISCOM Grid Simulator API", version=s.version, lifespan=lifespan,
                  description="Independent simulator of a DISCOM's IT/OT systems (SCADA, GIS, AMI/MDMS, OMS, Billing, ERP, Asset-Mgmt). All data is synthetic.",
                  openapi_tags=[{"name": n} for n in ("health", "auth", "sim", "network", "telemetry", "events", "scenarios", "switching", "history",
                                                      "gis", "scada", "ami", "oms", "billing", "erp", "assetmgmt", "receivers", "admin")])
    app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_credentials=False, allow_methods=["*"], allow_headers=["*"])
    for r in (core.router, data.router, ops.router, facades.router, integration.router):
        app.include_router(r, prefix="/api/v1")
    app.include_router(ws_router.router)

    @app.get("/health", include_in_schema=False)
    def root_health():
        return core.health()

    return app


app = create_app()
