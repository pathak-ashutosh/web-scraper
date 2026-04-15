"""arxiv API helper. Uses the official `arxiv` python client (sync) wrapped in to_thread.

We bypass the lib's built-in 3s delay because our DomainRateLimiter already enforces it
for arxiv.org. Calling `arxiv.Client(delay_seconds=0)` lets us own the throttling.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Optional

import arxiv

from scraper.logging_setup import get_logger

log = get_logger("extract.arxiv")

# Match formats:
#   /abs/2401.12345        new style
#   /abs/2401.12345v2      with version
#   /abs/cs/0301012        old style w/ category
#   /pdf/2401.12345.pdf
#   /pdf/2401.12345v2
_ARXIV_ID_RE = re.compile(
    r"/(?:abs|pdf|html)/(?P<id>(?:[a-z\-]+/)?\d{4,7}\.\d{4,5}(?:v\d+)?|(?:[a-z\-]+/)?\d{7})",
    re.IGNORECASE,
)


def is_arxiv_url(url: str) -> bool:
    return "arxiv.org" in url.lower() and bool(_ARXIV_ID_RE.search(url))


def extract_arxiv_id(url: str) -> Optional[str]:
    m = _ARXIV_ID_RE.search(url)
    if not m:
        return None
    paper_id = m.group("id")
    # strip trailing version (we'll fetch the latest); arxiv API normalises this
    return paper_id


@dataclass
class ArxivMetadata:
    arxiv_id: str
    title: str
    authors: list[str]
    abstract: str
    categories: list[str]
    primary_category: Optional[str]
    published: Optional[str]    # ISO date
    updated: Optional[str]      # ISO date
    pdf_url: str
    abs_url: str
    doi: Optional[str]
    journal_ref: Optional[str]
    comment: Optional[str]


def _fetch_metadata_sync(arxiv_id: str) -> ArxivMetadata:
    client = arxiv.Client(page_size=1, delay_seconds=0, num_retries=2)
    search = arxiv.Search(id_list=[arxiv_id])
    try:
        paper = next(client.results(search))
    except StopIteration as exc:
        raise LookupError(f"arxiv id {arxiv_id} not found") from exc

    return ArxivMetadata(
        arxiv_id=paper.entry_id.rsplit("/", 1)[-1],
        title=(paper.title or "").strip(),
        authors=[a.name for a in paper.authors],
        abstract=(paper.summary or "").strip(),
        categories=list(paper.categories),
        primary_category=paper.primary_category,
        published=paper.published.isoformat() if paper.published else None,
        updated=paper.updated.isoformat() if paper.updated else None,
        pdf_url=paper.pdf_url,
        abs_url=paper.entry_id,
        doi=paper.doi,
        journal_ref=paper.journal_ref,
        comment=paper.comment,
    )


async def fetch_arxiv_metadata(arxiv_id: str) -> ArxivMetadata:
    """Async wrapper over the sync arxiv client."""
    log.info("arxiv_api_query", arxiv_id=arxiv_id)
    return await asyncio.to_thread(_fetch_metadata_sync, arxiv_id)
