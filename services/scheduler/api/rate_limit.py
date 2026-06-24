"""
services/scheduler/api/rate_limit.py

Sliding-window in-memory rate limiter.

Why not slowapi?
  slowapi is a convenience wrapper around limits/storage that adds Redis as
  a dep for distributed setups — overkill for a single-process simulation.
  This implementation is ~50 lines, zero deps, and is accurate for our
  single-event-loop architecture (no race conditions possible).

Usage (FastAPI endpoint):
    from services.scheduler.api.rate_limit import RateLimiter
    limiter = RateLimiter(max_calls=30, period_seconds=60)

    @router.post("/tasks")
    async def create_task(request: Request, ...):
        await limiter.check(request)    # raises HTTP 429 if exceeded
        ...

    Alternatively, use the Depends form:
        @router.post("/tasks", dependencies=[Depends(limiter)])
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from typing import Callable, Deque, Dict, Optional

from fastapi import HTTPException, Request, status


class RateLimiter:
    """
    Sliding-window rate limiter keyed by client IP (X-Forwarded-For → remote_addr).

    Thread-safe within a single asyncio event loop (no concurrent mutations).

    Args:
        max_calls:       Maximum allowed requests in the window.
        period_seconds:  Window length in seconds.
        key_func:        Extract the rate-limit key from a Request.
                         Defaults to remote address.
    """

    def __init__(
        self,
        max_calls: int,
        period_seconds: float,
        key_func: Optional[Callable[[Request], str]] = None,
    ) -> None:
        self._max = max_calls
        self._period = period_seconds
        self._key_func = key_func or _default_key
        self._windows: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check(self, request: Request) -> None:
        """
        Raise HTTP 429 if the caller has exceeded the rate limit.
        Call this at the start of any protected endpoint handler.
        """
        key = self._key_func(request)
        now = time.monotonic()

        async with self._lock:
            window = self._windows[key]
            cutoff = now - self._period

            # Evict expired entries
            while window and window[0] < cutoff:
                window.popleft()

            if len(window) >= self._max:
                retry_after = int(self._period - (now - window[0])) + 1
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "error": "rate_limit_exceeded",
                        "limit": self._max,
                        "period_seconds": self._period,
                        "retry_after_seconds": retry_after,
                    },
                    headers={"Retry-After": str(retry_after)},
                )

            window.append(now)

    async def __call__(self, request: Request) -> None:
        """Dependency-injection form: `Depends(limiter)`."""
        await self.check(request)

    def remaining(self, request: Request) -> int:
        """Return calls remaining in the current window (best-effort, not locked)."""
        key = self._key_func(request)
        now = time.monotonic()
        cutoff = now - self._period
        window = self._windows.get(key, deque())
        active = sum(1 for t in window if t >= cutoff)
        return max(0, self._max - active)


def _default_key(request: Request) -> str:
    """
    Extract rate-limit key from request.
    Honours X-Forwarded-For for reverse-proxy deployments.
    """
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


# ── Module-level instances ─────────────────────────────────────────────────
# POST /tasks: 30 submissions per minute per IP.
# Prevents queue flooding during simulation runs.
task_submit_limiter = RateLimiter(max_calls=30, period_seconds=60)
