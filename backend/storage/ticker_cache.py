"""Discardable SQLite cache for Yahoo ticker suggestions."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter

from backend.schemas.instruments import InstrumentSuggestion

MAX_CACHE_KEYS = 10_000
MAX_ITEMS_BYTES = 4 * 1024
_PAGE_BYTES = 4 * 1024
_MAX_DATABASE_BYTES = 64 * 1024**2
_SCHEMA_VERSION = 1
_ITEMS_ADAPTER = TypeAdapter(list[InstrumentSuggestion])


@dataclass(frozen=True)
class CachedSuggestions:
    items: list[InstrumentSuggestion]
    fetched_at: int
    expires_at: int
    discard_at: int


class TickerSuggestionCache:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _connect(self, *, create: bool = False) -> Iterator[sqlite3.Connection]:
        mode = "rwc" if create else "rw"
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True, timeout=0.1)) as db, db:
            yield db

    def _limit_size(self, db: sqlite3.Connection) -> None:
        page_bytes = db.execute("PRAGMA page_size").fetchone()[0]
        max_pages = _MAX_DATABASE_BYTES // page_bytes
        if db.execute(f"PRAGMA max_page_count = {max_pages}").fetchone()[0] > max_pages:
            raise sqlite3.DatabaseError("Ticker cache already exceeds its size limit")

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect(create=True) as db:
            db.execute(f"PRAGMA page_size = {_PAGE_BYTES}")
            self._limit_size(db)
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == _SCHEMA_VERSION:
                return
            if version != 0 or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                raise sqlite3.DatabaseError("Unrecognized ticker cache schema")
            db.execute("""
                CREATE TABLE ticker_suggestions (
                    query TEXT PRIMARY KEY NOT NULL,
                    items_json TEXT NOT NULL,
                    fetched_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    discard_at INTEGER NOT NULL
                )
            """)
            db.execute("CREATE INDEX ticker_cache_age ON ticker_suggestions(fetched_at, query)")
            db.execute("CREATE INDEX ticker_cache_discard ON ticker_suggestions(discard_at)")
            db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def get(self, query: str, *, now: int) -> CachedSuggestions | None:
        with self._connect() as db:
            row = db.execute(
                """
                SELECT items_json, fetched_at, expires_at, discard_at
                FROM ticker_suggestions WHERE query = ? AND discard_at > ?
                """,
                (query, now),
            ).fetchone()
        if row is None:
            return None
        payload, fetched_at, expires_at, discard_at = row
        return CachedSuggestions(_ITEMS_ADAPTER.validate_json(payload), fetched_at, expires_at, discard_at)

    def put(self, query: str, entry: CachedSuggestions) -> bool:
        payload = _ITEMS_ADAPTER.dump_json(entry.items)
        if len(payload) > MAX_ITEMS_BYTES:
            return False
        with self._connect() as db:
            self._limit_size(db)
            db.execute("BEGIN IMMEDIATE")
            exists = db.execute("SELECT 1 FROM ticker_suggestions WHERE query = ?", (query,)).fetchone()
            if not exists and db.execute("SELECT COUNT(*) FROM ticker_suggestions").fetchone()[0] >= MAX_CACHE_KEYS:
                db.execute(
                    """
                    DELETE FROM ticker_suggestions WHERE query = (
                        SELECT query FROM ticker_suggestions
                        ORDER BY (discard_at > ?), fetched_at, query LIMIT 1
                    )
                    """,
                    (entry.fetched_at,),
                )
            db.execute(
                """
                INSERT INTO ticker_suggestions (query, items_json, fetched_at, expires_at, discard_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(query) DO UPDATE SET
                    items_json = excluded.items_json,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at,
                    discard_at = excluded.discard_at
                """,
                (query, payload.decode("utf-8"), entry.fetched_at, entry.expires_at, entry.discard_at),
            )
        return True

    def prune(self, *, now: int) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM ticker_suggestions WHERE discard_at <= ?", (now,))

    def size_bytes(self) -> int:
        return self.path.stat().st_size
