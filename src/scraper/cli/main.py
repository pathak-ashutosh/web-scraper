"""scraper CLI entrypoint."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx
import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from sqlmodel import select

from scraper.config import Config, load_config
from scraper.core.fetcher import FetchResult, Fetcher, FetchSkipped
from scraper.core.playwright_fallback import PlaywrightFallback
from scraper.core.urls import canonicalize_url
from scraper.extract.html import ExtractResult, extract_html
from scraper.logging_setup import configure_logging, get_logger
from scraper.pipeline.adapters import build_adapter_chain
from scraper.pipeline.crawler import Crawler, CrawlStats
from scraper.pipeline.dedup import existing_canonical_urls
from scraper.storage.db import init_db, session
from scraper.storage.models import FetchError, Job, Page
from scraper.storage.snapshots import write_snapshot

app = typer.Typer(
    name="scraper",
    help="Personal-scale, ethics-first research web scraper.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
log = get_logger("cli")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


async def _get_or_create_job(cfg: Config, name: str) -> Job:
    async with session(cfg) as sess:
        result = await sess.execute(select(Job).where(Job.name == name))
        job = result.scalar_one_or_none()
        if job is None:
            job = Job(name=name, status="running")
            sess.add(job)
            await sess.flush()
            await sess.refresh(job)
        return job


async def _find_existing_page(cfg: Config, canonical_url: str) -> Optional[Page]:
    async with session(cfg) as sess:
        result = await sess.execute(select(Page).where(Page.canonical_url == canonical_url))
        return result.scalar_one_or_none()


def _prompt_rerun(existing: Page) -> str:
    fetched = existing.fetched_at.isoformat() if existing.fetched_at else "unknown"
    console.print(
        Panel.fit(
            f"[yellow]URL already scraped[/yellow]\n"
            f"  fetched_at: {fetched}\n"
            f"  status: {existing.status}\n"
            f"  snapshot: {existing.snapshot_path or '-'}",
            border_style="yellow",
        )
    )
    return Prompt.ask(
        "[bold]Rerun?[/bold]",
        choices=["s", "r", "c"],
        default="s",
        show_choices=True,
        show_default=True,
    )


async def _upsert_page(
    cfg: Config,
    job_id: int,
    fetch_result: FetchResult,
    extract_result: ExtractResult,
    snapshot_path: str,
) -> Page:
    async with session(cfg) as sess:
        result = await sess.execute(
            select(Page).where(Page.canonical_url == fetch_result.canonical_url)
        )
        page = result.scalar_one_or_none()
        if page is None:
            page = Page(
                job_id=job_id,
                requested_url=fetch_result.requested_url,
                canonical_url=fetch_result.canonical_url,
                url_hash=fetch_result.url_hash,
                domain=fetch_result.domain,
            )
            sess.add(page)

        page.final_url = fetch_result.final_url
        page.status = "extracted"
        page.http_status = fetch_result.status_code
        page.content_type = fetch_result.content_type
        page.content_hash = fetch_result.content_hash
        page.fetched_at = fetch_result.fetched_at
        page.from_cache = fetch_result.from_cache
        page.elapsed_ms = fetch_result.elapsed_ms
        page.title = extract_result.title
        page.author = extract_result.author
        page.pub_date = extract_result.date
        page.sitename = extract_result.sitename
        page.description = extract_result.description
        page.language = extract_result.language
        page.markdown_chars = len(extract_result.markdown)
        page.snapshot_path = snapshot_path
        page.updated_at = datetime.now(timezone.utc)

        await sess.flush()
        await sess.refresh(page)
        return page


async def _record_error(
    cfg: Config,
    *,
    job_id: int,
    url: str,
    error_class: str,
    message: str,
    attempts: int = 1,
) -> None:
    async with session(cfg) as sess:
        sess.add(
            FetchError(
                job_id=job_id,
                url=url,
                error_class=error_class,
                message=message,
                attempts=attempts,
            )
        )


def _print_result(page: Page, fetch_result: FetchResult, extract_result: ExtractResult) -> None:
    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column(style="dim")
    table.add_column()
    table.add_row("status", f"[green]{fetch_result.status_code}[/green]")
    table.add_row("final_url", fetch_result.final_url)
    table.add_row("from_cache", "yes" if fetch_result.from_cache else "no")
    table.add_row("elapsed", f"{fetch_result.elapsed_ms} ms ({fetch_result.attempts} attempt(s))")
    table.add_row("bytes", str(len(fetch_result.body)))
    table.add_row("title", extract_result.title or "[dim]-[/dim]")
    table.add_row("author", extract_result.author or "[dim]-[/dim]")
    table.add_row("date", extract_result.date or "[dim]-[/dim]")
    table.add_row("sitename", extract_result.sitename or "[dim]-[/dim]")
    table.add_row("language", extract_result.language or "[dim]-[/dim]")
    table.add_row("markdown chars", str(len(extract_result.markdown)))
    table.add_row("snapshot", page.snapshot_path or "-")
    console.print(Panel(table, title="fetched", border_style="green"))

    if extract_result.raw_text_chars < 500:
        console.print(
            "[yellow]warn:[/yellow] extracted markdown is thin (<500 chars). "
            "M2 will retry these via Playwright."
        )


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


@app.command()
def fetch(
    url: str = typer.Argument(..., help="URL to fetch."),
    job: str = typer.Option("adhoc", "--job", "-j", help="Logical job to attach this fetch to."),
    refresh: bool = typer.Option(
        False, "--refresh", help="Re-fetch even if the URL is already in the database."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip the rerun prompt and accept the default action."
    ),
) -> None:
    """Fetch a single URL: download, extract markdown, snapshot to disk."""
    asyncio.run(_fetch_async(url, job, refresh, yes))


async def _fetch_async(url: str, job_name: str, refresh: bool, yes: bool) -> None:
    cfg = load_config()
    configure_logging(cfg.logs_dir())
    await init_db(cfg)

    job_obj = await _get_or_create_job(cfg, job_name)
    assert job_obj.id is not None

    canonical = canonicalize_url(url)
    existing = await _find_existing_page(cfg, canonical)

    if existing and not refresh:
        if yes:
            console.print(f"[dim]URL already scraped (default: skip).[/dim]")
            return
        choice = _prompt_rerun(existing)
        if choice == "s":
            console.print("Skipped.")
            return
        if choice == "c":
            console.print("Cancelled.")
            raise typer.Exit(0)
        # 'r' falls through

    async with Fetcher(cfg) as fetcher:
        try:
            result = await fetcher.fetch(url)
        except FetchSkipped as exc:
            console.print(f"[yellow]Skipped[/yellow] ({exc.reason}): {exc}")
            await _record_error(
                cfg,
                job_id=job_obj.id,
                url=url,
                error_class=exc.reason,
                message=str(exc),
            )
            raise typer.Exit(2)
        except httpx.HTTPStatusError as exc:
            cls = "http_4xx" if 400 <= exc.response.status_code < 500 else "http_5xx"
            console.print(f"[red]HTTP {exc.response.status_code}[/red] {url}")
            await _record_error(
                cfg, job_id=job_obj.id, url=url, error_class=cls, message=str(exc)
            )
            raise typer.Exit(1)
        except httpx.TimeoutException as exc:
            console.print(f"[red]Timeout[/red] {url}: {exc}")
            await _record_error(
                cfg, job_id=job_obj.id, url=url, error_class="timeout", message=str(exc)
            )
            raise typer.Exit(1)
        except (httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            console.print(f"[red]Connection error[/red] {url}: {exc}")
            await _record_error(
                cfg, job_id=job_obj.id, url=url, error_class="connection", message=str(exc)
            )
            raise typer.Exit(1)

    extract_result = extract_html(result.body, result.final_url)

    snapshot_path = write_snapshot(
        cfg,
        domain=result.domain,
        url_hash=result.url_hash,
        raw_body=result.body,
        headers=result.headers,
        redirect_chain=result.redirect_chain,
        fetch_meta={
            "requested_url": result.requested_url,
            "canonical_url": result.canonical_url,
            "final_url": result.final_url,
            "status_code": result.status_code,
            "content_type": result.content_type,
            "content_hash": result.content_hash,
            "fetched_at": result.fetched_at,
            "from_cache": result.from_cache,
            "elapsed_ms": result.elapsed_ms,
            "attempts": result.attempts,
            "user_agent": cfg.user_agent.render(),
        },
        extract_meta={
            "title": extract_result.title,
            "author": extract_result.author,
            "date": extract_result.date,
            "sitename": extract_result.sitename,
            "description": extract_result.description,
            "language": extract_result.language,
            "categories": extract_result.categories,
            "tags": extract_result.tags,
            "fingerprint": extract_result.fingerprint,
            "markdown_chars": len(extract_result.markdown),
        },
        markdown=extract_result.markdown,
    )

    page = await _upsert_page(cfg, job_obj.id, result, extract_result, str(snapshot_path))
    _print_result(page, result, extract_result)


# ---------------------------------------------------------------------------
# crawl command
# ---------------------------------------------------------------------------


def _read_seeds(path: Path) -> list[str]:
    if not path.exists():
        raise typer.BadParameter(f"seeds file not found: {path}")
    seeds: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            seeds.append(line)
    return seeds


def _prompt_batch_rerun(count: int) -> str:
    """Returns one of: skip_all | refresh_all | individually | cancel."""
    console.print(
        Panel.fit(
            f"[yellow]{count} URL(s) in this seed set are already scraped.[/yellow]",
            border_style="yellow",
        )
    )
    answer = Prompt.ask(
        "[bold]How to proceed?[/bold]",
        choices=["s", "r", "i", "c"],
        default="s",
        show_choices=True,
        show_default=True,
    )
    return {"s": "skip_all", "r": "refresh_all", "i": "individually", "c": "cancel"}[answer]


def _prompt_individual_rerun(canonical: str) -> str:
    answer = Prompt.ask(
        f"  [yellow]{canonical}[/yellow]  [s]kip / [r]efresh",
        choices=["s", "r"],
        default="s",
        show_default=True,
    )
    return "refresh" if answer == "r" else "skip"


def _print_stats(job_name: str, stats: CrawlStats) -> None:
    elapsed = (
        (stats.finished_at - stats.started_at).total_seconds()
        if stats.finished_at
        else 0.0
    )
    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column(style="dim")
    table.add_column()
    table.add_row("job", job_name)
    table.add_row("seeds", str(stats.seeds))
    table.add_row("enqueued", str(stats.enqueued))
    table.add_row("processed", str(stats.processed))
    table.add_row("succeeded", f"[green]{stats.succeeded}[/green]")
    table.add_row("failed", f"[red]{stats.failed}[/red]" if stats.failed else "0")
    table.add_row(
        "skipped",
        f"existing={stats.skipped_existing} blocklist={stats.skipped_blocklist} "
        f"robots={stats.skipped_robots} circuit={stats.skipped_circuit}",
    )
    table.add_row("playwright_fallback", str(stats.used_playwright))
    table.add_row("elapsed", f"{elapsed:.1f}s")
    console.print(Panel(table, title="crawl complete", border_style="green"))


@app.command()
def crawl(
    seeds: Path = typer.Option(
        ..., "--seeds", "-s", help="Path to a file containing seed URLs (one per line)."
    ),
    job: str = typer.Option(..., "--job", "-j", help="Logical job name."),
    depth: Optional[int] = typer.Option(
        None, "--depth", "-d", help="Crawl depth from each seed (defaults to config)."
    ),
    max_pages: Optional[int] = typer.Option(
        None, "--max-pages", "-m", help="Hard cap on pages this run (defaults to config)."
    ),
    on_existing: str = typer.Option(
        "ask",
        "--on-existing",
        help="Behaviour for already-scraped URLs: ask | skip | refresh.",
    ),
) -> None:
    """Crawl from a list of seed URLs end-to-end."""
    asyncio.run(_crawl_async(seeds, job, depth, max_pages, on_existing))


async def _crawl_async(
    seeds_path: Path,
    job_name: str,
    depth: Optional[int],
    max_pages: Optional[int],
    on_existing: str,
) -> None:
    cfg = load_config()
    configure_logging(cfg.logs_dir())
    await init_db(cfg)

    actual_depth = depth if depth is not None else cfg.crawl.default_depth
    actual_max = max_pages if max_pages is not None else cfg.crawl.default_max_pages

    seed_urls = _read_seeds(seeds_path)
    if not seed_urls:
        console.print("[red]No seeds found.[/red]")
        raise typer.Exit(1)

    job_obj = await _get_or_create_job(cfg, job_name)
    assert job_obj.id is not None

    # Resolve already-scraped seeds and apply rerun policy
    existing = await existing_canonical_urls(cfg, seed_urls)

    skip_set: set[str] = set()
    refresh_set: set[str] = set()
    if existing:
        if on_existing == "skip":
            skip_set = set(existing)
        elif on_existing == "refresh":
            refresh_set = set(existing)
        else:  # ask
            choice = _prompt_batch_rerun(len(existing))
            if choice == "cancel":
                console.print("Cancelled.")
                raise typer.Exit(0)
            if choice == "skip_all":
                skip_set = set(existing)
            elif choice == "refresh_all":
                refresh_set = set(existing)
            else:  # individually
                for u in sorted(existing):
                    decision = _prompt_individual_rerun(u)
                    (refresh_set if decision == "refresh" else skip_set).add(u)

    console.print(
        f"[dim]starting crawl: {len(seed_urls)} seed(s), depth={actual_depth}, "
        f"max_pages={actual_max}, existing skip={len(skip_set)} refresh={len(refresh_set)}[/dim]"
    )

    playwright = (
        PlaywrightFallback(cfg, cfg.user_agent.render()) if cfg.playwright.enabled else None
    )

    try:
        async with Fetcher(cfg) as fetcher:
            adapters = build_adapter_chain(cfg, fetcher, playwright)
            crawler = Crawler(
                cfg,
                fetcher,
                adapters,
                job_id=job_obj.id,
                max_pages=actual_max,
                existing_skip=skip_set,
                existing_refresh=refresh_set,
            )
            stats = await crawler.run(seed_urls, depth=actual_depth)
    finally:
        if playwright is not None:
            await playwright.stop()

    # mark job complete
    async with session(cfg) as sess:
        result = await sess.execute(select(Job).where(Job.id == job_obj.id))
        live_job = result.scalar_one()
        live_job.status = "completed" if stats.failed == 0 else "completed_with_errors"

    _print_stats(job_name, stats)


# ---------------------------------------------------------------------------
# info
# ---------------------------------------------------------------------------


@app.command()
def export(
    job: str = typer.Argument(..., help="Job name to export."),
    include_all: bool = typer.Option(
        False,
        "--all",
        help="Include every extracted page (default: only curated == 'use').",
    ),
) -> None:
    """Build a research bundle for a job: BibTeX, CSL-JSON, Hugo frontmatter."""
    asyncio.run(_export_async(job, include_all))


async def _export_async(job_name: str, include_all: bool) -> None:
    from scraper.export.bundle import export_bundle

    cfg = load_config()
    configure_logging(cfg.logs_dir())
    await init_db(cfg)
    try:
        result = await export_bundle(cfg, job_name, include_all=include_all)
    except ValueError as exc:
        console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1)

    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column(style="dim")
    table.add_column()
    table.add_row("job", result.job)
    table.add_row("path", str(result.path))
    table.add_row("entries", str(result.entry_count))
    table.add_row("filter", "all" if result.include_all else "curated=use")
    if result.skipped_no_snapshot:
        table.add_row("skipped", f"{result.skipped_no_snapshot} (no snapshot on disk)")
    console.print(Panel(table, title="bundle exported", border_style="green"))
    if result.entry_count == 0 and not result.include_all:
        console.print(
            "[yellow]hint:[/yellow] no curated pages — pass [bold]--all[/bold] to include "
            "everything, or curate some in the dashboard first."
        )


@app.command()
def dashboard(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address."),
    port: int = typer.Option(8000, "--port", "-p", help="Port to listen on."),
    reload: bool = typer.Option(False, "--reload", help="Auto-reload on code changes."),
) -> None:
    """Launch the curation dashboard (FastAPI + HTMX) on http://host:port."""
    import uvicorn

    cfg = load_config()
    configure_logging(cfg.logs_dir())
    console.print(
        Panel.fit(
            f"[green]dashboard[/green] http://{host}:{port}\n"
            f"[dim]db:[/dim] {cfg.db_path()}\n"
            f"[dim]data:[/dim] {cfg.data_dir()}",
            border_style="green",
        )
    )
    uvicorn.run(
        "scraper.dashboard.app:app",
        host=host,
        port=port,
        reload=reload,
        log_level="info",
    )


@app.command()
def info() -> None:
    """Print loaded config + paths (sanity check)."""
    cfg = load_config()
    table = Table(title="scraper config", show_header=False)
    table.add_column(style="dim")
    table.add_column()
    table.add_row("user-agent", cfg.user_agent.render())
    table.add_row("project_root", str(cfg.project_root))
    table.add_row("db_path", str(cfg.db_path()))
    table.add_row("data_dir", str(cfg.data_dir()))
    table.add_row("http_cache_dir", str(cfg.http_cache_dir()))
    table.add_row("blocklist", str(cfg.blocklist_path()))
    table.add_row("global_concurrency", str(cfg.rate_limit.global_concurrency))
    table.add_row(
        "default_rate",
        f"{cfg.rate_limit.default_max_requests} per {cfg.rate_limit.default_per_seconds}s",
    )
    table.add_row("rate_overrides", str(cfg.rate_limit.overrides))
    table.add_row("respect_robots", str(cfg.robots.respect))
    console.print(table)


if __name__ == "__main__":
    app()
