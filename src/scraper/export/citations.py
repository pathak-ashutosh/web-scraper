"""Citation generators: BibTeX, CSL-JSON, and Hugo TOML frontmatter.

Pure functions over a `CitationItem` dataclass — no DB dependency, so they're
easy to unit-test and easy to reuse from anywhere (CLI export, dashboard, etc.).
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Optional

from scraper.storage.models import Page

# ---------------------------------------------------------------------------
# data shape
# ---------------------------------------------------------------------------


@dataclass
class CitationItem:
    """A single citeable artefact derived from a Page row."""

    key: str  # bibtex citation key, also used as filename slug
    title: str
    authors: list[str]  # parsed list, may be empty
    year: Optional[int]
    iso_date: Optional[str]  # YYYY-MM-DD if parseable
    url: str
    sitename: Optional[str] = None
    publisher: Optional[str] = None
    accessed: Optional[str] = None  # YYYY-MM-DD
    language: Optional[str] = None
    description: Optional[str] = None
    extras: dict[str, str] = field(default_factory=dict)

    @property
    def first_author_lastname(self) -> Optional[str]:
        if not self.authors:
            return None
        return _last_name(self.authors[0])


# ---------------------------------------------------------------------------
# parsing helpers
# ---------------------------------------------------------------------------


_AUTHOR_SPLIT_RE = re.compile(r"\s*(?:,| and |;|&)\s*", re.IGNORECASE)


def parse_authors(raw: Optional[str]) -> list[str]:
    """Split a free-form author string into a list. Heuristic — works for the
    common "First Last, First Last, ..." and "First Last and First Last" forms.
    """
    if not raw:
        return []
    parts = [p.strip() for p in _AUTHOR_SPLIT_RE.split(raw) if p.strip()]
    # drop obvious junk like "et al."
    return [p for p in parts if p.lower() not in {"et al.", "et al", "others"}]


def parse_date(raw: Optional[str]) -> tuple[Optional[int], Optional[str]]:
    """Return (year, YYYY-MM-DD) from a free-form date string.

    Accepts ISO datetimes, plain dates, YYYY-MM, and bare years.
    """
    if not raw:
        return None, None
    s = raw.strip()
    # full ISO-ish datetime
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.year, dt.strftime("%Y-%m-%d")
    except ValueError:
        pass
    # YYYY-MM-DD
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return int(m.group(1)), f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    # YYYY-MM
    m = re.match(r"^(\d{4})-(\d{2})$", s)
    if m:
        return int(m.group(1)), None
    # YYYY
    m = re.match(r"^(\d{4})$", s)
    if m:
        return int(m.group(1)), None
    return None, None


def _last_name(full: str) -> str:
    return full.strip().split()[-1] if full.strip() else ""


def _first_significant_word(title: Optional[str]) -> Optional[str]:
    if not title:
        return None
    stop = {
        "a", "an", "the", "of", "on", "in", "to", "for", "and", "or",
        "with", "without", "from", "by", "is", "are", "be",
    }
    for w in re.findall(r"[A-Za-z]+", title):
        if w.lower() not in stop:
            return w.lower()
    return None


def _slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = value.encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    return value or "item"


def make_citation_key(
    *,
    authors: list[str],
    year: Optional[int],
    title: Optional[str],
    domain: str,
    url_hash: str,
) -> str:
    """Stable, lowercase, BibTeX-safe key.

    Preference order:
      1. <lastname><year><word>     — when we have an author + year + title word
      2. <lastname><year>           — author + year
      3. <domain><year><word>       — no author but we have year + title
      4. <domain>-<urlhash[:8]>     — last resort: stable ID from URL hash
    """
    word = _first_significant_word(title)
    yr = str(year) if year else ""
    domain_clean = _slugify(domain.split(".")[0]) if domain else "src"

    if authors:
        last = _slugify(_last_name(authors[0]))
        if yr and word:
            return f"{last}{yr}{word}"
        if yr:
            return f"{last}{yr}"
        if word:
            return f"{last}{word}"
        return f"{last}-{url_hash[:8]}"
    if yr and word:
        return f"{domain_clean}{yr}{word}"
    if yr:
        return f"{domain_clean}{yr}"
    return f"{domain_clean}-{url_hash[:8]}"


def citation_from_page(page: Page, *, accessed: Optional[str] = None) -> CitationItem:
    authors = parse_authors(page.author)
    year, iso = parse_date(page.pub_date)
    key = make_citation_key(
        authors=authors,
        year=year,
        title=page.title,
        domain=page.domain,
        url_hash=page.url_hash,
    )
    return CitationItem(
        key=key,
        title=page.title or page.canonical_url,
        authors=authors,
        year=year,
        iso_date=iso,
        url=page.final_url or page.canonical_url,
        sitename=page.sitename,
        publisher=page.sitename or page.domain,
        accessed=accessed,
        language=page.language,
        description=page.description,
    )


# ---------------------------------------------------------------------------
# BibTeX
# ---------------------------------------------------------------------------


_BIBTEX_ESCAPE = {
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\~{}",
    "^": r"\^{}",
    "\\": r"\textbackslash{}",
}


def _bibtex_escape(value: str) -> str:
    out: list[str] = []
    for ch in value:
        out.append(_BIBTEX_ESCAPE.get(ch, ch))
    return "".join(out)


def to_bibtex(item: CitationItem) -> str:
    """Return a single @misc BibTeX entry (web sources are usually @misc).

    Fields are tagged `raw=True` when they contain pre-formed LaTeX (e.g. the
    `\\url{...}` macro in `howpublished`) so they bypass the special-char escape.
    """
    # (key, value, raw_latex)
    fields: list[tuple[str, str, bool]] = []
    fields.append(("title", item.title, False))
    if item.authors:
        fields.append(("author", " and ".join(item.authors), False))
    if item.year:
        fields.append(("year", str(item.year), False))
    if item.iso_date:
        fields.append(("date", item.iso_date, False))
    fields.append(("howpublished", f"\\url{{{item.url}}}", True))
    if item.publisher:
        fields.append(("publisher", item.publisher, False))
    fields.append(("url", item.url, False))
    if item.accessed:
        fields.append(("urldate", item.accessed, False))
    if item.language:
        fields.append(("language", item.language, False))
    if item.description:
        fields.append(("note", item.description, False))

    def _render(v: str, raw: bool) -> str:
        return v if raw else _bibtex_escape(v)

    body = ",\n".join(f"  {k} = {{{_render(v, raw)}}}" for k, v, raw in fields)
    return f"@misc{{{item.key},\n{body}\n}}"


def to_bibtex_collection(items: Iterable[CitationItem]) -> str:
    return "\n\n".join(to_bibtex(it) for it in items) + "\n"


# ---------------------------------------------------------------------------
# CSL-JSON  (https://citationstyles.org/)
# ---------------------------------------------------------------------------


def to_csl_dict(item: CitationItem) -> dict:
    out: dict = {
        "id": item.key,
        "type": "webpage",
        "title": item.title,
        "URL": item.url,
    }
    if item.authors:
        out["author"] = [_csl_name(a) for a in item.authors]
    if item.iso_date or item.year:
        out["issued"] = _csl_date(item.iso_date, item.year)
    if item.accessed:
        out["accessed"] = _csl_date(item.accessed, None)
    if item.publisher:
        out["publisher"] = item.publisher
    if item.sitename:
        out["container-title"] = item.sitename
    if item.language:
        out["language"] = item.language
    if item.description:
        out["abstract"] = item.description
    return out


def _csl_name(full: str) -> dict:
    parts = full.strip().split()
    if len(parts) == 1:
        return {"literal": parts[0]}
    return {"family": parts[-1], "given": " ".join(parts[:-1])}


def _csl_date(iso: Optional[str], year: Optional[int]) -> dict:
    if iso:
        y, m, d = iso.split("-")
        return {"date-parts": [[int(y), int(m), int(d)]]}
    if year:
        return {"date-parts": [[year]]}
    return {}


def to_csl_json(items: Iterable[CitationItem]) -> str:
    return json.dumps([to_csl_dict(it) for it in items], indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Hugo frontmatter (TOML)
# ---------------------------------------------------------------------------


def _toml_string(value: str) -> str:
    """Quote a TOML string. Use literal '' if no single-quote, else escape."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_string(v) for v in values) + "]"


def to_hugo_frontmatter(item: CitationItem) -> str:
    """Return a `+++ ... +++` TOML frontmatter block suitable for Hugo content files."""
    lines: list[str] = ["+++"]
    lines.append(f"title = {_toml_string(item.title)}")
    if item.iso_date:
        lines.append(f"date = {item.iso_date}")
    elif item.year:
        lines.append(f"date = {item.year}-01-01")
    if item.description:
        # collapse newlines so it fits on one line
        desc = re.sub(r"\s+", " ", item.description).strip()
        lines.append(f"description = {_toml_string(desc)}")
    if item.authors:
        lines.append(f"authors = {_toml_list(item.authors)}")
    lines.append(f"source_url = {_toml_string(item.url)}")
    if item.sitename:
        lines.append(f"source_site = {_toml_string(item.sitename)}")
    if item.accessed:
        lines.append(f"accessed = {item.accessed}")
    lines.append(f"citation_key = {_toml_string(item.key)}")
    lines.append("draft = true")
    lines.append("+++")
    return "\n".join(lines)
