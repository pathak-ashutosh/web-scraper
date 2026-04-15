# scraper

Personal-scale, ethics-first research web scraper. Fetches arbitrary web pages
(and arxiv papers, and PDFs), extracts clean markdown for LLM processing,
stores everything in a local SQLite + on-disk snapshot store, ships a curation
dashboard, and exports research bundles with BibTeX / CSL-JSON / Hugo-ready
citations.

Built for one researcher on one laptop. Not a crawler farm. Designed so you
can point it at a few hundred URLs, curate the results, and walk away with a
self-contained directory you can hand to an LLM, drop into a Hugo site, or zip
for archival.

---

## Highlights

- **Polite by default** — robots.txt respected, per-domain rate limit, global
  concurrency cap, blocklist, circuit breaker, contact URL in user-agent.
- **Adapter pipeline** — arxiv API for `arxiv.org`, `pymupdf4llm` for PDFs,
  trafilatura for everything else, with a Playwright fallback when extraction
  is thin.
- **Dedup + cache** — SHA256 url-hash dedup at the DB layer, hishel HTTP cache
  on disk, in-memory dedup within a crawl run.
- **Snapshots are the source of truth** — every fetch writes
  `data/<domain>/<urlhash>/{raw.html, content.md, fetch.json, extract.json}`.
  Re-extraction can always run against `raw.html`.
- **Curation dashboard** — FastAPI + HTMX, edit titles/markdown/notes, mark
  pages `use` / `discard` / `review` / `untouched`. Dark theme. No auth, runs
  on `127.0.0.1`.
- **Research bundles** — `scraper export <job>` produces a directory with
  consolidated `citations.bib`, `citations.json`, per-page markdown with Hugo
  TOML frontmatter, `manifest.json`, and a `README.md`.
- **Heavily tested** — 107 tests covering URL canonicalisation, robots,
  rate limiter, circuit breaker, fetcher, dedup, adapter routing, crawler
  with stub adapters, citations, bundle exporter, and dashboard routes.

---

## Install

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run playwright install chromium    # optional — only if you want JS fallback
```

That's it. There is nothing global to install.

---

## Quickstart

### 1. Single-URL fetch

```bash
uv run scraper fetch https://arxiv.org/abs/1706.03762
```

Downloads, extracts, snapshots, and prints a summary panel. If the URL has
already been scraped you'll be prompted skip / refresh / cancel. Use `-y` to
accept the default.

### 2. Crawl from a seed file

```bash
echo "https://arxiv.org/abs/1706.03762" > seeds.txt
echo "https://blog.example.com/post"   >> seeds.txt

uv run scraper crawl --seeds seeds.txt --job attention-research --depth 1 --max-pages 50
```

Discovers links from each seed up to `--depth`, dedups against the DB, and
runs through the adapter chain. `--on-existing skip|refresh|ask` controls
behaviour for URLs already in the DB. Per-job stats panel at the end.

### 3. Curate in the dashboard

```bash
uv run scraper dashboard --port 8000
# open http://127.0.0.1:8000
```

Browse jobs, filter pages by domain / curated state / free-text, edit
title + notes + markdown, and mark each page `use` / `discard` / `review`.
Edits to markdown are written back to `content.md` in the snapshot dir, so
the snapshot remains the source of truth.

### 4. Export a research bundle

```bash
uv run scraper export attention-research          # only curated == 'use'
uv run scraper export attention-research --all    # everything extracted
```

Produces `exports/attention-research/`:

```
exports/attention-research/
    README.md            human-readable index
    manifest.json        machine-readable index (paths + citation keys)
    citations.bib        consolidated BibTeX
    citations.json       consolidated CSL-JSON
    pages/
        vaswani2017attention.md
        ...              one .md per entry, Hugo TOML frontmatter prepended
```

Hand the directory to an LLM, drop the `.md` files into a Hugo `content/`
tree, or `cp citations.bib` into your dissertation.

---

## Configuration

All knobs live in [`config/settings.toml`](config/settings.toml). Anything in
there can be overridden by `SCRAPER_*` env vars (see `src/scraper/config.py`
for the binding). The defaults are tuned to be polite.

```toml
[user_agent]
product = "scraper"
version = "0.1"
contact_url = "https://example.com"      # put a real contact URL here

