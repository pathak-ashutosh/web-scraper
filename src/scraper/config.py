"""Config loader. settings.toml is the source of truth; env vars (SCRAPER_*) can override."""

from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field


class UserAgentConfig(BaseModel):
    product: str
    version: str
    contact_url: str

    def render(self) -> str:
        return f"{self.product}/{self.version} (+{self.contact_url})"


class FetchConfig(BaseModel):
    timeout_seconds: float = 30
    max_retries: int = 3
    retry_min_wait: float = 2.0
    retry_max_wait: float = 8.0
    http2: bool = True
    follow_redirects: bool = True
    max_redirects: int = 10


class RateLimitConfig(BaseModel):
    default_max_requests: int = 1
    default_per_seconds: float = 1.0
    global_concurrency: int = 8
    overrides: dict[str, tuple[int, float]] = Field(default_factory=dict)


class RobotsConfig(BaseModel):
    respect: bool = True
    cache_ttl_seconds: int = 3600


class CircuitBreakerConfig(BaseModel):
    failure_threshold: int = 5
    cooldown_seconds: int = 600


class StorageConfig(BaseModel):
    db_path: str = "scraper.db"
    data_dir: str = "data"
    exports_dir: str = "exports"
    http_cache_dir: str = ".cache/http"
    logs_dir: str = "logs"


class ExtractionConfig(BaseModel):
    min_chars_for_success: int = 500


class CrawlConfig(BaseModel):
    default_depth: int = 1
    default_max_pages: int = 200
    same_domain_only: bool = True
    worker_count: int = 4
    follow_pdf_links: bool = True
    strip_query_in_dedup: bool = False


class PlaywrightConfig(BaseModel):
    enabled: bool = True
    headless: bool = True
    timeout_seconds: float = 30
    wait_until: str = "domcontentloaded"
    fallback_on_thin: bool = True


class BlocklistConfig(BaseModel):
    file: str = "config/blocklist.txt"


class Config(BaseModel):
    user_agent: UserAgentConfig
    fetch: FetchConfig
    rate_limit: RateLimitConfig
    robots: RobotsConfig
    circuit_breaker: CircuitBreakerConfig
    storage: StorageConfig
    extraction: ExtractionConfig
    crawl: CrawlConfig = Field(default_factory=CrawlConfig)
    playwright: PlaywrightConfig = Field(default_factory=PlaywrightConfig)
    blocklist: BlocklistConfig

    # absolute paths resolved lazily off the project root
    project_root: Path = Field(default_factory=Path.cwd, exclude=True)

    def db_path(self) -> Path:
        return self.project_root / self.storage.db_path

    def data_dir(self) -> Path:
        return self.project_root / self.storage.data_dir

    def exports_dir(self) -> Path:
        return self.project_root / self.storage.exports_dir

    def http_cache_dir(self) -> Path:
        return self.project_root / self.storage.http_cache_dir

    def logs_dir(self) -> Path:
        return self.project_root / self.storage.logs_dir

    def blocklist_path(self) -> Path:
        return self.project_root / self.blocklist.file


def _find_project_root(start: Path) -> Path:
    cur = start.resolve()
    for p in [cur, *cur.parents]:
        if (p / "pyproject.toml").exists():
            return p
    return cur


@lru_cache(maxsize=1)
def load_config(path: str | None = None) -> Config:
    root = _find_project_root(Path(__file__).parent)
    settings_path = Path(path) if path else root / "config" / "settings.toml"
    if not settings_path.exists():
        raise FileNotFoundError(f"settings.toml not found at {settings_path}")

    with settings_path.open("rb") as f:
        raw = tomllib.load(f)

    # normalise rate_limit.overrides: TOML gives lists, we want tuples
    if "rate_limit" in raw and "overrides" in raw["rate_limit"]:
        raw["rate_limit"]["overrides"] = {
            k: tuple(v) for k, v in raw["rate_limit"]["overrides"].items()
        }

    cfg = Config(**raw)
    cfg.project_root = root

    # env var overrides (flat, SCRAPER_SECTION__FIELD)
    for env_key, env_val in os.environ.items():
        if not env_key.startswith("SCRAPER_"):
            continue
        parts = env_key[len("SCRAPER_") :].lower().split("__")
        if len(parts) != 2:
            continue
        section, field = parts
        sub = getattr(cfg, section, None)
        if sub is None or not hasattr(sub, field):
            continue
        existing = getattr(sub, field)
        try:
            coerced = type(existing)(env_val)
        except (TypeError, ValueError):
            coerced = env_val
        setattr(sub, field, coerced)

    return cfg
