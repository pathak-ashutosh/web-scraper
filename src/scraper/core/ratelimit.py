"""Per-domain token-bucket rate limiter. Defaults from config; per-domain overrides
let us enforce e.g. arxiv.org's 1-req-per-3-seconds policy.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from aiolimiter import AsyncLimiter

from scraper.config import Config


class DomainRateLimiter:
    def __init__(self, config: Config):
        self.config = config
        self._limiters: dict[str, AsyncLimiter] = {}

    def _limiter_for(self, domain: str) -> AsyncLimiter:
        existing = self._limiters.get(domain)
        if existing is not None:
            return existing
        override = self.config.rate_limit.overrides.get(domain)
        if override is not None:
            max_req, per_sec = override
        else:
            max_req = self.config.rate_limit.default_max_requests
            per_sec = self.config.rate_limit.default_per_seconds
        limiter = AsyncLimiter(max_req, per_sec)
        self._limiters[domain] = limiter
        return limiter

    @asynccontextmanager
    async def acquire(self, domain: str) -> AsyncIterator[None]:
        limiter = self._limiter_for(domain)
        async with limiter:
            yield
