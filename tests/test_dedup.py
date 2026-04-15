"""Tests for the dedup helper."""

from __future__ import annotations

import pytest

from scraper.pipeline.dedup import existing_canonical_urls
from tests.conftest import make_job, make_page


@pytest.mark.asyncio
class TestExistingCanonicalUrls:
    async def test_empty_input(self, initdb):
        assert await existing_canonical_urls(initdb, []) == set()

    async def test_returns_only_known(self, initdb):
        job = await make_job(initdb)
        await make_page(initdb, job_id=job.id, url="https://a.test/1")
        await make_page(initdb, job_id=job.id, url="https://b.test/2")

        seen = await existing_canonical_urls(
            initdb,
            ["https://a.test/1", "https://b.test/2", "https://c.test/3"],
        )
        assert seen == {"https://a.test/1", "https://b.test/2"}

    async def test_canonicalises_input(self, initdb):
        job = await make_job(initdb)
        await make_page(initdb, job_id=job.id, url="https://a.test/x")
        # canonicalize_url drops fragments — the helper should still match
        seen = await existing_canonical_urls(initdb, ["https://a.test/x#section"])
        assert "https://a.test/x" in seen
