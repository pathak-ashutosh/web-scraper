"""SQLModel tables. Kept flat — no relationships needed at M1 scale."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Job(SQLModel, table=True):
    __tablename__ = "jobs"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    created_at: datetime = Field(default_factory=_utcnow)
    status: str = Field(default="running")  # running | completed | failed | cancelled
    config_json: Optional[str] = None
    notes: Optional[str] = None


class Page(SQLModel, table=True):
    __tablename__ = "pages"

    id: Optional[int] = Field(default=None, primary_key=True)
    job_id: int = Field(index=True, foreign_key="jobs.id")

    requested_url: str
    canonical_url: str = Field(index=True)
    final_url: Optional[str] = None
    url_hash: str = Field(index=True)
    domain: str = Field(index=True)

    status: str = Field(default="pending")  # pending|fetched|extracted|skipped|failed
    http_status: Optional[int] = None
    content_type: Optional[str] = None
    content_hash: Optional[str] = None  # sha256 of raw body
    fetched_at: Optional[datetime] = None
    from_cache: bool = False
    elapsed_ms: Optional[int] = None

    # extraction
    title: Optional[str] = None
    author: Optional[str] = None
    pub_date: Optional[str] = None
    sitename: Optional[str] = None
    description: Optional[str] = None
    language: Optional[str] = None
    markdown_chars: Optional[int] = None
    snapshot_path: Optional[str] = None

    # curation (M3 will read these)
    curated: str = Field(default="untouched")  # untouched|use|discard|review
    notes: Optional[str] = None

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class FetchError(SQLModel, table=True):
    __tablename__ = "fetch_errors"

    id: Optional[int] = Field(default=None, primary_key=True)
    page_id: Optional[int] = Field(default=None, foreign_key="pages.id", index=True)
    job_id: Optional[int] = Field(default=None, foreign_key="jobs.id", index=True)
    url: str
    error_class: str = Field(index=True)
    # http_4xx | http_5xx | timeout | connection | robots_block | blocklist
    # | parse_fail | captcha_detected | circuit_open | other
    message: str
    attempts: int = 1
    occurred_at: datetime = Field(default_factory=_utcnow)