[fetch]
timeout_seconds = 30
max_retries = 3
retry_min_wait = 2.0
retry_max_wait = 8.0
http2 = true
follow_redirects = true
max_redirects = 10

[rate_limit]
default_max_requests = 1
default_per_seconds = 1.0
global_concurrency = 8
[rate_limit.overrides]
"arxiv.org" = [1, 3.0]                   # arxiv: 1 req per 3s

[robots]
respect = true
cache_ttl_seconds = 3600

[circuit_breaker]
failure_threshold = 5
cooldown_seconds = 600

[storage]
db_path = "scraper.db"
data_dir = "data"
exports_dir = "exports"
http_cache_dir = ".cache/http"
logs_dir = "logs"

[extraction]
min_chars_for_success = 500              # below this, fall back to Playwright

[crawl]
default_depth = 1
default_max_pages = 200
same_domain_only = true
worker_count = 4
follow_pdf_links = true
strip_query_in_dedup = false

[playwright]
enabled = true
headless = true
timeout_seconds = 30
wait_until = "domcontentloaded"
fallback_on_thin = true

[blocklist]
file = "config/blocklist.txt"            # one registered domain per line, # comments ok
```

`scraper info` prints the loaded config so you can sanity-check overrides.

---

## Architecture

```
src/scraper/
├── cli/main.py              Typer app: fetch, crawl, dashboard, export, info
├── config.py                Pydantic Settings — TOML + env-var binding
├── logging_setup.py         structlog → rotating file in logs/
├── core/
│   ├── urls.py              canonicalise, hash, registered_domain, blocklist
│   ├── robots.py            cached, async robots.txt evaluator (protego)
│   ├── ratelimit.py         per-domain aiolimiter + global semaphore
│   ├── circuit_breaker.py   per-domain trip on consecutive failures
│   ├── fetcher.py           httpx + hishel cache + retries (tenacity)
│   ├── playwright_fallback.py    headless render when extraction is thin
│   └── links.py             same-domain link extraction for crawl
├── extract/
│   ├── html.py              trafilatura → markdown + metadata
│   ├── pdf.py               pymupdf4llm → markdown
│   └── arxiv_paper.py       arxiv API → metadata, then PDF body
├── pipeline/
│   ├── adapters.py          arxiv / pdf / generic_html, with .matches() chain
│   ├── crawler.py           BFS worker pool, dedup, stats, error tally
│   └── dedup.py             DB-backed canonical-URL existence check
├── storage/
│   ├── models.py            Job, Page, FetchError (SQLModel)
│   ├── db.py                async engine + session, init_db()
│   └── snapshots.py         data/<domain>/<urlhash>/{raw,content,fetch,extract}
├── dashboard/
│   ├── app.py               FastAPI + lifespan + routes
│   ├── templates/           Jinja2 + HTMX partials
│   └── static/style.css     Tokyonight-ish dark theme
└── export/
    ├── citations.py         CitationItem + BibTeX/CSL/Hugo emitters (pure fn)
    └── bundle.py            export_bundle() → exports/<job>/
```

### Failsafes — what protects the open web from you

| Layer              | What it does                                                   | Where                            |
| ------------------ | -------------------------------------------------------------- | -------------------------------- |
| Blocklist          | Hard-deny by registered domain before any network call         | `core/urls.py`                   |
| robots.txt         | protego evaluator, cached per host, fail-open on 4xx           | `core/robots.py`                 |
| Rate limit         | aiolimiter per registered domain + global concurrency cap      | `core/ratelimit.py`              |
| Circuit breaker    | Trips after N consecutive failures, cools down before retry    | `core/circuit_breaker.py`        |
| Retries            | Tenacity exp-backoff on 5xx / network errors only (never 4xx)  | `core/fetcher.py`                |
| HTTP cache         | hishel disk cache so reruns don't re-hit origins               | `core/fetcher.py`                |
| Dedup              | url_hash dedup in DB + in-memory dedup within a crawl run      | `pipeline/dedup.py`, `crawler.py`|
| User-agent         | Includes `contact_url` so site owners can reach you            | `config.py`                      |

### Storage layout

```
project_root/
├── scraper.db                 SQLite (Job, Page, FetchError)
├── data/                      snapshot store
│   └── <domain>/<urlhash>/
│       ├── raw.html           original body (or raw.pdf, raw.json, raw.xml)
│       ├── content.md         extracted markdown — edited in dashboard
│       ├── fetch.json         status, headers, redirects, timings
│       └── extract.json       title/author/date/sitename/etc
├── exports/<job>/             research bundles (gitignored)
├── .cache/http/               hishel cache (gitignored)
└── logs/                      structlog rotating files
```

Snapshots are the source of truth — re-extraction logic in the future can
always run against `raw.html` without re-fetching.

---

## Citation + bundle workflow

```text
crawl ─┐
       ▼
   data/<dom>/<hash>/  ◄── raw + content.md + extract.json
       │
       ▼
  curate in dashboard       (mark pages 'use' / 'discard' / 'review')
       │
       ▼
  scraper export <job>      ◄── reads DB + content.md, emits bundle
       │
       ▼
   exports/<job>/
       README.md             human index
       manifest.json         machine index
       citations.bib         BibTeX (@misc with \url{} preserved)
       citations.json        CSL-JSON
       pages/<slug>.md       Hugo TOML frontmatter + markdown body
