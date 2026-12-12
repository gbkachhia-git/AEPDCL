"""Error envelope: {"error": {"code", "message", "details"}} for every failure."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("app.errors")


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: Any = None, headers: dict | None = None):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers or {}
        super().__init__(message)


def bad_request(msg: str, code: str = "bad_request", details: Any = None) -> ApiError:
    return ApiError(400, code, msg, details)


def not_found(msg: str = "Not found", code: str = "not_found", details: Any = None) -> ApiError:
    return ApiError(404, code, msg, details)


def conflict(msg: str, code: str = "conflict", details: Any = None) -> ApiError:
    return ApiError(409, code, msg, details)


def forbidden(msg: str = "Forbidden", code: str = "forbidden", details: Any = None) -> ApiError:
    return ApiError(403, code, msg, details)


def unauthorized(msg: str = "Not authenticated", code: str = "unauthorized") -> ApiError:
    return ApiError(401, code, msg, None, {"WWW-Authenticate": "Bearer"})


def unprocessable(msg: str, code: str = "unprocessable", details: Any = None) -> ApiError:
    return ApiError(422, code, msg, details)


def _envelope(status: int, code: str, message: str, details: Any = None, headers: dict | None = None) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details}}
    return JSONResponse(status_code=status, content=body, headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return _envelope(exc.status_code, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException):
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _envelope(exc.status_code, code, str(exc.detail), None, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        details = [
            {"loc": [str(x) for x in e.get("loc", [])], "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()
        ]
        return _envelope(422, "validation_error", "Request validation failed", details)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log.exception("unhandled error: %s", exc)
        return _envelope(500, "internal_error", "Internal server error")
