"""URL canonicalisation, hashing, registered-domain extraction, blocklist matching."""

from __future__ import annotations

import hashlib
import warnings
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

import tldextract
from courlan import clean_url

_extractor = tldextract.TLDExtract(suffix_list_urls=())  # offline only — no PSL fetch


def canonicalize_url(url: str) -> str:
    """Return a normalised form of *url* for dedup + storage.

    Strips fragments, drops common tracking params, lowercases scheme/host.
    Falls back to a minimal lowercasing if courlan returns nothing.
    """
    cleaned = clean_url(url)
    if cleaned:
        # courlan keeps the fragment; strip it ourselves since fragments
        # are client-side anchors and don't change the fetched resource.
        return cleaned.split("#", 1)[0]
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    scheme = (parsed.scheme or "https").lower()
    path = parsed.path or "/"
    return f"{scheme}://{host}{path}"


def url_hash(canonical: str, length: int = 16) -> str:
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:length]


def registered_domain(url: str) -> str:
    ext = _extractor(url)
    # tldextract 5.2 renamed `registered_domain` → `top_domain_under_public_suffix`;
    # fall back to the old name on older versions, suppressing the deprecation noise.
    name = getattr(ext, "top_domain_under_public_suffix", None)
    if not name:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            name = getattr(ext, "registered_domain", None)
    if name:
        return name
    return (urlparse(url).hostname or "").lower()


@lru_cache(maxsize=1)
def _load_blocklist(path_str: str) -> frozenset[str]:
    path = Path(path_str)
    if not path.exists():
        return frozenset()
    entries: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip().lower()
        if line:
            entries.add(line)
    return frozenset(entries)


def is_blocked(url: str, blocklist_path: Path) -> bool:
    blocked = _load_blocklist(str(blocklist_path))
    if not blocked:
        return False
    domain = registered_domain(url)
    return domain in blocked


def content_hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()
