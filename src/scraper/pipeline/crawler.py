"""Async crawl orchestrator. Workers pull from an asyncio.Queue; the queue is
fed by seed URLs and topped up with discovered links until depth/max-pages exhausted.

Dead-letter, dedup, and per-page state transitions all live here so the CLI stays thin.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import httpx

from scraper.config import Config
from scraper.core.fetcher import Fetcher, FetchSkipped
from scraper.core.urls import canonicalize_url
from scraper.logging_setup import get_logger
from scraper.pipeline.adapters import Adapter, ProcessResult, pick_adapter
from scraper.storage.db import session
from scraper.storage.models import FetchError, Page
from scraper.storage.snapshots import write_snapshot

log = get_logger("crawler")


@dataclass
class CrawlStats:
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: Optional[datetime] = None
    seeds: int = 0
    enqueued: int = 0
    processed: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped_existing: int = 0
    skipped_blocklist: int = 0
    skipped_robots: int = 0
    skipped_circuit: int = 0
    used_playwright: int = 0


@dataclass
class _QueueItem:
    url: str
    depth_remaining: int


class Crawler:
    def __init__(
        self,
        config: Config,
        fetcher: Fetcher,
        adapters: list[Adapter],
        job_id: int,
        *,
        max_pages: int,
        existing_skip: set[str] | None = None,
        existing_refresh: set[str] | None = None,
    ):
        self.config = config
        self.fetcher = fetcher
        self.adapters = adapters
        self.job_id = job_id
        self.max_pages = max_pages

        # in-memory dedup of canonical URLs we've already enqueued in this run
        self._seen: set[str] = set()
        self._existing_skip = existing_skip or set()
        self._existing_refresh = existing_refresh or set()

        self._queue: asyncio.Queue[_QueueItem] = asyncio.Queue()
        self.stats = CrawlStats()

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    async def run(self, seeds: list[str], depth: int) -> CrawlStats:
        self.stats.seeds = len(seeds)
        for s in seeds:
            await self._enqueue(s, depth)

        worker_count = max(1, self.config.crawl.worker_count)
        workers = [
            asyncio.create_task(self._worker(i), name=f"crawl-worker-{i}")
            for i in range(worker_count)
        ]

        try:
            await self._queue.join()
        finally:
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            self.stats.finished_at = datetime.now(timezone.utc)

        return self.stats

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    async def _enqueue(self, url: str, depth_remaining: int) -> None:
        canonical = canonicalize_url(url)
        if canonical in self._seen:
            return
        if self.stats.enqueued >= self.max_pages:
            return
        if canonical in self._existing_skip:
            self.stats.skipped_existing += 1
            self._seen.add(canonical)
            return
        self._seen.add(canonical)
        self.stats.enqueued += 1
        await self._queue.put(_QueueItem(url=canonical, depth_remaining=depth_remaining))

    async def _worker(self, worker_id: int) -> None:
        log_w = log.bind(worker=worker_id)
        while True:
            try:
                item = await self._queue.get()
            except asyncio.CancelledError:
                break
            try:
                await self._process_item(item, log_w)
            finally:
                self._queue.task_done()

    async def _process_item(self, item: _QueueItem, log_w) -> None:
        url = item.url
        adapter = pick_adapter(self.adapters, url)
        log_ctx = log_w.bind(url=url, adapter=adapter.name, depth_left=item.depth_remaining)
        log_ctx.info("processing")

        try:
            result = await adapter.process(url)
        except FetchSkipped as exc:
            log_ctx.info("skipped", reason=exc.reason)
            self._tally_skip(exc.reason)
            await self._record_error(url, exc.reason, str(exc))
            return
        except httpx.HTTPStatusError as exc:
            cls = "http_4xx" if 400 <= exc.response.status_code < 500 else "http_5xx"
            log_ctx.warning("http_error", status=exc.response.status_code)
            self.stats.failed += 1
            await self._record_error(url, cls, str(exc))
            return
        except httpx.TimeoutException as exc:
            log_ctx.warning("timeout", error=str(exc))
            self.stats.failed += 1
            await self._record_error(url, "timeout", str(exc))
            return
        except (httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            log_ctx.warning("connection_error", error=str(exc))
            self.stats.failed += 1
            await self._record_error(url, "connection", str(exc))
            return
        except Exception as exc:
            log_ctx.error("unexpected_error", error=str(exc), exc_info=True)
            self.stats.failed += 1
            await self._record_error(url, "other", str(exc))
            return

        self.stats.processed += 1
        if result.used_fallback == "playwright":
            self.stats.used_playwright += 1

        snapshot_path = self._write_snapshot(result)
        await self._upsert_page(url, result, snapshot_path)
        self.stats.succeeded += 1

        if item.depth_remaining > 0 and result.discovered_links:
            for link in result.discovered_links:
                if self.stats.enqueued >= self.max_pages:
                    break
                await self._enqueue(link, item.depth_remaining - 1)

    def _tally_skip(self, reason: str) -> None:
        if reason == "blocklist":
            self.stats.skipped_blocklist += 1
        elif reason == "robots_block":
            self.stats.skipped_robots += 1
        elif reason == "circuit_open":
            self.stats.skipped_circuit += 1

    def _write_snapshot(self, result: ProcessResult) -> str:
        fr = result.fetch_result
        er = result.extract_result
        path = write_snapshot(
            self.config,
            domain=fr.domain,
            url_hash=fr.url_hash,
            raw_body=fr.body,
            headers=fr.headers,
            redirect_chain=fr.redirect_chain,
            fetch_meta={
                "requested_url": fr.requested_url,
                "canonical_url": fr.canonical_url,
                "final_url": fr.final_url,
                "status_code": fr.status_code,
                "content_type": fr.content_type,
                "content_hash": fr.content_hash,
                "fetched_at": fr.fetched_at,
                "from_cache": fr.from_cache,
                "elapsed_ms": fr.elapsed_ms,
                "attempts": fr.attempts,
                "fetcher": fr.extra.get("fetcher", "httpx"),
                "user_agent": self.config.user_agent.render(),
                "used_fallback": result.used_fallback,
            },
            extract_meta={
                "title": er.title,
                "author": er.author,
                "date": er.date,
                "sitename": er.sitename,
                "description": er.description,
                "language": er.language,
                "categories": er.categories,
                "tags": er.tags,
                "fingerprint": er.fingerprint,
                "markdown_chars": len(er.markdown),
                **({"adapter_extras": result.extras} if result.extras else {}),
            },
            markdown=er.markdown,
        )
        return str(path)

    async def _upsert_page(self, requested_url: str, result: ProcessResult, snapshot_path: str) -> None:
        fr = result.fetch_result
        er = result.extract_result
        from sqlmodel import select

        async with session(self.config) as sess:
            db_result = await sess.execute(
                select(Page).where(Page.canonical_url == fr.canonical_url)
            )
            page = db_result.scalar_one_or_none()
            if page is None:
                page = Page(
                    job_id=self.job_id,
                    requested_url=requested_url,
                    canonical_url=fr.canonical_url,
                    url_hash=fr.url_hash,
                    domain=fr.domain,
                )
                sess.add(page)

            page.final_url = fr.final_url
            page.status = "extracted"
            page.http_status = fr.status_code
            page.content_type = fr.content_type
            page.content_hash = fr.content_hash
            page.fetched_at = fr.fetched_at
            page.from_cache = fr.from_cache
            page.elapsed_ms = fr.elapsed_ms
            page.title = er.title
            page.author = er.author
            page.pub_date = er.date
            page.sitename = er.sitename
            page.description = er.description
            page.language = er.language
            page.markdown_chars = len(er.markdown)
            page.snapshot_path = snapshot_path
            page.updated_at = datetime.now(timezone.utc)

    async def _record_error(self, url: str, error_class: str, message: str) -> None:
        async with session(self.config) as sess:
            sess.add(
                FetchError(
                    job_id=self.job_id,
                    url=url,
                    error_class=error_class,
                    message=message,
                )
            )
