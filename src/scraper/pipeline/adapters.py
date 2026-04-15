"""Adapters route a URL to the right fetch + extract strategy.

Three adapters cover M2:
    GenericHtmlAdapter — httpx + trafilatura, with optional Playwright fallback for thin pages.
    ArxivAdapter       — arxiv API for metadata, then httpx fetch of the PDF, then pymupdf4llm.
    PdfAdapter         — direct PDF download + pymupdf4llm.

The crawler iterates adapters in order; first `matches()` wins.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional

from scraper.config import Config
from scraper.core.fetcher import FetchResult, Fetcher, FetchSkipped
from scraper.core.links import extract_links, is_pdf_url
from scraper.core.playwright_fallback import PlaywrightFallback
from scraper.extract.arxiv_paper import (
    extract_arxiv_id,
    fetch_arxiv_metadata,
    is_arxiv_url,
)
from scraper.extract.html import ExtractResult, extract_html
from scraper.extract.pdf import extract_pdf
from scraper.logging_setup import get_logger

log = get_logger("adapters")


@dataclass
class ProcessResult:
    fetch_result: FetchResult
    extract_result: ExtractResult
    discovered_links: list[str] = field(default_factory=list)
    used_fallback: Optional[str] = None  # "playwright" if fallback fired
    extras: dict = field(default_factory=dict)  # arbitrary adapter-specific provenance


class Adapter(ABC):
    name: str = ""

    @classmethod
    @abstractmethod
    def matches(cls, url: str) -> bool: ...

    @abstractmethod
    async def process(self, url: str) -> ProcessResult: ...


# ---------------------------------------------------------------------------
# Generic HTML
# ---------------------------------------------------------------------------


class GenericHtmlAdapter(Adapter):
    name = "generic_html"

    def __init__(
        self,
        config: Config,
        fetcher: Fetcher,
        playwright: Optional[PlaywrightFallback] = None,
    ):
        self.config = config
        self.fetcher = fetcher
        self.playwright = playwright

    @classmethod
    def matches(cls, url: str) -> bool:
        return True  # catch-all, must be last in the chain

    async def process(self, url: str) -> ProcessResult:
        fetch_result = await self.fetcher.fetch(url)
        extract_result = extract_html(fetch_result.body, fetch_result.final_url)
        used_fallback = None

        thin = extract_result.raw_text_chars < self.config.extraction.min_chars_for_success
        if (
            thin
            and self.playwright is not None
            and self.config.playwright.enabled
            and self.config.playwright.fallback_on_thin
        ):
            log.info(
                "playwright_fallback_triggered",
                url=fetch_result.canonical_url,
                chars=extract_result.raw_text_chars,
            )
            try:
                pw_result = await self.playwright.fetch(fetch_result.final_url)
                pw_extract = extract_html(pw_result.body, pw_result.final_url)
                if pw_extract.raw_text_chars > extract_result.raw_text_chars:
                    fetch_result = pw_result
                    extract_result = pw_extract
                    used_fallback = "playwright"
            except Exception as exc:
                log.warning(
                    "playwright_fallback_failed",
                    url=fetch_result.canonical_url,
                    error=str(exc),
                )

        links = extract_links(
            fetch_result.body,
            fetch_result.final_url,
            same_domain_only=self.config.crawl.same_domain_only,
            include_pdf=self.config.crawl.follow_pdf_links,
        )

        return ProcessResult(
            fetch_result=fetch_result,
            extract_result=extract_result,
            discovered_links=links,
            used_fallback=used_fallback,
        )


# ---------------------------------------------------------------------------
# arxiv
# ---------------------------------------------------------------------------


class ArxivAdapter(Adapter):
    name = "arxiv"

    def __init__(self, config: Config, fetcher: Fetcher):
        self.config = config
        self.fetcher = fetcher

    @classmethod
    def matches(cls, url: str) -> bool:
        return is_arxiv_url(url)

    async def process(self, url: str) -> ProcessResult:
        arxiv_id = extract_arxiv_id(url)
        if arxiv_id is None:
            raise ValueError(f"could not extract arxiv id from {url}")

        # API call (sync, runs in thread). Rate limit applied by routing through arxiv.org domain.
        async with self.fetcher.rate_limiter.acquire("arxiv.org"):
            meta = await fetch_arxiv_metadata(arxiv_id)

        # Fetch the PDF through the normal fetcher (gets cache + retries + ratelimit)
        pdf_fetch = await self.fetcher.fetch(meta.pdf_url)
        pdf_extract = extract_pdf(pdf_fetch.body, source_url=meta.abs_url)

        # Prefer arxiv API metadata over PDF metadata (it's more reliable + structured)
        merged = ExtractResult(
            markdown=pdf_extract.markdown,
            title=meta.title or pdf_extract.title,
            author=", ".join(meta.authors) if meta.authors else pdf_extract.author,
            date=meta.published or pdf_extract.date,
            sitename="arxiv.org",
            description=meta.abstract or pdf_extract.description,
            language=pdf_extract.language,
            categories=meta.categories or pdf_extract.categories,
            tags=pdf_extract.tags,
            fingerprint=pdf_extract.fingerprint,
            raw_text_chars=pdf_extract.raw_text_chars,
        )

        return ProcessResult(
            fetch_result=pdf_fetch,
            extract_result=merged,
            discovered_links=[],
            extras={
                "arxiv_id": meta.arxiv_id,
                "abs_url": meta.abs_url,
                "pdf_url": meta.pdf_url,
                "doi": meta.doi,
                "journal_ref": meta.journal_ref,
                "primary_category": meta.primary_category,
                "categories": meta.categories,
                "comment": meta.comment,
                "abstract": meta.abstract,
                "authors": meta.authors,
            },
        )


# ---------------------------------------------------------------------------
# Plain PDF (non-arxiv)
# ---------------------------------------------------------------------------


class PdfAdapter(Adapter):
    name = "pdf"

    def __init__(self, config: Config, fetcher: Fetcher):
        self.config = config
        self.fetcher = fetcher

    @classmethod
    def matches(cls, url: str) -> bool:
        return is_pdf_url(url)

    async def process(self, url: str) -> ProcessResult:
        fetch_result = await self.fetcher.fetch(url)
        extract_result = extract_pdf(fetch_result.body, source_url=fetch_result.final_url)
        return ProcessResult(
            fetch_result=fetch_result,
            extract_result=extract_result,
            discovered_links=[],
        )


# ---------------------------------------------------------------------------
# routing
# ---------------------------------------------------------------------------


def build_adapter_chain(
    config: Config,
    fetcher: Fetcher,
    playwright: Optional[PlaywrightFallback],
) -> list[Adapter]:
    """Order matters — first match wins. Specific adapters before the catch-all."""
    return [
        ArxivAdapter(config, fetcher),
        PdfAdapter(config, fetcher),
        GenericHtmlAdapter(config, fetcher, playwright),
    ]


def pick_adapter(adapters: list[Adapter], url: str) -> Adapter:
    for a in adapters:
        if a.matches(url):
            return a
    raise RuntimeError(f"no adapter matched {url}")  # should never happen — generic is catch-all


# re-export for cli / crawler
__all__ = [
    "Adapter",
    "ProcessResult",
    "GenericHtmlAdapter",
    "ArxivAdapter",
    "PdfAdapter",
    "build_adapter_chain",
    "pick_adapter",
    "FetchSkipped",
]