```

The citation key is generated as `<lastname><year><word>` when an author + year
+ title-word are available, falling back to `<domain><year><word>`, then
`<domain>-<urlhash[:8]>`. Slug collisions in the bundle are resolved by
appending the first 6 chars of the URL hash.

`citations.bib` uses `@misc` entries with a `\url{...}` `howpublished` field
(preserved verbatim — not double-escaped) and `urldate` set to the export
date. `citations.json` is a CSL-JSON array of `webpage` items with `author`,
`issued`, `URL`, `accessed`, `container-title`, etc. Hugo frontmatter is
emitted as a `+++ ... +++` TOML block with `draft = true` so nothing
accidentally publishes.

---

## Testing

```bash
uv run pytest                        # 107 tests, ~1.2s
uv run pytest tests/test_fetcher.py  # one file
uv run pytest -k circuit             # one keyword
```

Layout:

```
tests/
├── conftest.py             cfg fixture + Job/Page factories + tmp project root
├── test_urls.py            canonicalise, hash, registered_domain, blocklist
├── test_robots.py          allow / deny / cache / fail-open / disabled
├── test_ratelimit.py       per-domain caching + serialisation timing
├── test_circuit_breaker.py threshold trip + cooldown + per-domain isolation
├── test_fetcher.py         GET, blocklist, robots, retries, 4xx-no-retry, timeout
├── test_dedup.py           empty / known / canonicalises input
├── test_adapters.py        matches() + pick_adapter chain + GenericHtml extract
├── test_crawler.py         stub adapters: succeed, skip, boom, max_pages, in-mem dedup
├── test_citations.py       parsing, key generation, BibTeX, CSL-JSON, Hugo
├── test_bundle.py          empty, entries, no-snapshot skip, slug collision, e2e
└── test_dashboard.py       TestClient: index, pages, edit, curate, errors, job
```

Each test gets an isolated tmp project root via the `cfg` fixture, which
resets the module-level engine + session maker + `load_config` lru_cache so
nothing leaks between tests. HTTP is mocked with `respx` (patches
`AsyncClient.send`, so the hishel cache layer is transparent).

---

## Operational notes

- Set a real `contact_url` in `[user_agent]` before pointing this at anything
  but your own sites.
- `playwright.enabled = false` if you don't want the JS fallback path. The
  fallback only fires when trafilatura returns < `min_chars_for_success`.
- `exports/`, `data/`, `.cache/`, `logs/`, `scraper.db` should all be
  gitignored — they're per-machine state.
- The dashboard has no auth. Bind to `127.0.0.1` and don't expose it.
- SQLite + WAL handles single-writer fine, but don't run two `crawl`s against
  the same DB at once.

---

## Roadmap

- **M1** ✅ — foundation + CLI fetch (config, logging, fetcher, retries,
  robots, rate limit, circuit breaker, blocklist, snapshots, trafilatura
  extraction, single-URL CLI).
- **M2** ✅ — crawl pipeline (adapter chain, arxiv API + PDF + generic HTML,
  Playwright fallback, BFS crawler with workers, dedup, stats).
- **M3** ✅ — FastAPI + HTMX dashboard (jobs / pages / errors browsers, page
  detail with markdown editor, curation pills, live job-progress poll).
- **M4** ✅ — citation export + research bundles (BibTeX + CSL-JSON + Hugo
  frontmatter, per-job bundle directory, `scraper export` CLI, full test
  suite, this README).
