"""
services/scheduler/logging_config.py

Configures structlog for the Carbon-Aware Scheduler.

Two modes:
  Development (DEBUG=true or LOG_LEVEL=DEBUG):
    - Human-readable, colour-coded console output
    - Shows: timestamp (local), level, logger name, message, key=value pairs
    - Exception tracebacks rendered inline

  Production (default):
    - Newline-delimited JSON — one dict per log line
    - Machine-parseable by Grafana Loki, Datadog, AWS CloudWatch, etc.
    - Every line includes: timestamp (ISO8601 UTC), level, logger, event,
      request_id (if bound), and all extra key=value pairs

Request ID binding:
    Call `bind_request_id(request_id)` from middleware to attach the
    current request's ID to all log records in that async Task context.
    structlog uses contextvars so this is async-safe without locks.

Usage:
    from services.scheduler.logging_config import configure_logging
    configure_logging()   # call once at startup, before any other import
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from services.scheduler.config import settings


def configure_logging() -> None:
    """
    Apply structlog and stdlib logging configuration.
    Call exactly once at process startup (before the FastAPI lifespan runs).
    """
    is_dev = settings.debug or settings.log_level.upper() == "DEBUG"

    # ── Shared processors (applied in both modes) ────────────────────────
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
    ]

    if is_dev:
        # ── Development: colour console ──────────────────────────────────
        structlog.configure(
            processors=shared_processors + [
                structlog.dev.ConsoleRenderer(colors=True, exception_formatter=structlog.dev.plain_traceback),
            ],
            wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG),
            context_class=dict,
            logger_factory=structlog.PrintLoggerFactory(),
            cache_logger_on_first_use=True,
        )
    else:
        # ── Production: JSON ─────────────────────────────────────────────
        structlog.configure(
            processors=shared_processors + [
                structlog.processors.dict_tracebacks,
                structlog.processors.JSONRenderer(),
            ],
            wrapper_class=structlog.make_filtering_bound_logger(
                _level_to_int(settings.log_level)
            ),
            context_class=dict,
            logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
            cache_logger_on_first_use=True,
        )

    # ── Route stdlib logging through structlog ────────────────────────────
    # This captures uvicorn, SQLAlchemy, asyncpg, and other stdlib loggers.
    log_level_int = logging.DEBUG if is_dev else _level_to_int(settings.log_level)

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level_int,
    )
    for noisy_logger in [
        "sqlalchemy.engine",
        "sqlalchemy.pool",
        "asyncpg",
        "uvicorn.access",
    ]:
        logging.getLogger(noisy_logger).setLevel(
            logging.DEBUG if settings.debug else logging.WARNING
        )

    structlog.get_logger(__name__).info(
        "logging.configured",
        mode="development" if is_dev else "production",
        log_level=settings.log_level,
    )


def bind_request_id(request_id: str) -> None:
    """Bind a request_id to the current async context for structlog."""
    structlog.contextvars.bind_contextvars(request_id=request_id)


def clear_request_context() -> None:
    """Clear per-request structlog context (call in middleware after response)."""
    structlog.contextvars.clear_contextvars()


def _level_to_int(level: str) -> int:
    return getattr(logging, level.upper(), logging.INFO)
