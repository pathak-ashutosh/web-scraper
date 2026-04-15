"""Bundle exporter tests: layout, slug collision handling, manifest, async wrapper."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scraper.export.bundle import build_bundle_files, export_bundle
from scraper.storage.models import Page
from tests.conftest import make_job, make_page, write_snapshot_md


def _page(
    *,
    id_: int,
    job_id: int,
    title: str,
    author: str | None = None,
    pub_date: str | None = None,
    snapshot_path: str | None = None,
    curated: str = "use",
    domain: str = "ex.com",
    url: str = "https://ex.com/post",
    url_hash: str = "deadbeefdeadbeef",
) -> Page:
    return Page(
        id=id_,
        job_id=job_id,
        requested_url=url,
        canonical_url=url,
        final_url=url,
        url_hash=url_hash,
        domain=domain,
        status="extracted",
        title=title,
        author=author,
        pub_date=pub_date,
        snapshot_path=snapshot_path,
        curated=curated,
        sitename=domain,
        language="en",
        markdown_chars=42,
    )


class TestBuildBundleFiles:
    def test_empty_pages_still_writes_index(self, tmp_path: Path):
        result = build_bundle_files(
            target_dir=tmp_path / "bundle",
            job_name="empty-job",
            pages=[],
            include_all=False,
        )
        assert result.entry_count == 0
        assert (tmp_path / "bundle" / "README.md").exists()
        assert (tmp_path / "bundle" / "manifest.json").exists()
        assert (tmp_path / "bundle" / "citations.bib").exists()
        assert json.loads((tmp_path / "bundle" / "citations.json").read_text()) == []

    def test_writes_entry_files_and_consolidated(self, tmp_path: Path):
        snap = tmp_path / "snap"
        snap.mkdir()
        (snap / "content.md").write_text("# Hello\n\nbody body body\n", encoding="utf-8")

        page = _page(
            id_=1, job_id=1,
            title="Attention Is All You Need",
            author="Ashish Vaswani, Noam Shazeer",
            pub_date="2017-06-12",
            snapshot_path=str(snap),
            url_hash="abcdef0123456789",
        )

        result = build_bundle_files(
            target_dir=tmp_path / "bundle",
            job_name="arxiv-run",
            pages=[page],
            include_all=False,
        )
        assert result.entry_count == 1
        entry = result.entries[0]
        assert entry.citation_key == "vaswani2017attention"

        page_md = (tmp_path / "bundle" / entry.pages_path).read_text()
        assert page_md.startswith("+++\n")
        assert "# Hello" in page_md  # body preserved

        bib = (tmp_path / "bundle" / "citations.bib").read_text()
        assert "@misc{vaswani2017attention" in bib

        csl = json.loads((tmp_path / "bundle" / "citations.json").read_text())
        assert csl[0]["id"] == "vaswani2017attention"

        manifest = json.loads((tmp_path / "bundle" / "manifest.json").read_text())
        assert manifest["job"] == "arxiv-run"
        assert manifest["entry_count"] == 1
        assert manifest["entries"][0]["slug"]

    def test_skips_pages_without_snapshot(self, tmp_path: Path):
        page = _page(id_=1, job_id=1, title="No snapshot", snapshot_path=None)
        result = build_bundle_files(
            target_dir=tmp_path / "bundle",
            job_name="x",
            pages=[page],
            include_all=False,
        )
        assert result.entry_count == 0
        assert result.skipped_no_snapshot == 1

    def test_slug_collision_resolved_by_hash(self, tmp_path: Path):
        # two different pages, same title → same slug → second gets hash suffix
        snap1 = tmp_path / "s1"; snap1.mkdir()
        snap2 = tmp_path / "s2"; snap2.mkdir()
        (snap1 / "content.md").write_text("body 1", encoding="utf-8")
        (snap2 / "content.md").write_text("body 2", encoding="utf-8")

        p1 = _page(
            id_=1, job_id=1, title="Same Title", pub_date="2020",
            author="Jane Doe", snapshot_path=str(snap1), url_hash="11111111aaaaaaaa",
            url="https://ex.com/a",
        )
        p2 = _page(
            id_=2, job_id=1, title="Same Title", pub_date="2020",
            author="Jane Doe", snapshot_path=str(snap2), url_hash="22222222bbbbbbbb",
            url="https://ex.com/b",
        )

        result = build_bundle_files(
            target_dir=tmp_path / "bundle",
            job_name="dup",
            pages=[p1, p2],
            include_all=False,
        )
        assert result.entry_count == 2
        slugs = [e.slug for e in result.entries]
        assert len(set(slugs)) == 2  # unique
        # second one has the hash suffix
        assert any("222222" in s for s in slugs)


@pytest.mark.asyncio
class TestExportBundleAsync:
    async def test_end_to_end_with_db_and_disk(self, initdb):
        job = await make_job(initdb, name="research-jan")
        snap = write_snapshot_md(
            initdb,
            domain="ex.com",
            url_hash="abcd1234abcd1234",
            markdown="# real content\n\nbody " * 20,
        )
        await make_page(
            initdb,
            job_id=job.id,
            url="https://ex.com/post",
            title="Some Article",
            author="Jane Doe",
            pub_date="2024-03-01",
            snapshot_path=str(snap),
            curated="use",
            sitename="ex.com",
        )
        # an uncurated page that should be EXCLUDED by default
        snap2 = write_snapshot_md(
            initdb, domain="ex.com", url_hash="ffffffffffffffff",
            markdown="ignored body",
        )
        await make_page(
            initdb,
            job_id=job.id,
            url="https://ex.com/skip-me",
            title="Boring",
            snapshot_path=str(snap2),
            curated="untouched",
        )

        result = await export_bundle(initdb, "research-jan", include_all=False)
        assert result.entry_count == 1
        assert result.path.name == "research-jan"
        assert (result.path / "manifest.json").exists()

        # include_all=True should pick up both
        result_all = await export_bundle(initdb, "research-jan", include_all=True)
        assert result_all.entry_count == 2

    async def test_unknown_job_raises(self, initdb):
        with pytest.raises(ValueError, match="job not found"):
            await export_bundle(initdb, "nope")
