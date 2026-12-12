"""Module auto-discovery: every `app/modules/<m>/` package may provide
   models.py      — SQLAlchemy models (imported before schema creation)
   router.py      — `router` (mounted under /api/v1) and/or `ws_router` (mounted at the root)
   hooks.py       — optional `on_startup(app)` / `on_shutdown(app)` (start/stop background workers)
"""
from __future__ import annotations

import importlib
import logging
import pkgutil

from fastapi import FastAPI

import app.modules as modules_pkg

log = logging.getLogger("app.modules")


def module_names() -> list[str]:
    return sorted(m.name for m in pkgutil.iter_modules(modules_pkg.__path__) if m.ispkg)


def _try_import(dotted: str):
    try:
        return importlib.import_module(dotted)
    except ModuleNotFoundError as e:
        if e.name == dotted:
            return None
        raise


def import_models() -> None:
    for name in module_names():
        _try_import(f"app.modules.{name}.models")


def include_routers(app: FastAPI, prefix: str = "/api/v1") -> list[str]:
    mounted = []
    for name in module_names():
        mod = _try_import(f"app.modules.{name}.router")
        if mod is None:
            continue
        if hasattr(mod, "router"):
            app.include_router(mod.router, prefix=prefix)
            mounted.append(name)
        if hasattr(mod, "ws_router"):
            app.include_router(mod.ws_router)
    log.info("mounted modules: %s", mounted)
    return mounted


async def run_hooks(app: FastAPI, hook: str) -> None:
    for name in module_names():
        mod = _try_import(f"app.modules.{name}.hooks")
        fn = getattr(mod, hook, None) if mod else None
        if fn is None:
            continue
        try:
            res = fn(app)
            if hasattr(res, "__await__"):
                await res
        except Exception:
            log.exception("module hook %s.%s failed", name, hook)
