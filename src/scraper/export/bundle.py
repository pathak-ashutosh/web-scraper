"""Research bundle exporter.

A *bundle* is a self-contained directory under `exports/<job>/` that you can
hand to an LLM, drop into a Hugo site, or zip up for archival. Layout:

    exports/<job>/
        README.md            human-readable index
        manifest.json        machine-readable index (paths + citation keys)
        citations.bib        consolidated BibTeX (one entry per page)
        citations.json       consolidated CSL-JSON
        pages/
            <slug>.md        markdown body, prepended with Hugo TOML frontmatter

By default we export only pages curated `use`. Pass `include_all=True` to
export every extracted page in the job. Slug collisions are resolved by
appending the first 6 chars of the URL hash.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from sqlmodel import select

from scraper.config import Config
from scraper.export.citations import (
    CitationItem,
    citation_from_page,
    to_bibtex_collection,
    to_csl_json,
    to_hugo_frontmatter,
)
from scraper.storage.db import session
from scraper.storage.models import Job, Page

# ---------------------------------------------------------------------------
# data shapes
# ---------------------------------------------------------------------------


@dataclass
class BundleEntry:
    page_id: int
    citation_key: str
    slug: str
    title: str
    url: str
    domain: str
    curated: str
    pages_path: str  # relative path within the bundle


@dataclass
class BundleResult:
    job: str
    path: Path
    entry_count: int
    entries: list[BundleEntry]
    skipped_no_snapshot: int
    include_all: bool


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _read_markdown(snapshot_path: Optional[str]) -> Optional[str]:
    if not snapshot_path:
        return None
    p = Path(snapshot_path) / "content.md"
    if not p.exists():
        return None
    return p.read_text(encoding="utf-8")


def _slug_from_key(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", key).strip("-").lower() or "item"


# ---------------------------------------------------------------------------
# core
# ---------------------------------------------------------------------------


async def fetch_pages_for_job(
    cfg: Config, job_name: str, *, include_all: bool
) -> tuple[Job, list[Page]]:
    async with session(cfg) as sess:
        job = (
            await sess.execute(select(Job).where(Job.name == job_name))
        ).scalar_one_or_none()
        if job is None:
            raise ValueError(f"job not found: {job_name}")
        stmt = select(Page).where(Page.job_id == job.id).order_by(Page.id)  # type: ignore[arg-type]
        if not include_all:
            stmt = stmt.where(Page.curated == "use")
        pages = (await sess.execute(stmt)).scalars().all()
    return job, list(pages)


def build_bundle_files(
    *,
    target_dir: Path,
    job_name: str,
    pages: list[Page],
    include_all: bool,
    accessed: Optional[str] = None,
) -> BundleResult:
    """Synchronous half — pure I/O over a list of pages.

    Split out from `export_bundle` so it can be unit-tested without touching
    the database.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    pages_dir = target_dir / "pages"
    pages_dir.mkdir(exist_ok=True)

    accessed = accessed or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    items: list[CitationItem] = []
    entries: list[BundleEntry] = []
    used_slugs: set[str] = set()
    skipped = 0

    for page in pages:
        markdown = _read_markdown(page.snapshot_path)
        if markdown is None:
            skipped += 1
            continue

        item = citation_from_page(page, accessed=accessed)
        slug = _slug_from_key(item.key)
        if slug in used_slugs:
            slug = f"{slug}-{page.url_hash[:6]}"
        used_slugs.add(slug)

        rel_path = f"pages/{slug}.md"
        body = to_hugo_frontmatter(item) + "\n\n" + markdown.strip() + "\n"
        (target_dir / rel_path).write_text(body, encoding="utf-8")

        items.append(item)
        entries.append(
            BundleEntry(
                page_id=page.id or 0,
                citation_key=item.key,
                slug=slug,
                title=item.title,
                url=item.url,
                domain=page.domain,
                curated=page.curated,
                pages_path=rel_path,
            )
        )

    # consolidated citation files
    (target_dir / "citations.bib").write_text(
        to_bibtex_collection(items) if items else "", encoding="utf-8"
    )
    (target_dir / "citations.json").write_text(
        to_csl_json(items) if items else "[]", encoding="utf-8"
    )

    # manifest
    manifest = {
        "job": job_name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "include_all": include_all,
        "entry_count": len(entries),
        "skipped_no_snapshot": skipped,
        "entries": [asdict(e) for e in entries],
    }
    (target_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # README
    (target_dir / "README.md").write_text(
        _render_readme(job_name, entries, include_all=include_all, skipped=skipped),
        encoding="utf-8",
    )

    return BundleResult(
        job=job_name,
        path=target_dir,
        entry_count=len(entries),
        entries=entries,
        skipped_no_snapshot=skipped,
        include_all=include_all,
    )


def _render_readme(
    job: str, entries: Iterable[BundleEntry], *, include_all: bool, skipped: int
) -> str:
    entries = list(entries)
    lines = [
        f"# Research bundle: `{job}`",
        "",
        f"- generated: `{datetime.now(timezone.utc).isoformat()}`",
        f"- entries: **{len(entries)}**",
        f"- filter: {'all extracted pages' if include_all else 'curated == use only'}",
    ]
    if skipped:
        lines.append(f"- skipped (no snapshot on disk): {skipped}")
    lines += [
        "",
        "## Files",
        "",
        "- `citations.bib` — consolidated BibTeX",
        "- `citations.json` — consolidated CSL-JSON",
        "- `manifest.json` — machine-readable index",
        "- `pages/<slug>.md` — markdown bodies with Hugo TOML frontmatter prepended",
        "",
        "## Entries",
        "",
    ]
    for e in entries:
        lines.append(f"- `{e.citation_key}` — [{e.title}]({e.url}) → `{e.pages_path}`")
    if not entries:
        lines.append("_(no entries — try `--include-all` if this job has uncurated pages)_")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------


async def export_bundle(
    cfg: Config, job_name: str, *, include_all: bool = False
) -> BundleResult:
    _job, pages = await fetch_pages_for_job(cfg, job_name, include_all=include_all)
    target_dir = cfg.exports_dir() / re.sub(r"[^A-Za-z0-9._-]+", "-", job_name)
    return build_bundle_files(
        target_dir=target_dir,
        job_name=job_name,
        pages=pages,
        include_all=include_all,
    )
