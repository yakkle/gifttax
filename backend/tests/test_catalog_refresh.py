import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.main import app
from backend.schemas.catalog import SourceInventory, SourceRecord
from backend.services import catalog_refresh
from backend.storage.database import Database, migration_config
from backend.storage.instrument_catalog import CatalogDatabase
from backend.storage.models import CatalogSnapshot, CatalogSourceRecord


def inventory(source, *, digest="a", size=5):
    return SourceInventory(
        source, "https://example.com/catalog", digest * 64,
        tuple(SourceRecord(f"{number}", f"SYM{number}", digest) for number in range(size)),
    )


def sources_for(market, *, digest="a"):
    return tuple(inventory(source, digest=digest) for source in catalog_refresh.MARKET_SOURCES[market])


@pytest.fixture
def database(tmp_path):
    database = CatalogDatabase(tmp_path / "catalog.sqlite3")
    database.initialize()
    yield database
    database.dispose()


def snapshots(database):
    with database.session() as session:
        return {
            row.source: (row.sha256, row.row_count, row.scheduled_at)
            for row in session.scalars(select(CatalogSnapshot))
        }


@pytest.mark.parametrize("now,expected", [
    ("2026-12-02T00:14:59+09:00", ("2026-12-01T19:15:00+09:00", "2026-12-02T09:15:00+09:00")),
    ("2026-12-02T09:14:59+09:00", ("2026-12-01T19:15:00+09:00", "2026-12-02T09:15:00+09:00")),
    ("2026-12-02T09:15:00+09:00", ("2026-12-02T09:15:00+09:00", "2026-12-02T19:15:00+09:00")),
    ("2026-12-02T19:15:00+09:00", ("2026-12-02T19:15:00+09:00", "2026-12-03T09:15:00+09:00")),
])
def test_refresh_window_uses_korean_calendar(now, expected):
    window = catalog_refresh.refresh_window(datetime.fromisoformat(now).astimezone(UTC))
    assert tuple(slot.isoformat() for slot in window) == expected


def test_catalog_and_feedback_have_separate_alembic_histories(database, tmp_path, monkeypatch):
    feedback = Database(tmp_path / "feedback.sqlite3")
    feedback.initialize()
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(feedback.path))

    root = Path(__file__).resolve().parents[2]
    config = migration_config("catalog")
    with database.migration_connection() as connection:
        config.attributes["connection"] = connection
        command.check(config)

    command.upgrade(Config(str(root / "alembic.ini"), ini_section="catalog"), "head")
    tables = {
        "catalog_snapshots", "catalog_source_records", "catalog_listings", "catalog_evidence_checks",
        "catalog_aliases",
        "catalog_title_terms",
        "catalog_source_title_terms",
    }
    for path in (database.path, tmp_path / "instrument-catalog.sqlite3"):
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute("SELECT version_num FROM alembic_version").fetchone() == (
                "0006_catalog_source_names",
            )
            assert {
                name
                for (name,) in connection.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table' AND name != 'alembic_version'"
                )
            } == tables
    with closing(sqlite3.connect(feedback.path)) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_schema WHERE name LIKE 'catalog_%'"
        ).fetchall() == []
    feedback.dispose()


def test_refresh_catchup_skips_finished_markets_and_retries_failed_market(
    database, monkeypatch,
):
    now = datetime(2026, 12, 2, 2, tzinfo=UTC)
    latest, _ = catalog_refresh.refresh_window(now)
    slot = int(latest.timestamp())
    requests = []

    def fetch(market, *, contact):
        assert contact == "ops@example.com"
        requests.append(market)
        if market == "JP" and requests.count("JP") == 1:
            raise ConnectionError("EDINET unavailable")
        return sources_for(market)

    monkeypatch.setattr(catalog_refresh, "fetch_market", fetch)
    current = {"contact": "ops@example.com", "scheduled_at": slot, "now": now}
    assert catalog_refresh.refresh_due_markets(database, **current) == (True, True)
    assert snapshots(database) == {"sec_tickers": ("a" * 64, 5, slot)}
    assert catalog_refresh.refresh_due_markets(database, **current) == (True, False)

    restarted = CatalogDatabase(database.path)
    restarted.initialize()
    assert catalog_refresh.refresh_due_markets(restarted, **current) == (False, False)
    assert requests == ["US", "JP", "JP"]
    assert len(snapshots(restarted)) == 3
    restarted.dispose()


