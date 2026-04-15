"""Headless-browser fallback. Lazily starts a Chromium instance the first time it's
needed and reuses it across the crawl. Triggered when the regular httpx fetch returns
content that's too thin to extract.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Optional

from scraper.config import Config
from scraper.core.fetcher import FetchResult
from scraper.core.urls import canonicalize_url, content_hash, registered_domain, url_hash
from scraper.logging_setup import get_logger

log = get_logger("playwright_fallback")


class PlaywrightFallback:
    """Single-browser, on-demand headless fetcher."""

    def __init__(self, config: Config, user_agent: str):
        self.config = config
        self.user_agent = user_agent
        self._playwright = None
        self._browser = None
        self._started = False
        self._start_lock = asyncio.Lock()

    async def _start(self) -> None:
        if self._started:
            return
        async with self._start_lock:
            if self._started:  # double-checked locking
                return
            from playwright.async_api import async_playwright

            log.info("playwright_starting")
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=self.config.playwright.headless
            )
            self._started = True
            log.info("playwright_started")

    async def stop(self) -> None:
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception as exc:
                log.warning("playwright_browser_close_failed", error=str(exc))
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception as exc:
                log.warning("playwright_stop_failed", error=str(exc))
        self._started = False
        self._browser = None
        self._playwright = None

    async def fetch(self, url: str) -> FetchResult:
        await self._start()
        assert self._browser is not None

        canonical = canonicalize_url(url)
        u_hash = url_hash(canonical)
        domain = registered_domain(canonical)

        context = await self._browser.new_context(
            user_agent=self.user_agent,
            viewport={"width": 1366, "height": 900},
            locale="en-US",
        )
        page = await context.new_page()

        start = time.perf_counter()
        try:
            response = await page.goto(
                url,
                wait_until=self.config.playwright.wait_until,  # type: ignore[arg-type]
                timeout=int(self.config.playwright.timeout_seconds * 1000),
            )
            html = await page.content()
            status = response.status if response else 200
            headers = dict(response.headers) if response else {}
            final_url = page.url
        finally:
            await context.close()

        body = html.encode("utf-8")
        elapsed_ms = int((time.perf_counter() - start) * 1000)

        log.info(
            "playwright_fetched",
            url=canonical,
            final_url=final_url,
            status=status,
            bytes=len(body),
            elapsed_ms=elapsed_ms,
        )

        return FetchResult(
            requested_url=url,
            canonical_url=canonical,
            final_url=final_url,
            url_hash=u_hash,
            domain=domain,
            status_code=status,
            headers=headers,
            body=body,
            content_type=headers.get("content-type", "text/html"),
            content_hash=content_hash(body),
            fetched_at=datetime.now(timezone.utc),
            from_cache=False,
            redirect_chain=[],
            elapsed_ms=elapsed_ms,
            attempts=1,
            extra={"fetcher": "playwright"},
        )
