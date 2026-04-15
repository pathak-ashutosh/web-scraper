"""Dashboard route tests using FastAPI's TestClient.

Each test gets a fresh tmp project DB via the `cfg` fixture, then we override the
dashboard's `get_config` dep so the in-process app reads from the same place.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scraper.dashboard.app import app, get_config
from scraper.storage.db import init_db, session
from sqlmodel import select
from scraper.storage.models import Page
from tests.conftest import make_error, make_job, make_page, write_snapshot_md


@pytest.fixture
async def client(cfg) -> TestClient:
    await init_db(cfg)
    app.dependency_overrides[get_config] = lambda: cfg
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.mark.asyncio
class TestDashboard:
    async def test_healthz(self, client):
        r = client.get("/healthz")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}

    async def test_index_renders_when_empty(self, client):
        r = client.get("/")
        assert r.status_code == 200
        assert "jobs" in r.text.lower()

    async def test_index_lists_job(self, client, cfg):
        await make_job(cfg, name="run-a")
        r = client.get("/")
        assert "run-a" in r.text

    async def test_pages_list(self, client, cfg):
        job = await make_job(cfg)
        await make_page(cfg, job_id=job.id, title="Some Title")
        r = client.get("/pages")
        assert r.status_code == 200
        assert "Some Title" in r.text

    async def test_pages_filter_by_curated(self, client, cfg):
        job = await make_job(cfg)
        await make_page(cfg, job_id=job.id, url="https://a.com/1", title="Used", curated="use")
        await make_page(cfg, job_id=job.id, url="https://a.com/2", title="Skip", curated="discard")
        r = client.get("/pages?curated=use")
        assert "Used" in r.text
        assert "Skip" not in r.text

    async def test_page_detail_with_markdown(self, client, cfg):
        job = await make_job(cfg)
        snap = write_snapshot_md(
            cfg, domain="ex.com", url_hash="abcd1234abcd1234",
            markdown="# Real markdown body\n\ncontent",
        )
        page = await make_page(cfg, job_id=job.id, snapshot_path=str(snap))
        r = client.get(f"/pages/{page.id}")
        assert r.status_code == 200
        assert "Real markdown body" in r.text

    async def test_page_detail_404(self, client):
        r = client.get("/pages/9999")
        assert r.status_code == 404

    async def test_page_curate_persists(self, client, cfg):
        job = await make_job(cfg)
        page = await make_page(cfg, job_id=job.id)
        r = client.post(f"/pages/{page.id}/curate", data={"state": "use"})
        assert r.status_code == 200
        assert "is-active" in r.text  # active button has this class

        async with session(cfg) as sess:
            fresh = (
                await sess.execute(select(Page).where(Page.id == page.id))
            ).scalar_one()
        assert fresh.curated == "use"

    async def test_page_curate_rejects_bad_state(self, client, cfg):
        job = await make_job(cfg)
        page = await make_page(cfg, job_id=job.id)
        r = client.post(f"/pages/{page.id}/curate", data={"state": "wat"})
        assert r.status_code == 400

    async def test_page_edit_round_trip(self, client, cfg, tmp_path: Path):
        job = await make_job(cfg)
        snap = write_snapshot_md(
            cfg, domain="ex.com", url_hash="aaaaaaaaaaaaaaaa", markdown="orig\n",
        )
        page = await make_page(cfg, job_id=job.id, snapshot_path=str(snap))

        r = client.post(
            f"/pages/{page.id}/edit",
            data={"title": "New Title", "notes": "n", "markdown": "edited body"},
        )
        assert r.status_code == 200
        assert "saved" in r.text

        async with session(cfg) as sess:
            fresh = (
                await sess.execute(select(Page).where(Page.id == page.id))
            ).scalar_one()
        assert fresh.title == "New Title"
        assert fresh.notes == "n"
        assert fresh.markdown_chars == len("edited body")
        assert (snap / "content.md").read_text() == "edited body"

    async def test_errors_route(self, client, cfg):
        job = await make_job(cfg)
        await make_error(cfg, job_id=job.id, url="https://x", error_class="http_4xx")
        r = client.get("/errors")
        assert r.status_code == 200
        assert "http_4xx" in r.text

    async def test_job_detail(self, client, cfg):
        job = await make_job(cfg, name="my-run")
        await make_page(cfg, job_id=job.id, title="In Job")
        r = client.get(f"/jobs/{job.id}")
        assert r.status_code == 200
        assert "my-run" in r.text
        assert "In Job" in r.text

    async def test_job_detail_partial_via_hx_header(self, client, cfg):
        job = await make_job(cfg, name="poll-me")
        r = client.get(f"/jobs/{job.id}", headers={"HX-Request": "true"})
        assert r.status_code == 200
        # partial omits the full <html>
        assert "<html" not in r.text
        assert "job-progress" in r.text
