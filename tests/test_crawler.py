"""Crawler tests: end-to-end with a stub adapter so we don't depend on httpx mocks."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import select

from scraper.core.fetcher import FetchResult, FetchSkipped
from scraper.extract.html import ExtractResult
from scraper.pipeline.adapters import Adapter, ProcessResult
from scraper.pipeline.crawler import Crawler
from scraper.storage.db import session
from scraper.storage.models import FetchError, Page
from tests.conftest import make_job


def _stub_fetch_result(url: str, body: bytes = b"<html></html>") -> FetchResult:
    return FetchResult(
        requested_url=url,
        canonical_url=url,
        final_url=url,
        url_hash="aaaa1111aaaa1111",
        domain="stub.test",
        status_code=200,
        headers={},
        body=body,
        content_type="text/html",
        content_hash="c" * 64,
        fetched_at=datetime.now(timezone.utc),
        from_cache=False,
        redirect_chain=[],
        elapsed_ms=1,
        attempts=1,
    )


def _stub_extract(text: str = "hello world") -> ExtractResult:
    return ExtractResult(
        markdown=text,
        title="Stub",
        author=None,
        date=None,
        sitename=None,
        description=None,
        language="en",
        categories=[],
        tags=[],
        fingerprint=None,
        raw_text_chars=len(text),
    )


class StubOk(Adapter):
    name = "stub_ok"

    @classmethod
    def matches(cls, url: str) -> bool:
        return True

    async def process(self, url: str) -> ProcessResult:
        return ProcessResult(
            fetch_result=_stub_fetch_result(url),
            extract_result=_stub_extract(),
            discovered_links=[],
        )


class StubSkip(Adapter):
    name = "stub_skip"
    reason = "blocklist"

    @classmethod
    def matches(cls, url: str) -> bool:
        return True

    async def process(self, url: str) -> ProcessResult:
        raise FetchSkipped(self.reason, "test skip")


class StubBoom(Adapter):
    name = "stub_boom"

    @classmethod
    def matches(cls, url: str) -> bool:
        return True

    async def process(self, url: str) -> ProcessResult:
        raise RuntimeError("kaboom")


@pytest.mark.asyncio
class TestCrawler:
    async def test_succeeds_and_writes_page(self, initdb):
        job = await make_job(initdb)
        crawler = Crawler(initdb, fetcher=None, adapters=[StubOk()], job_id=job.id, max_pages=5)  # type: ignore[arg-type]
        stats = await crawler.run(["https://stub.test/a"], depth=0)

        assert stats.succeeded == 1
        assert stats.failed == 0
        async with session(initdb) as sess:
            pages = (await sess.execute(select(Page))).scalars().all()
        assert len(pages) == 1
        assert pages[0].canonical_url == "https://stub.test/a"
        assert pages[0].status == "extracted"

    async def test_skip_records_error_and_tally(self, initdb):
        job = await make_job(initdb)
        crawler = Crawler(initdb, fetcher=None, adapters=[StubSkip()], job_id=job.id, max_pages=5)  # type: ignore[arg-type]
        stats = await crawler.run(["https://stub.test/blocked"], depth=0)

        assert stats.succeeded == 0
        assert stats.skipped_blocklist == 1
        async with session(initdb) as sess:
            errs = (await sess.execute(select(FetchError))).scalars().all()
        assert len(errs) == 1
        assert errs[0].error_class == "blocklist"

    async def test_unexpected_exception_recorded(self, initdb):
        job = await make_job(initdb)
        crawler = Crawler(initdb, fetcher=None, adapters=[StubBoom()], job_id=job.id, max_pages=5)  # type: ignore[arg-type]
        stats = await crawler.run(["https://stub.test/oops"], depth=0)

        assert stats.failed == 1
        async with session(initdb) as sess:
            errs = (await sess.execute(select(FetchError))).scalars().all()
        assert errs[0].error_class == "other"

    async def test_existing_skip_set_honoured(self, initdb):
        job = await make_job(initdb)
        crawler = Crawler(
            initdb,
            fetcher=None,  # type: ignore[arg-type]
            adapters=[StubOk()],
            job_id=job.id,
            max_pages=5,
            existing_skip={"https://stub.test/already"},
        )
        stats = await crawler.run(["https://stub.test/already"], depth=0)
        assert stats.enqueued == 0
        assert stats.skipped_existing == 1

    async def test_max_pages_caps_enqueue(self, initdb):
        job = await make_job(initdb)
        seeds = [f"https://stub.test/{i}" for i in range(20)]
        crawler = Crawler(initdb, fetcher=None, adapters=[StubOk()], job_id=job.id, max_pages=5)  # type: ignore[arg-type]
        stats = await crawler.run(seeds, depth=0)
        assert stats.enqueued == 5
        assert stats.processed == 5

    async def test_in_memory_dedup_within_run(self, initdb):
        job = await make_job(initdb)
        # two seeds with the same canonical URL → only one enqueue
        crawler = Crawler(initdb, fetcher=None, adapters=[StubOk()], job_id=job.id, max_pages=5)  # type: ignore[arg-type]
        stats = await crawler.run(
            ["https://stub.test/dup", "https://stub.test/dup"],
            depth=0,
        )
        assert stats.enqueued == 1
        assert stats.processed == 1
