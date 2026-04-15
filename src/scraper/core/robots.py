"""Per-domain robots.txt cache. Uses protego (Scrapy's parser) — handles wildcards
and crawl-delay correctly, unlike stdlib urllib.robotparser.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import httpx
from protego import Protego

from scraper.config import Config
from scraper.core.urls import registered_domain
from scraper.logging_setup import get_logger

log = get_logger("robots")


@dataclass
class _CachedRobots:
    parser: Optional[Protego]
    fetched_at: float
    crawl_delay: Optional[float] = None


class RobotsCache:
    def __init__(self, config: Config, client: httpx.AsyncClient, user_agent: str):
        self.config = config
        self.client = client
        self.user_agent = user_agent
        self._cache: dict[str, _CachedRobots] = {}

    async def _fetch(self, scheme: str, host: str) -> _CachedRobots:
        url = f"{scheme}://{host}/robots.txt"
        try:
            resp = await self.client.get(
                url,
                headers={"User-Agent": self.user_agent},
                timeout=10,
                follow_redirects=True,
                extensions={"force_cache": False},
            )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            log.warning("robots_fetch_failed", url=url, error=str(exc))
            return _CachedRobots(parser=None, fetched_at=time.time())

        if resp.status_code >= 400:
            # treat 4xx as "no robots.txt = everything allowed" (RFC 9309)
            return _CachedRobots(parser=None, fetched_at=time.time())

        try:
            parser = Protego.parse(resp.text)
        except Exception as exc:
            log.warning("robots_parse_failed", url=url, error=str(exc))
            return _CachedRobots(parser=None, fetched_at=time.time())

        delay = None
        try:
            delay = parser.crawl_delay(self.user_agent)
        except Exception:
            pass

        return _CachedRobots(parser=parser, fetched_at=time.time(), crawl_delay=delay)

    async def allowed(self, url: str) -> bool:
        if not self.config.robots.respect:
            return True

        parsed = urlparse(url)
        host = parsed.hostname or ""
        scheme = parsed.scheme or "https"
        key = f"{scheme}://{host}"

        cached = self._cache.get(key)
        if cached and (time.time() - cached.fetched_at) < self.config.robots.cache_ttl_seconds:
            pass
        else:
            cached = await self._fetch(scheme, host)
            self._cache[key] = cached

        if cached.parser is None:
            return True
        try:
            return cached.parser.can_fetch(url, self.user_agent)
        except Exception:
            return True

    def crawl_delay(self, url: str) -> Optional[float]:
        parsed = urlparse(url)
        key = f"{parsed.scheme or 'https'}://{parsed.hostname or ''}"
        cached = self._cache.get(key)
        return cached.crawl_delay if cached else None
