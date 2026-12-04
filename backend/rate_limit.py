"""In-memory sliding-window rate limiter.

Sufficient for a single Render instance. If the service is ever scaled to
multiple instances, move this to Redis so the budget is shared.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

from backend import config, tenancy
from backend.auth import client_ip


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float = 60.0):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > _PRUNE_ABOVE_KEYS:
                self._prune(now)
            hits = self._hits[key]
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                retry_after = int(self.window - (now - hits[0])) + 1
                raise HTTPException(
                    status_code=429,
                    detail="Too many requests, slow down.",
                    headers={"Retry-After": str(retry_after)},
                )
            hits.append(now)

    def _prune(self, now: float) -> None:
        """Drop keys whose every hit is out of the window, so many one-off clients can't grow memory forever."""
        for key in [k for k, hits in self._hits.items() if not hits or now - hits[-1] > self.window]:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_PRUNE_ABOVE_KEYS = 10_000

llm_limiter = SlidingWindowLimiter(config.LLM_RATE_LIMIT_PER_MINUTE)
account_limiter = SlidingWindowLimiter(config.ACCOUNT_RATE_LIMIT_PER_MINUTE)
# Expensive routes (a pattern rebuild, a collector run): per tenant, since a tenant can change IP but not account.
heavy_limiter = SlidingWindowLimiter(config.HEAVY_RATE_LIMIT_PER_HOUR, window_seconds=3600)


def limit_llm(request: Request) -> None:
    """Dependency for LLM-backed endpoints - keyed per client IP so re-logging in can't reset the budget."""
    llm_limiter.check(client_ip(request))


def limit_account_add(request: Request) -> None:
    """Dependency for POST /accounts: each call spends one platform lookup (YouTube quota or a paid X/Instagram read)
    and queues a collection run. Keyed per client IP, like limit_llm: the no-login demo shares one tenant."""
    account_limiter.check(client_ip(request))


async def limit_heavy() -> None:
    """Dependency for CPU- or quota-heavy routes. Must come after auth.require_auth, which sets the tenant;
    async so it reads the tenant from the request's own context."""
    heavy_limiter.check(tenancy.current())
