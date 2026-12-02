"""Keep each market's last validated source inventory in a separate SQLite database."""

import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from sqlalchemy import delete, insert, select

from backend.schemas.catalog import CatalogMarket, SourceInventory, source_title_terms
from backend.storage.catalog_listings import reconcile_inventory
from backend.storage.database import SQLITE_TIMEOUT_SECONDS, SQLiteDatabase
from backend.storage.models import CatalogSnapshot, CatalogSourceRecord, CatalogSourceTitleTerm

_SEOUL = ZoneInfo("Asia/Seoul")


class CatalogDatabase(SQLiteDatabase):
    migration_section = "catalog"

    @property
    def backup_path(self) -> Path:
        return self.path.with_suffix(".backup.sqlite3")

    def last_refresh(self, market: CatalogMarket | None = None) -> int | None:
        query = select(CatalogSnapshot.scheduled_at).limit(1)
        if market is None:
            query = query.order_by(CatalogSnapshot.scheduled_at.desc())
        else:
            query = query.where(CatalogSnapshot.market == market).order_by(CatalogSnapshot.scheduled_at)
        with self.session() as session:
            return session.scalar(query)

    def apply_market(
        self,
        market: CatalogMarket,
        inventories: tuple[SourceInventory, ...],
        *,
        scheduled_at: int,
        checked_at: int,
    ) -> bool:
        with self.session(write=True) as session:
            previous = {
                row.source: row
                for row in session.scalars(
                    select(CatalogSnapshot).where(CatalogSnapshot.market == market)
                )
            }
            if any(snapshot.scheduled_at >= scheduled_at for snapshot in previous.values()):
                return False
            for inventory in inventories:
                count = len(inventory.records)
                snapshot = previous.get(inventory.source)
                if not count or (snapshot is not None and count * 5 < snapshot.row_count * 4):
                    raise ValueError(f"Unexpected row count for {inventory.source}: {count}")

                changed = (
                    snapshot is None or snapshot.sha256 != inventory.sha256
                    or snapshot.row_count != count
                )
                if snapshot is None:
                    snapshot = CatalogSnapshot(source=inventory.source, market=market)
                    session.add(snapshot)
                snapshot.url = inventory.url
                snapshot.sha256 = inventory.sha256
                snapshot.row_count = count
                snapshot.scheduled_at = scheduled_at
                snapshot.checked_at = checked_at
                if changed:
                    session.flush()
                    session.execute(
                        delete(CatalogSourceRecord).where(CatalogSourceRecord.source == inventory.source)
                    )
                    session.execute(insert(CatalogSourceRecord), [
                        {"source": inventory.source, **asdict(record)} for record in inventory.records
                    ])
                    if inventory.source == "sec_tickers":
                        terms = [
                            {"source": inventory.source, "source_key": record.source_key, "term": term}
                            for record in inventory.records for term in sorted(source_title_terms(record.name))
                        ]
                        if terms:
                            session.execute(insert(CatalogSourceTitleTerm), terms)
            reconcile_inventory(
                session, market, inventories, day=datetime.fromtimestamp(checked_at, _SEOUL).date(),
            )
        return True

    def backup(self) -> None:
        """Take an online snapshot and replace the backup only after verifying the copy."""
        with NamedTemporaryFile(dir=self.path.parent, suffix=".sqlite3", delete=False) as temp:
            candidate = Path(temp.name)
        try:
            # Serialize against refresh and backup writers using the catalog's SQLite lock.
            with self.session(write=True):
                with (
                    closing(sqlite3.connect(
                        f"{self.path.as_uri()}?mode=ro", uri=True, timeout=SQLITE_TIMEOUT_SECONDS,
                    )) as source,
                    closing(sqlite3.connect(candidate)) as copy,
                ):
                    source.backup(copy)
                    copy.execute("PRAGMA journal_mode = DELETE")
                    if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                        raise sqlite3.DatabaseError("Catalog backup failed SQLite quick_check")
                    if copy.execute("PRAGMA foreign_key_check").fetchone() is not None:
                        raise sqlite3.DatabaseError("Catalog backup failed foreign_key_check")
                candidate.replace(self.backup_path)
        finally:
            candidate.unlink(missing_ok=True)