def test_market_validation_rolls_back_both_edinet_sources_on_subset_drop(database):
    initial = sources_for("JP")
    assert database.apply_market("JP", initial, scheduled_at=10, checked_at=11)
    original = snapshots(database)
    issuers, funds = sources_for("JP", digest="b")
    smaller_funds = replace(funds, records=funds.records[:3])
    with pytest.raises(ValueError, match="Unexpected row count for edinet_funds"):
        database.apply_market("JP", (issuers, smaller_funds), scheduled_at=20, checked_at=21)
    assert snapshots(database) == original
    with database.session() as session:
        assert {row.name for row in session.scalars(select(CatalogSourceRecord))} == {"a"}


def test_concurrent_and_stale_writes_cannot_replace_a_completed_slot(database):
    def apply(slot):
        return database.apply_market("US", sources_for("US"), scheduled_at=slot, checked_at=40)

    with ThreadPoolExecutor(max_workers=3) as executor:
        results = list(executor.map(apply, [10, 20, 20, 15]))
    assert results[1:3].count(True) == 1
    assert database.last_refresh("US") == 20
    assert not apply(19)
    assert snapshots(database) == {"sec_tickers": ("a" * 64, 5, 20)}


def test_backup_includes_committed_catalog_and_remains_valid_on_replacement_failure(
    database, monkeypatch,
):
    database.apply_market("US", sources_for("US"), scheduled_at=10, checked_at=11)
    database.backup()
    database.apply_market("US", sources_for("US", digest="b"), scheduled_at=20, checked_at=21)

    with monkeypatch.context() as patch:
        def replace_fails(self, target):
            raise OSError("backup destination unavailable")

        patch.setattr(Path, "replace", replace_fails)
        with pytest.raises(OSError, match="unavailable"):
            database.backup()
        restored = CatalogDatabase(database.backup_path)
        assert snapshots(restored) == {"sec_tickers": ("a" * 64, 5, 10)}
        restored.dispose()

    database.backup()
    with closing(sqlite3.connect(f"{database.backup_path.as_uri()}?mode=ro", uri=True)) as backup:
        assert backup.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert backup.execute("PRAGMA foreign_key_check").fetchall() == []
        assert backup.execute("SELECT DISTINCT name FROM catalog_source_records").fetchall() == [("b",)]
    assert sorted(path.name for path in database.path.parent.iterdir()) == [
        database.backup_path.name, database.path.name,
    ]


def test_lifespan_starts_refresh_and_creates_a_backup_with_contact(tmp_path, monkeypatch):
    async def wait_for_shutdown(database, stop, **kwargs):
        await stop.wait()

    monkeypatch.setattr("backend.main.maintain_catalog_evidence", wait_for_shutdown)
    monkeypatch.setattr("backend.main.maintain_catalog_aliases", wait_for_shutdown)
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(tmp_path / "feedback.sqlite3"))
    monkeypatch.setenv("GIFTTAX_CATALOG_CONTACT", "ops@example.com")
    monkeypatch.setattr(catalog_refresh, "fetch_market", lambda market, **kwargs: sources_for(market))
    backed_up = Event()
    backup_catalog = CatalogDatabase.backup

    def backup(database):
        backup_catalog(database)
        backed_up.set()

    monkeypatch.setattr(CatalogDatabase, "backup", backup)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert backed_up.wait(5)
    database = CatalogDatabase(tmp_path / "instrument-catalog.sqlite3")
    latest, _ = catalog_refresh.refresh_window(datetime.now(UTC) - timedelta(seconds=5))
    assert database.backup_path.exists()
    assert len(snapshots(database)) == 3
    assert database.last_refresh("US") >= int(latest.timestamp())
    database.dispose()
