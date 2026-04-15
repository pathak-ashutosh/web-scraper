"""Link extraction from HTML for crawling. Uses lxml (already pulled in by trafilatura)."""

from __future__ import annotations

from urllib.parse import urldefrag, urljoin, urlparse

from lxml import html as lxml_html

from scraper.core.urls import canonicalize_url, registered_domain

_SKIP_SCHEMES = {"javascript", "mailto", "tel", "ftp", "data", "sms", "magnet"}
_SKIP_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico", ".bmp",
    ".mp3", ".mp4", ".m4a", ".webm", ".mov", ".avi", ".mkv", ".wav",
    ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".eot",
}
_SKIP_PATH_HINTS = ("/login", "/signin", "/signup", "/logout", "/cart", "/checkout")


def _looks_like_junk(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme.lower() in _SKIP_SCHEMES:
        return True
    path = parsed.path.lower()
    for ext in _SKIP_EXTS:
        if path.endswith(ext):
            return True
    for hint in _SKIP_PATH_HINTS:
        if hint in path:
            return True
    return False


def is_pdf_url(url: str) -> bool:
    return urlparse(url).path.lower().endswith(".pdf")


def extract_links(
    raw_html: bytes,
    base_url: str,
    *,
    same_domain_only: bool = True,
    include_pdf: bool = True,
) -> list[str]:
    """Return a deduped list of canonicalised absolute URLs found in *raw_html*.

    Filters out javascript:/mailto: links, image/binary assets, login/cart pages.
    PDF links are kept iff *include_pdf*.
    """
    try:
        tree = lxml_html.fromstring(raw_html)
    except Exception:
        return []

    base_domain = registered_domain(base_url)
    seen: set[str] = set()
    out: list[str] = []

    for el in tree.iter("a"):
        href = el.get("href")
        if not href:
            continue
        href = href.strip()
        if not href or href.startswith("#"):
            continue

        absolute, _ = urldefrag(urljoin(base_url, href))
        if _looks_like_junk(absolute):
            if not (include_pdf and is_pdf_url(absolute)):
                continue

        if same_domain_only and registered_domain(absolute) != base_domain:
            continue

        canonical = canonicalize_url(absolute)
        if canonical in seen:
            continue
        seen.add(canonical)
        out.append(canonical)

    return out
