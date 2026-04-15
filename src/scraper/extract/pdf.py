"""PDF -> markdown extraction via pymupdf4llm. Designed for academic papers / arxiv."""

from __future__ import annotations

import io
import tempfile
from pathlib import Path
from typing import Optional

import pymupdf
import pymupdf4llm

from scraper.extract.html import ExtractResult
from scraper.logging_setup import get_logger

log = get_logger("extract.pdf")


def _read_pdf_metadata(pdf_bytes: bytes) -> dict:
    try:
        with pymupdf.open(stream=io.BytesIO(pdf_bytes), filetype="pdf") as doc:
            meta = doc.metadata or {}
            return {
                "title": meta.get("title") or None,
                "author": meta.get("author") or None,
                "subject": meta.get("subject") or None,
                "keywords": meta.get("keywords") or None,
                "creation_date": meta.get("creationDate") or None,
                "page_count": doc.page_count,
            }
    except Exception as exc:
        log.warning("pdf_metadata_failed", error=str(exc))
        return {}


def extract_pdf(pdf_bytes: bytes, source_url: Optional[str] = None) -> ExtractResult:
    """Convert a PDF to markdown + lift built-in metadata."""
    # pymupdf4llm wants a path or a Document. Easiest: temp file (cheap, deletes on close).
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=True) as tmp:
        tmp.write(pdf_bytes)
        tmp.flush()
        try:
            markdown = pymupdf4llm.to_markdown(tmp.name)
        except Exception as exc:
            log.error("pdf_extract_failed", url=source_url, error=str(exc))
            markdown = ""

    meta = _read_pdf_metadata(pdf_bytes)
    keywords = meta.get("keywords") or ""
    tags = [k.strip() for k in keywords.split(",") if k.strip()] if keywords else []

    return ExtractResult(
        markdown=markdown or "",
        title=meta.get("title"),
        author=meta.get("author"),
        date=meta.get("creation_date"),
        sitename=None,
        description=meta.get("subject"),
        language=None,
        categories=[],
        tags=tags,
        fingerprint=None,
        raw_text_chars=len(markdown or ""),
    )
