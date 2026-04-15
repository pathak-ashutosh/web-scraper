"""Tests for the robots.txt cache + Protego integration."""

from __future__ import annotations

import httpx
import pytest
import respx

from scraper.core.robots import RobotsCache


@pytest.fixture
async def client() -> httpx.AsyncClient:
    async with httpx.AsyncClient() as c:
        yield c


@pytest.mark.asyncio
class TestRobotsCache:
    @respx.mock
    async def test_allows_when_robots_permits(self, cfg, client):
        cfg.robots.respect = True
        respx.get("https://allow.example/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
        )
        cache = RobotsCache(cfg, client, "scraper-test/0")
        assert await cache.allowed("https://allow.example/page") is True

    @respx.mock
    async def test_blocks_when_robots_disallows(self, cfg, client):
        cfg.robots.respect = True
        respx.get("https://deny.example/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )
        cache = RobotsCache(cfg, client, "scraper-test/0")
        assert await cache.allowed("https://deny.example/secret") is False

    @respx.mock
    async def test_4xx_treated_as_open(self, cfg, client):
        cfg.robots.respect = True
        respx.get("https://noblock.example/robots.txt").mock(return_value=httpx.Response(404))
        cache = RobotsCache(cfg, client, "scraper-test/0")
        assert await cache.allowed("https://noblock.example/x") is True

    @respx.mock
    async def test_caches_result(self, cfg, client):
        cfg.robots.respect = True
        route = respx.get("https://cached.example/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
        )
        cache = RobotsCache(cfg, client, "scraper-test/0")
        await cache.allowed("https://cached.example/a")
        await cache.allowed("https://cached.example/b")
        await cache.allowed("https://cached.example/c")
        assert route.call_count == 1

    @respx.mock
    async def test_respects_disabled_flag(self, cfg, client):
        cfg.robots.respect = False
        # No mock registered — if we hit the network the test would fail
        cache = RobotsCache(cfg, client, "scraper-test/0")
        assert await cache.allowed("https://anything.example/any") is True

    @respx.mock
    async def test_partial_disallow(self, cfg, client):
        cfg.robots.respect = True
        respx.get("https://mix.example/robots.txt").mock(
            return_value=httpx.Response(
                200, text="User-agent: *\nDisallow: /private/\nAllow: /\n"
            )
        )
        cache = RobotsCache(cfg, client, "scraper-test/0")
        assert await cache.allowed("https://mix.example/public") is True
        assert await cache.allowed("https://mix.example/private/secret") is False

    @respx.mock
    async def test_network_error_treated_as_open(self, cfg, client):
        cfg.robots.respect = True
        respx.get("https://nope.example/robots.txt").mock(
            side_effect=httpx.ConnectError("nope")
        )
        cache = RobotsCache(cfg, client, "scraper-test/0")
        assert await cache.allowed("https://nope.example/x") is True
