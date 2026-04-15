"""Async SQLite engine + session helpers. SQLite is ample for M1 scale."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from scraper.config import Config

# imported for side-effect: registers tables on SQLModel.metadata
from scraper.storage import models  # noqa: F401

_engine = None
_session_maker = None


def _get_engine(config: Config):
    global _engine, _session_maker
    if _engine is None:
        url = f"sqlite+aiosqlite:///{config.db_path()}"
        _engine = create_async_engine(url, echo=False, future=True)
        _session_maker = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)
    return _engine


async def init_db(config: Config) -> None:
    config.db_path().parent.mkdir(parents=True, exist_ok=True)
    engine = _get_engine(config)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)


@asynccontextmanager
async def session(config: Config) -> AsyncIterator[AsyncSession]:
    _get_engine(config)
    assert _session_maker is not None
    async with _session_maker() as sess:
        try:
            yield sess
            await sess.commit()
        except Exception:
            await sess.rollback()
            raise
