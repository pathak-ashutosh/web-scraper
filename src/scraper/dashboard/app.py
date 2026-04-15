"""FastAPI dashboard. Browse jobs/pages/errors, edit titles + markdown, mark curation state.

Runs against the same SQLite DB the crawler writes to. No auth (local-only by design).
The dashboard reads `content.md` from each snapshot dir for the live markdown view, and
writes back to the same file when you save edits — keeping the snapshot the source of
truth so re-extraction logic in the future can still operate on `raw.html`.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Optional

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func
from sqlmodel import select

from scraper.config import Config, load_config
from scraper.storage.db import init_db, session
from scraper.storage.models import FetchError, Job, Page

# ---------------------------------------------------------------------------
# templates / static
# ---------------------------------------------------------------------------

_HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(_HERE / "templates"))


def _fmt_dt(value: Optional[datetime]) -> str:
    if value is None:
        return "-"
    return value.strftime("%Y-%m-%d %H:%M")


def _fmt_short(value: Optional[str], n: int = 60) -> str:
    if not value:
        return "-"
    return value if len(value) <= n else value[: n - 1] + "…"


templates.env.filters["fmt_dt"] = _fmt_dt
templates.env.filters["fmt_short"] = _fmt_short


# ---------------------------------------------------------------------------
# config dependency
# ---------------------------------------------------------------------------


def get_config() -> Config:
    return load_config()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

CURATED_STATES = ("untouched", "use", "discard", "review")


def _read_markdown(snapshot_path: Optional[str]) -> str:
    if not snapshot_path:
        return ""
    p = Path(snapshot_path) / "content.md"
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8")


def _write_markdown(snapshot_path: str, markdown: str) -> int:
    p = Path(snapshot_path) / "content.md"
    p.write_text(markdown, encoding="utf-8")
    return len(markdown)


# ---------------------------------------------------------------------------
# app factory
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await init_db(load_config())
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="scraper dashboard", docs_url=None, redoc_url=None, lifespan=_lifespan
    )
    app.mount("/static", StaticFiles(directory=str(_HERE / "static")), name="static")

    # -- index: jobs ---------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request, cfg: Config = Depends(get_config)) -> HTMLResponse:
        async with session(cfg) as sess:
            jobs_res = await sess.execute(select(Job).order_by(Job.created_at.desc()))  # type: ignore[attr-defined]
            jobs = jobs_res.scalars().all()

            # per-job page + error counts
            page_counts = dict(
                (
                    await sess.execute(
                        select(Page.job_id, func.count(Page.id)).group_by(Page.job_id)
                    )
                ).all()
            )
            err_counts = dict(
                (
                    await sess.execute(
                        select(FetchError.job_id, func.count(FetchError.id)).group_by(
                            FetchError.job_id
                        )
                    )
                ).all()
            )
            total_pages = (
                await sess.execute(select(func.count(Page.id)))  # type: ignore[arg-type]
            ).scalar_one()
            total_errors = (
                await sess.execute(select(func.count(FetchError.id)))  # type: ignore[arg-type]
            ).scalar_one()
            curated_counts = dict(
                (
                    await sess.execute(
                        select(Page.curated, func.count(Page.id)).group_by(Page.curated)
                    )
                ).all()
            )

        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "jobs": jobs,
                "page_counts": page_counts,
                "err_counts": err_counts,
                "total_pages": total_pages,
                "total_errors": total_errors,
                "curated_counts": {s: curated_counts.get(s, 0) for s in CURATED_STATES},
            },
        )

    # -- pages list (filterable) --------------------------------------------

    @app.get("/pages", response_class=HTMLResponse)
    async def pages_list(
        request: Request,
        cfg: Config = Depends(get_config),
        job_id: Optional[int] = Query(None),
        domain: Optional[str] = Query(None),
        curated: Optional[str] = Query(None),
        q: Optional[str] = Query(None),
        limit: int = Query(100, ge=1, le=500),
    ) -> HTMLResponse:
        async with session(cfg) as sess:
            stmt = select(Page).order_by(Page.fetched_at.desc().nulls_last())  # type: ignore[attr-defined]
            if job_id is not None:
                stmt = stmt.where(Page.job_id == job_id)
            if domain:
                stmt = stmt.where(Page.domain == domain)
            if curated and curated in CURATED_STATES:
                stmt = stmt.where(Page.curated == curated)
            if q:
                like = f"%{q}%"
                stmt = stmt.where(
                    (Page.title.ilike(like))  # type: ignore[union-attr]
                    | (Page.canonical_url.ilike(like))  # type: ignore[union-attr]
                )
            stmt = stmt.limit(limit)
            pages = (await sess.execute(stmt)).scalars().all()

            # facets for filters
            domains = [
                row[0]
                for row in (
                    await sess.execute(select(Page.domain).distinct().order_by(Page.domain))  # type: ignore[attr-defined]
                ).all()
            ]
            jobs = (
                await sess.execute(select(Job).order_by(Job.created_at.desc()))  # type: ignore[attr-defined]
            ).scalars().all()

        return templates.TemplateResponse(
            request,
            "pages.html",
            {
                "pages": pages,
                "domains": domains,
                "jobs": jobs,
                "curated_states": CURATED_STATES,
                "filter": {
                    "job_id": job_id,
                    "domain": domain,
                    "curated": curated,
                    "q": q,
                    "limit": limit,
                },
            },
        )

    # -- single page (detail / edit) ----------------------------------------

    @app.get("/pages/{page_id}", response_class=HTMLResponse)
    async def page_detail(
        request: Request, page_id: int, cfg: Config = Depends(get_config)
    ) -> HTMLResponse:
        async with session(cfg) as sess:
            page = (
                await sess.execute(select(Page).where(Page.id == page_id))
            ).scalar_one_or_none()
        if page is None:
            raise HTTPException(404, f"page {page_id} not found")

        markdown = _read_markdown(page.snapshot_path)
        return templates.TemplateResponse(
            request,
            "page.html",
            {
                "page": page,
                "markdown": markdown,
                "curated_states": CURATED_STATES,
            },
        )

    @app.post("/pages/{page_id}/edit", response_class=HTMLResponse)
    async def page_edit(
        request: Request,
        page_id: int,
        title: str = Form(""),
        notes: str = Form(""),
        markdown: str = Form(""),
        cfg: Config = Depends(get_config),
    ) -> HTMLResponse:
        async with session(cfg) as sess:
            page = (
                await sess.execute(select(Page).where(Page.id == page_id))
            ).scalar_one_or_none()
            if page is None:
                raise HTTPException(404, f"page {page_id} not found")

            page.title = title or None
            page.notes = notes or None
            if page.snapshot_path:
                chars = _write_markdown(page.snapshot_path, markdown)
                page.markdown_chars = chars
            page.updated_at = datetime.now(timezone.utc)

        # Return the saved-banner partial that HTMX swaps in
        return templates.TemplateResponse(
            request, "_saved.html", {"ts": datetime.now(timezone.utc)}
        )

    @app.post("/pages/{page_id}/curate", response_class=HTMLResponse)
    async def page_curate(
        request: Request,
        page_id: int,
        state: str = Form(...),
        cfg: Config = Depends(get_config),
    ) -> HTMLResponse:
        if state not in CURATED_STATES:
            raise HTTPException(400, f"invalid state: {state}")
        async with session(cfg) as sess:
            page = (
                await sess.execute(select(Page).where(Page.id == page_id))
            ).scalar_one_or_none()
            if page is None:
                raise HTTPException(404, f"page {page_id} not found")
            page.curated = state
            page.updated_at = datetime.now(timezone.utc)

        # Return the curation-pill partial for HTMX swap
        return templates.TemplateResponse(
            request,
            "_curate_pill.html",
            {
                "page_id": page_id,
                "current": state,
                "curated_states": CURATED_STATES,
            },
        )

    # -- raw file passthrough -----------------------------------------------

    @app.get("/pages/{page_id}/raw")
    async def page_raw(page_id: int, cfg: Config = Depends(get_config)) -> FileResponse:
        async with session(cfg) as sess:
            page = (
                await sess.execute(select(Page).where(Page.id == page_id))
            ).scalar_one_or_none()
        if page is None or not page.snapshot_path:
            raise HTTPException(404, "no snapshot")
        snap = Path(page.snapshot_path)
        for name in ("raw.html", "raw.pdf", "raw.json", "raw.xml"):
            f = snap / name
            if f.exists():
                return FileResponse(f)
        raise HTTPException(404, "no raw file in snapshot")

    # -- errors browser ------------------------------------------------------

    @app.get("/errors", response_class=HTMLResponse)
    async def errors_list(
        request: Request,
        cfg: Config = Depends(get_config),
        job_id: Optional[int] = Query(None),
        error_class: Optional[str] = Query(None),
        limit: int = Query(200, ge=1, le=1000),
    ) -> HTMLResponse:
        async with session(cfg) as sess:
            stmt = select(FetchError).order_by(FetchError.occurred_at.desc())  # type: ignore[attr-defined]
            if job_id is not None:
                stmt = stmt.where(FetchError.job_id == job_id)
            if error_class:
                stmt = stmt.where(FetchError.error_class == error_class)
            stmt = stmt.limit(limit)
            errors = (await sess.execute(stmt)).scalars().all()
            classes = [
                row[0]
                for row in (
                    await sess.execute(
                        select(FetchError.error_class).distinct().order_by(FetchError.error_class)  # type: ignore[attr-defined]
                    )
                ).all()
            ]
            jobs = (
                await sess.execute(select(Job).order_by(Job.created_at.desc()))  # type: ignore[attr-defined]
            ).scalars().all()

        return templates.TemplateResponse(
            request,
            "errors.html",
            {
                "errors": errors,
                "classes": classes,
                "jobs": jobs,
                "filter": {
                    "job_id": job_id,
                    "error_class": error_class,
                    "limit": limit,
                },
            },
        )

    # -- job detail (also serves as live-progress poll target) ---------------

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    async def job_detail(
        request: Request, job_id: int, cfg: Config = Depends(get_config)
    ) -> HTMLResponse:
        async with session(cfg) as sess:
            job = (
                await sess.execute(select(Job).where(Job.id == job_id))
            ).scalar_one_or_none()
            if job is None:
                raise HTTPException(404, f"job {job_id} not found")
            page_count = (
                await sess.execute(select(func.count(Page.id)).where(Page.job_id == job_id))  # type: ignore[arg-type]
            ).scalar_one()
            err_count = (
                await sess.execute(
                    select(func.count(FetchError.id)).where(FetchError.job_id == job_id)  # type: ignore[arg-type]
                )
            ).scalar_one()
            recent = (
                await sess.execute(
                    select(Page)
                    .where(Page.job_id == job_id)
                    .order_by(Page.fetched_at.desc().nulls_last())  # type: ignore[attr-defined]
                    .limit(20)
                )
            ).scalars().all()

        partial = request.headers.get("HX-Request") == "true"
        template = "_job_progress.html" if partial else "job.html"
        return templates.TemplateResponse(
            request,
            template,
            {
                "job": job,
                "page_count": page_count,
                "err_count": err_count,
                "recent": recent,
            },
        )

    # -- redirect helper -----------------------------------------------------

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
