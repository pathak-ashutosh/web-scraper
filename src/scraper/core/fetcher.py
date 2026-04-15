"""HTTP fetcher: httpx + hishel cache + tenacity retries, gated by robots/ratelimit/circuit-breaker.

This is the heart of M1. Every URL fetched anywhere in the system goes through here.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import hishel
import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from scraper.config import Config
from scraper.core.circuit_breaker import CircuitBreaker, CircuitOpen
from scraper.core.ratelimit import DomainRateLimiter
from scraper.core.robots import RobotsCache
from scraper.core.urls import (
    canonicalize_url,
    content_hash,
    is_blocked,
    registered_domain,
    url_hash,
)
from scraper.logging_setup import get_logger

log = get_logger("fetcher")


class FetchSkipped(Exception):
    """Non-error reason to skip: blocklist, robots, circuit-open."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason  # blocklist | robots_block | circuit_open


@dataclass
class FetchResult:
    requested_url: str
    canonical_url: str
    final_url: str
    url_hash: str
    domain: str
    status_code: int
    headers: dict[str, str]
    body: bytes
    content_type: str
    content_hash: str
    fetched_at: datetime
    from_cache: bool
    redirect_chain: list[str]
    elapsed_ms: int
    attempts: int = 1
    extra: dict = field(default_factory=dict)


_TRANSIENT = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)


class _RetriableHttpStatus(Exception):
    def __init__(self, status: int):
        super().__init__(f"http {status}")
        self.status = status


class Fetcher:
    def __init__(self, config: Config):
        self.config = config
        self.user_agent = config.user_agent.render()
        self._semaphore_value = config.rate_limit.global_concurrency

        # global semaphore is created lazily inside the running loop so we don't
        # bind to a loop that won't exist yet.
        self._global_sem: Optional[object] = None

        self.client = self._build_client()
        # robots cache uses an unwrapped client to avoid caching robots.txt itself
        self._robots_client = httpx.AsyncClient(
            http2=config.fetch.http2,
            timeout=config.fetch.timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": self.user_agent},
        )
        self.robots = RobotsCache(config, self._robots_client, self.user_agent)
        self.rate_limiter = DomainRateLimiter(config)
        self.circuit_breaker = CircuitBreaker(config)

    def _build_client(self) -> httpx.AsyncClient:
        cache_dir = self.config.http_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)

        storage = hishel.AsyncFileStorage(base_path=cache_dir)
        controller = hishel.Controller(
            cacheable_methods=["GET"],
            cacheable_status_codes=[200, 203, 300, 301, 308],
            allow_stale=True,
            allow_heuristics=True,
        )
        transport = hishel.AsyncCacheTransport(
            transport=httpx.AsyncHTTPTransport(http2=self.config.fetch.http2, retries=0),
            storage=storage,
            controller=controller,
        )
        return httpx.AsyncClient(
            transport=transport,
            timeout=self.config.fetch.timeout_seconds,
            follow_redirects=self.config.fetch.follow_redirects,
            max_redirects=self.config.fetch.max_redirects,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    async def __aenter__(self) -> "Fetcher":
        import asyncio

        self._global_sem = asyncio.Semaphore(self._semaphore_value)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        await self.client.aclose()
        await self._robots_client.aclose()

    async def fetch(self, url: str) -> FetchResult:
        """Fetch a single URL end-to-end. Raises FetchSkipped or httpx exceptions."""

        canonical = canonicalize_url(url)
        domain = registered_domain(canonical)
        u_hash = url_hash(canonical)

        log_ctx = log.bind(url=canonical, domain=domain, url_hash=u_hash)

        if is_blocked(canonical, self.config.blocklist_path()):
            log_ctx.info("blocklist_skip")
            raise FetchSkipped("blocklist", f"{domain} is on the blocklist")

        try:
            self.circuit_breaker.check(domain)
        except CircuitOpen as exc:
            log_ctx.warning("circuit_open", retry_after=exc.retry_after)
            raise FetchSkipped("circuit_open", str(exc)) from exc

        if not await self.robots.allowed(canonical):
            log_ctx.info("robots_block")
            raise FetchSkipped("robots_block", f"robots.txt disallows {canonical}")

        assert self._global_sem is not None, "Fetcher must be used as an async context manager"

        attempts = {"n": 0}

        async def _do_request() -> httpx.Response:
            attempts["n"] += 1
            resp = await self.client.get(canonical)
            if 500 <= resp.status_code < 600:
                raise _RetriableHttpStatus(resp.status_code)
            return resp

        retrying = AsyncRetrying(
            stop=stop_after_attempt(self.config.fetch.max_retries + 1),
            wait=wait_random_exponential(
                multiplier=self.config.fetch.retry_min_wait,
                max=self.config.fetch.retry_max_wait,
            ),
            retry=retry_if_exception_type((*_TRANSIENT, _RetriableHttpStatus)),
            reraise=True,
        )

        start = time.perf_counter()
        try:
            async with self._global_sem:  # type: ignore[union-attr]
                async with self.rate_limiter.acquire(domain):
                    async for attempt in retrying:
                        with attempt:
                            response = await _do_request()
        except (_RetriableHttpStatus, *_TRANSIENT) as exc:
            self.circuit_breaker.record_failure(domain)
            log_ctx.error("fetch_failed", error=str(exc), attempts=attempts["n"])
            raise

        elapsed_ms = int((time.perf_counter() - start) * 1000)

        if response.status_code >= 400:
            self.circuit_breaker.record_failure(domain)
            log_ctx.warning(
                "http_error",
                status=response.status_code,
                attempts=attempts["n"],
            )
            response.raise_for_status()  # raises httpx.HTTPStatusError

        self.circuit_breaker.record_success(domain)

        body = response.content
        from_cache = bool(response.extensions.get("from_cache", False))
        redirect_chain = [str(r.url) for r in response.history]

        result = FetchResult(
            requested_url=url,
            canonical_url=canonical,
            final_url=str(response.url),
            url_hash=u_hash,
            domain=domain,
            status_code=response.status_code,
            headers=dict(response.headers),
            body=body,
            content_type=response.headers.get("content-type", ""),
            content_hash=content_hash(body),
            fetched_at=datetime.now(timezone.utc),
            from_cache=from_cache,
            redirect_chain=redirect_chain,
            elapsed_ms=elapsed_ms,
            attempts=attempts["n"],
        )

        log_ctx.info(
            "fetched",
            status=response.status_code,
            bytes=len(body),
            from_cache=from_cache,
            elapsed_ms=elapsed_ms,
            attempts=attempts["n"],
        )
        return result
