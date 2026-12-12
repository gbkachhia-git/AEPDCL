"""DEV-ONLY app composition for the GRID-LF stream: platform core + the loadflow/whatif/rms modules only.

Other streams edit their own modules concurrently; mounting only what this stream needs keeps the dev server stable. The
production app (``app.main:app``) mounts every module via auto-discovery — this file never ships and changes nothing there.
When ``LF_DEV_FEED`` is not "0" it also starts a tiny live-telemetry feeder (tests/loadflow/dev_feed.py) that stands in for the
Integration Hub's ingestion so live RMS / WebSocket behaviour can be verified.

    uvicorn tests.loadflow.lf_dev_app:app --port 8050        (run from main/backend, DATABASE_URL -> discom_main_lf)
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from app.core import modules as _mods

CORE = ["admin", "assets", "auth", "settings", "telemetry", "ws"]
MINE = ["loadflow", "whatif", "rms"]
_ENABLED = [m for m in (CORE + MINE + [x for x in os.environ.get("LF_EXTRA_MODULES", "").split(",") if x]) if m]
_orig = _mods.module_names
_mods.module_names = lambda: [m for m in _orig() if m in _ENABLED]  # type: ignore[assignment]

from app.main import app  # noqa: E402

if os.environ.get("LF_DEV_FEED", "1") != "0":
    _inner = app.router.lifespan_context

    @asynccontextmanager
    async def _lifespan(a):
        async with _inner(a):
            from tests.loadflow import dev_feed

            dev_feed.start()
            try:
                yield
            finally:
                dev_feed.stop()

    app.router.lifespan_context = _lifespan  # type: ignore[assignment]
