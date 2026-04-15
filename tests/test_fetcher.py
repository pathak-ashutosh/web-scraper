"""Fetcher tests: cover the failsafe paths (blocklist, robots, circuit, retry, 4xx, 5xx).

We use respx to mock httpx at the AsyncClient.send level — that's above the hishel
cache transport, so the cache layer is effectively transparent for these tests.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from scraper.core.fetcher import Fetcher, FetchSkipped
from scraper.core.urls import _load_blocklist


@pytest.fixture(autouse=True)
def _bust_blocklist_cache():
    _load_blocklist.cache_clear()
    yield
    _load_blocklist.cache_clear()


@pytest.mark.asyncio
class TestFetcherHappyPath:
    @respx.mock
    async def test_basic_get(self, cfg):
        respx.get("https://ex.test/page").mock(
            return_value=httpx.Response(
                200,
                content=b"<html><body>hi</body></html>",
                headers={"content-type": "text/html"},
            )
        )
        async with Fetcher(cfg) as f:
            result = await f.fetch("https://ex.test/page")
        assert result.status_code == 200
        assert b"hi" in result.body
        assert result.domain == "ex.test"
        assert result.attempts == 1
        assert result.from_cache is False
        assert result.content_type.startswith("text/html")
        assert len(result.url_hash) == 16
        assert len(result.content_hash) == 64


@pytest.mark.asyncio
class TestFetcherBlocklist:
    @respx.mock
    async def test_blocklist_short_circuits(self, cfg):
        cfg.blocklist_path().write_text("blocked.test\n", encoding="utf-8")
        # No respx mock — if we reach the network the test fails
        async with Fetcher(cfg) as f:
            with pytest.raises(FetchSkipped) as ei:
                await f.fetch("https://blocked.test/x")
        assert ei.value.reason == "blocklist"


@pytest.mark.asyncio
class TestFetcherRobots:
    @respx.mock
    async def test_robots_block(self, cfg):
        cfg.robots.respect = True
        respx.get("https://robots.test/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )
        async with Fetcher(cfg) as f:
            with pytest.raises(FetchSkipped) as ei:
                await f.fetch("https://robots.test/anything")
        assert ei.value.reason == "robots_block"


@pytest.mark.asyncio
class TestFetcherRetries:
    @respx.mock
    async def test_retries_5xx_then_succeeds(self, cfg):
        # First call → 503, second → 200
        respx.get("https://flaky.test/x").mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(200, content=b"ok"),
            ]
        )
        async with Fetcher(cfg) as f:
            result = await f.fetch("https://flaky.test/x")
        assert result.status_code == 200
        assert result.attempts == 2

    @respx.mock
    async def test_does_not_retry_4xx(self, cfg):
        route = respx.get("https://four.test/x").mock(return_value=httpx.Response(404))
        async with Fetcher(cfg) as f:
            with pytest.raises(httpx.HTTPStatusError):
                await f.fetch("https://four.test/x")
        assert route.call_count == 1  # no retries

    @respx.mock
    async def test_retries_exhaust_then_raise(self, cfg):
        respx.get("https://broken.test/x").mock(return_value=httpx.Response(503))
        async with Fetcher(cfg) as f:
            with pytest.raises(Exception):
                await f.fetch("https://broken.test/x")


@pytest.mark.asyncio
class TestFetcherCircuit:
    @respx.mock
    async def test_circuit_opens_after_repeated_failures(self, cfg):
        # threshold=2 in the test config
        respx.get("https://burn.test/x").mock(return_value=httpx.Response(404))
        async with Fetcher(cfg) as f:
            with pytest.raises(httpx.HTTPStatusError):
                await f.fetch("https://burn.test/x")
            with pytest.raises(httpx.HTTPStatusError):
                await f.fetch("https://burn.test/x")
            # third attempt should now short-circuit on the breaker
            with pytest.raises(FetchSkipped) as ei:
                await f.fetch("https://burn.test/x")
            assert ei.value.reason == "circuit_open"


@pytest.mark.asyncio
class TestFetcherTimeoutClass:
    @respx.mock
    async def test_timeout_propagates(self, cfg):
        respx.get("https://slow.test/x").mock(side_effect=httpx.ReadTimeout("slow"))
        async with Fetcher(cfg) as f:
            with pytest.raises(httpx.TimeoutException):
                await f.fetch("https://slow.test/x")
