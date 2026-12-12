"""Pure-ASGI middleware: request id, client ip capture, access log."""
from __future__ import annotations

import logging
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import client_ip_var, log_extra, request_id_var

log = logging.getLogger("app.access")


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        rid = headers.get("x-request-id") or uuid.uuid4().hex[:16]
        fwd = headers.get("x-forwarded-for")
        ip = fwd.split(",")[0].strip() if fwd else (scope.get("client") or (None, None))[0]
        t1 = request_id_var.set(rid)
        t2 = client_ip_var.set(ip)
        start = time.perf_counter()
        status = {"code": 0}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                message.setdefault("headers", [])
                message["headers"].append((b"x-request-id", rid.encode()))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            path = scope.get("path", "")
            if path not in ("/health", "/api/v1/health"):
                log.info(
                    "%s %s -> %s",
                    scope.get("method"),
                    path,
                    status["code"],
                    extra=log_extra(duration_ms=round((time.perf_counter() - start) * 1000, 1), ip=ip),
                )
            request_id_var.reset(t1)
            client_ip_var.reset(t2)
