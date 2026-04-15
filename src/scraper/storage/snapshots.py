"""Filesystem snapshot layout — the citation-reproducibility backbone.

For each fetched URL we write a self-contained directory:
    data/<reg_domain>/<urlhash>/
        raw.html        # original bytes, untouched
        headers.json    # response headers + redirect chain
        content.md      # trafilatura markdown extraction
        metadata.json   # provenance + extracted metadata combined

You can always re-extract from raw.html if extraction logic improves.
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from scraper.config import Config


def _serialise(obj: Any) -> Any:
    if is_dataclass(obj):
        return {k: _serialise(v) for k, v in asdict(obj).items()}
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _serialise(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_serialise(v) for v in obj]
    return obj


def page_dir(config: Config, domain: str, url_hash: str) -> Path:
    return config.data_dir() / domain / url_hash


def _raw_filename(content_type: str | None) -> str:
    ct = (content_type or "").lower()
    if "pdf" in ct:
        return "raw.pdf"
    if "json" in ct:
        return "raw.json"
    if "xml" in ct:
        return "raw.xml"
    return "raw.html"


def write_snapshot(
    config: Config,
    *,
    domain: str,
    url_hash: str,
    raw_body: bytes,
    headers: dict[str, str],
    redirect_chain: list[str],
    fetch_meta: dict[str, Any],
    extract_meta: dict[str, Any],
    markdown: str,
) -> Path:
    target = page_dir(config, domain, url_hash)
    target.mkdir(parents=True, exist_ok=True)

    raw_name = _raw_filename(fetch_meta.get("content_type"))
    (target / raw_name).write_bytes(raw_body)
    (target / "content.md").write_text(markdown, encoding="utf-8")
    (target / "headers.json").write_text(
        json.dumps(
            {"headers": dict(headers), "redirect_chain": redirect_chain},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (target / "metadata.json").write_text(
        json.dumps(
            {"fetch": _serialise(fetch_meta), "extract": _serialise(extract_meta)},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return target
