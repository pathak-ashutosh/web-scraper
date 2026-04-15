"""Tests for the per-domain rate limiter.

We don't assert wall-clock timing precisely (flaky), just that the limiter object
is reused per-domain and that overrides are respected.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from scraper.core.ratelimit import DomainRateLimiter


class TestDomainRateLimiter:
    def test_caches_limiter_per_domain(self, cfg):
        rl = DomainRateLimiter(cfg)
        a1 = rl._limiter_for("example.com")
        a2 = rl._limiter_for("example.com")
        b = rl._limiter_for("other.com")
        assert a1 is a2
        assert a1 is not b

    def test_uses_override_when_present(self, cfg):
        cfg.rate_limit.overrides = {"slow.com": (1, 5.0)}
        rl = DomainRateLimiter(cfg)
        limiter = rl._limiter_for("slow.com")
        # AsyncLimiter exposes max_rate / time_period
        assert limiter.max_rate == 1
        assert limiter.time_period == 5.0

    def test_uses_default_otherwise(self, cfg):
        rl = DomainRateLimiter(cfg)
        limiter = rl._limiter_for("plain.com")
        assert limiter.max_rate == cfg.rate_limit.default_max_requests
        assert limiter.time_period == cfg.rate_limit.default_per_seconds

    @pytest.mark.asyncio
    async def test_acquire_serialises_calls(self, cfg):
        # use a tighter limit so the test actually observes throttling
        cfg.rate_limit.default_max_requests = 1
        cfg.rate_limit.default_per_seconds = 0.05
        rl = DomainRateLimiter(cfg)

        async def hit():
            async with rl.acquire("ex.com"):
                return time.perf_counter()

        # 3 hits at 1 per 50ms should take ~100ms minimum
        start = time.perf_counter()
        results = await asyncio.gather(hit(), hit(), hit())
        elapsed = time.perf_counter() - start
        assert len(results) == 3
        assert elapsed >= 0.08  # leave a bit of slack
