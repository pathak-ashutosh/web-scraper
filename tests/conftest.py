"""Shared fixtures: isolated config + DB per test, plus a couple of factories.

We never touch the real `data/`, `scraper.db`, or `.cache/http` directories — every
test gets its own tmp project root via the `cfg` fixture.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import pytest

import scraper.config as scfg
from scraper.config import (
    BlocklistConfig,
    CircuitBreakerConfig,
    Config,
    CrawlConfig,
    ExtractionConfig,
    FetchConfig,
    PlaywrightConfig,
    RateLimitConfig,
    RobotsConfig,
    StorageConfig,
    UserAgentConfig,
)
from scraper.storage import db as db_mod
from scraper.storage.db import init_db, session
from scraper.storage.models import FetchError, Job, Page


def _build_config(root: Path) -> Config:
    cfg = Config(
        user_agent=UserAgentConfig(
            product="scraper-test", version="0.0", contact_url="https://example.com"
        ),
        fetch=FetchConfig(
            timeout_seconds=2.0,
            max_retries=2,
            retry_min_wait=0.0,
            retry_max_wait=0.01,  # keep retry waits tiny so tests are fast
            http2=False,
        ),
        rate_limit=RateLimitConfig(
            default_max_requests=100,
            default_per_seconds=0.01,
            global_concurrency=4,
        ),
        robots=RobotsConfig(respect=False),  # default off; flip per-test
        circuit_breaker=CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=1),
        storage=StorageConfig(
            db_path="scraper.db",
            data_dir="data",
            exports_dir="exports",
            http_cache_dir=".cache/http",
            logs_dir="logs",
        ),
        extraction=ExtractionConfig(min_chars_for_success=200),
        crawl=CrawlConfig(default_depth=0, default_max_pages=10, worker_count=2),
        playwright=PlaywrightConfig(enabled=False),
        blocklist=BlocklistConfig(file="config/blocklist.txt"),
    )
    cfg.project_root = root
    return cfg


@pytest.fixture
def cfg(tmp_path: Path) -> Iterator[Config]:
    """Tmp-project Config + reset DB engine between tests."""
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "blocklist.txt").write_text("# empty\n", encoding="utf-8")
    config = _build_config(tmp_path)

    # reset module-level engine so DBs don't leak between tests
    db_mod._engine = None
    db_mod._session_maker = None
    # also bust any lru_cache on load_config (some code paths read it)
    scfg.load_config.cache_clear()

    yield config

    db_mod._engine = None
    db_mod._session_maker = None


@pytest.fixture
async def initdb(cfg: Config) -> Config:
    await init_db(cfg)
    return cfg


# ---------------------------------------------------------------------------
# data factories
# ---------------------------------------------------------------------------


async def make_job(cfg: Config, name: str = "test-job") -> Job:
    async with session(cfg) as sess:
        job = Job(name=name, status="completed")
        sess.add(job)
        await sess.flush()
        await sess.refresh(job)
        return job


async def make_page(
    cfg: Config,
    *,
    job_id: int,
    url: str = "https://example.com/post",
    title: str | None = "Hello",
    author: str | None = None,
    pub_date: str | None = None,
    domain: str = "example.com",
    snapshot_path: str | None = None,
    curated: str = "untouched",
    sitename: str | None = None,
    description: str | None = None,
) -> Page:
    async with session(cfg) as sess:
        page = Page(
            job_id=job_id,
            requested_url=url,
            canonical_url=url,
            url_hash="abcd1234abcd1234",
            domain=domain,
            status="extracted",
            http_status=200,
            content_type="text/html",
            content_hash="x" * 64,
            fetched_at=datetime.now(timezone.utc),
            from_cache=False,
            elapsed_ms=42,
            title=title,
            author=author,
            pub_date=pub_date,
            sitename=sitename,
            description=description,
            language="en",
            markdown_chars=0,
            snapshot_path=snapshot_path,
            curated=curated,
        )
        sess.add(page)
        await sess.flush()
        await sess.refresh(page)
        return page


async def make_error(cfg: Config, *, job_id: int, url: str, error_class: str) -> FetchError:
    async with session(cfg) as sess:
        err = FetchError(job_id=job_id, url=url, error_class=error_class, message="boom")
        sess.add(err)
        await sess.flush()
        await sess.refresh(err)
        return err


def write_snapshot_md(cfg: Config, *, domain: str, url_hash: str, markdown: str) -> Path:
    snap = cfg.data_dir() / domain / url_hash
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "raw.html").write_bytes(b"<html></html>")
    (snap / "content.md").write_text(markdown, encoding="utf-8")
    return snap
