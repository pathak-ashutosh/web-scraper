"""Trafilatura wrapper. Returns markdown + provenance-grade metadata in one call.

Trafilatura is purpose-built for extracting clean main-content from arbitrary HTML
across diverse sites — exactly what we need for "broad set of unknown sources".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import trafilatura
from trafilatura.metadata import extract_metadata

from scraper.logging_setup import get_logger

log = get_logger("extract.html")


@dataclass
class ExtractResult:
    markdown: str
    title: Optional[str] = None
    author: Optional[str] = None
    date: Optional[str] = None
    sitename: Optional[str] = None
    description: Optional[str] = None
    language: Optional[str] = None
    categories: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    fingerprint: Optional[str] = None
    raw_text_chars: int = 0

    @property
    def is_thin(self) -> bool:
        return self.raw_text_chars < 200


def _safe_attr(obj: Any, name: str, default: Any = None) -> Any:
    val = getattr(obj, name, default)
    return val if val is not None else default


def _safe_list(obj: Any, name: str) -> list[str]:
    val = getattr(obj, name, None)
    if not val:
        return []
    if isinstance(val, str):
        return [val]
    try:
        return [str(x) for x in val]
    except TypeError:
        return [str(val)]


def extract_html(raw_body: bytes, url: str) -> ExtractResult:
    """Extract clean markdown + metadata from raw HTML bytes."""
    try:
        html_text = raw_body.decode("utf-8", errors="replace")
    except Exception:
        html_text = raw_body.decode("latin-1", errors="replace")

    markdown = (
        trafilatura.extract(
            html_text,
            output_format="markdown",
            include_links=True,
            include_images=True,
            include_tables=True,
            include_formatting=True,
            url=url,
            favor_recall=True,
            with_metadata=False,
        )
        or ""
    )

    meta_obj = None
    try:
        meta_obj = extract_metadata(html_text, default_url=url)
    except Exception as exc:
        log.warning("metadata_extract_failed", url=url, error=str(exc))

    if meta_obj is None:
        return ExtractResult(markdown=markdown, raw_text_chars=len(markdown))

    return ExtractResult(
        markdown=markdown,
        title=_safe_attr(meta_obj, "title"),
        author=_safe_attr(meta_obj, "author"),
        date=_safe_attr(meta_obj, "date"),
        sitename=_safe_attr(meta_obj, "sitename") or _safe_attr(meta_obj, "hostname"),
        description=_safe_attr(meta_obj, "description"),
        language=_safe_attr(meta_obj, "language"),
        categories=_safe_list(meta_obj, "categories"),
        tags=_safe_list(meta_obj, "tags"),
        fingerprint=_safe_attr(meta_obj, "fingerprint"),
        raw_text_chars=len(markdown),
    )
