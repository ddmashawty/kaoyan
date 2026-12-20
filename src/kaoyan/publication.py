"""Resolve SQL and retrieval from one committed release, pinned for each agent run."""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

from kaoyan.config import Settings, get_settings

_pinned: ContextVar[Settings | None] = ContextVar("kaoyan_release", default=None)


def release_root(settings: Settings) -> Path:
    path = settings.kaoyan_db_path
    return path.with_name(path.name + ".releases")


def current_id(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT target FROM switches ORDER BY seq DESC LIMIT 1").fetchone()
    return row[0] if row else None


def published_settings(settings: Settings | None = None) -> Settings:
    pinned = _pinned.get()
    if pinned is not None:
        return pinned
    s = settings or get_settings()
    root = release_root(s)
    ledger = root / "ledger.sqlite"
    if not ledger.exists():
        return s
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as conn:
        active = current_id(conn)
    if not active:
        return s
    db = root / active / "facts.db"
    index = root / active / "index"
    if not db.is_file() or not (index / "chunks.jsonl").is_file():
        raise RuntimeError("发布文件不完整，请回滚到最近可用版本")
    return s.model_copy(update={"kaoyan_db": str(db), "kaoyan_chroma_dir": str(index), "embedding_base_url": ""})


@contextmanager
def pin_release():
    token = _pinned.set(published_settings())
    try:
        yield _pinned.get()
    finally:
        _pinned.reset(token)
