"""
services/scheduler/middleware.py

Production middleware stack for the Carbon-Aware Scheduler API.

Middleware (applied in order — outermost first):
  1. RequestIDMiddleware
       Reads X-Request-ID header or generates a UUID v4.
       Writes it back in the response header.
       Binds it to structlog contextvars for the lifetime of the request.

  2. PrometheusMiddleware
       Records cas_http_requests_total and cas_http_request_duration_seconds
       for every HTTP request (skips /metrics itself to avoid recursion).

Exception handlers (registered on the FastAPI app):
  - RequestValidationError → 422 with structured field-level errors
  - HTTPException          → uniform JSON envelope
  - Exception              → 500 with request_id (no stack trace in body)

All error responses follow the same envelope:
    {
      "error": {
        "code":       "VALIDATION_ERROR",
        "message":    "human-readable",
        "request_id": "uuid",
        "details":    [...]   # only for validation errors
      }
    }
"""

from __future__ import annotations

import time
import uuid
from typing import Callable

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from services.scheduler.logging_config import bind_request_id, clear_request_context
from services.scheduler.metrics import http_request_duration_seconds, http_requests_total

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# 1. Request ID middleware
# ---------------------------------------------------------------------------

class RequestIDMiddleware(BaseHTTPMiddleware):
    """
    Propagate or generate a request ID for every HTTP request.

    - Reads X-Request-ID from the incoming request.
    - If absent, generates a UUID4.
    - Binds it to structlog contextvars (async-safe via contextvars).
    - Echoes it back in the X-Request-ID response header.
    - Clears structlog context after the response is sent.
    """

    HEADER = "X-Request-ID"

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        request_id = request.headers.get(self.HEADER) or str(uuid.uuid4())
        bind_request_id(request_id)
        try:
            response = await call_next(request)
            response.headers[self.HEADER] = request_id
            return response
        finally:
            clear_request_context()


# ---------------------------------------------------------------------------
# 2. Prometheus HTTP metrics middleware
# ---------------------------------------------------------------------------

class PrometheusMiddleware(BaseHTTPMiddleware):
    """
    Record HTTP request counts and latency in the Prometheus registry.

    Skips /metrics itself (avoid double-counting the scrape endpoint).
    Normalises path templates where FastAPI exposes them, falling back
    to the raw path for unknown routes.
    """

    SKIP_PATHS = frozenset({"/metrics", "/health", "/favicon.ico"})

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        path = request.url.path
        if path in self.SKIP_PATHS:
            return await call_next(request)

        # Use the route's path template (e.g. /api/v1/tasks/{task_id})
        # instead of the concrete path to avoid high-cardinality labels.
        route = request.scope.get("route")
        label_path = getattr(route, "path", path) if route else path

        method = request.method
        start  = time.perf_counter()

        response = await call_next(request)

        duration = time.perf_counter() - start
        status   = str(response.status_code)

        http_requests_total.labels(
            method=method, path=label_path, status_code=status
        ).inc()
        http_request_duration_seconds.labels(
            method=method, path=label_path
        ).observe(duration)

        return response


# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------

def _error_body(code: str, message: str, request: Request, details=None) -> dict:
    request_id = request.headers.get("X-Request-ID", "unknown")
    body: dict = {"error": {"code": code, "message": message, "request_id": request_id}}
    if details:
        body["error"]["details"] = details
    return body


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    details = [
        {
            "field": ".".join(str(loc) for loc in err["loc"]),
            "message": err["msg"],
            "type": err["type"],
        }
        for err in exc.errors()
    ]
    logger.warning(
        "http.validation_error",
        path=str(request.url.path),
        errors=details,
    )
    return JSONResponse(
        status_code=422,
        content=_error_body("VALIDATION_ERROR", "Request body or parameters failed validation.", request, details),
    )


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    logger.warning(
        "http.exception",
        path=str(request.url.path),
        status_code=exc.status_code,
        detail=str(exc.detail),
    )
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_body(
            f"HTTP_{exc.status_code}",
            str(exc.detail) if exc.detail else "An error occurred.",
            request,
        ),
        headers=dict(exc.headers or {}),
    )


async def unhandled_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    logger.exception(
        "http.unhandled_exception",
        path=str(request.url.path),
        exc_info=exc,
    )
    return JSONResponse(
        status_code=500,
        content=_error_body(
            "INTERNAL_SERVER_ERROR",
            "An unexpected error occurred. Check server logs with the request_id.",
            request,
        ),
    )


# ---------------------------------------------------------------------------
# Registration helper
# ---------------------------------------------------------------------------

def register_middleware_and_handlers(app: FastAPI) -> None:
    """
    Attach all middleware and exception handlers to the FastAPI app.
    Call this after app creation, before lifespan starts.

    Order matters for middleware — Starlette applies them inside-out:
    the last .add_middleware() call is the outermost wrapper.
    We want: RequestID (outer) → Prometheus (inner) → route handler.
    So add Prometheus first, RequestID second.
    """
    app.add_middleware(PrometheusMiddleware)
    app.add_middleware(RequestIDMiddleware)

    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)

    logger.info("middleware.registered", middleware=["RequestID", "Prometheus"])
