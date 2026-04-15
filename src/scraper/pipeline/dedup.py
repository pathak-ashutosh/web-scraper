"""Dedup helpers. We dedupe twice — in-memory during a single crawl run, and against
the database to honour 'skip if already scraped'."""

from __future__ import annotations

from typing import Iterable

from sqlmodel import select

from scraper.config import Config
from scraper.core.urls import canonicalize_url
from scraper.storage.db import session
from scraper.storage.models import Page


async def existing_canonical_urls(cfg: Config, urls: Iterable[str]) -> set[str]:
    """Return the subset of *urls* (canonicalised) that are already in the pages table."""
    canonical_set = {canonicalize_url(u) for u in urls}
    if not canonical_set:
        return set()
    async with session(cfg) as sess:
        result = await sess.execute(
            select(Page.canonical_url).where(Page.canonical_url.in_(canonical_set))  # type: ignore[attr-defined]
        )
        return {row[0] for row in result.all()}
