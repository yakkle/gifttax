"""Persist verified security identities and preserve their history across source refreshes."""

from collections.abc import Iterable
from datetime import date
from hashlib import sha256

from sqlalchemy import delete, insert, or_, select
from sqlalchemy.orm import Session

from backend.schemas.catalog import (
    CatalogMarket,
    ListingEvidence,
    SourceInventory,
    exchange_code,
    japanese_symbol,
    title_terms,
    us_symbol,
)
from backend.storage.database import SQLiteDatabase
from backend.storage.models import (
    CatalogEvidenceCheck,
    CatalogListing,
    CatalogSourceRecord,
    CatalogTitleTerm,
)


class ListingRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def check_dates(self) -> dict[str, str]:
        with self.database.session() as session:
            return {row.key: row.checked_on for row in session.scalars(select(CatalogEvidenceCheck))}

    def us_issuers(self) -> list[str]:
        with self.database.session() as session:
            return [issuer for issuer in session.scalars(
                select(CatalogSourceRecord.issuer_id)
                .where(CatalogSourceRecord.source == "sec_tickers")
                .distinct().order_by(CatalogSourceRecord.issuer_id)
            ) if issuer is not None]

    def funds(self) -> tuple[ListingEvidence, ...]:
        with self.database.session() as session:
            return tuple(
                ListingEvidence(
                    "US", row.issuer_id, row.symbol, row.exchange, row.name, "etf",
                    date.fromisoformat(row.first_seen_on), row.source_url,
                )
                for row in session.scalars(select(CatalogListing).where(
                    CatalogListing.market == "US", CatalogListing.asset_type == "etf",
                ))
            )

    def record(
        self, checks: Iterable[tuple[str, Iterable[ListingEvidence]]], *, checked_on: date,
    ) -> None:
        with self.database.session(write=True) as session:
            for key, evidence in checks:
                previous = session.get(CatalogEvidenceCheck, key)
                if previous and previous.checked_on >= checked_on.isoformat():
                    continue
                for item in evidence:
                    self._apply(session, item)
                session.merge(CatalogEvidenceCheck(key=key, checked_on=checked_on.isoformat()))

    @staticmethod
    def _apply(session: Session, item: ListingEvidence) -> None:
        seen = item.observed_on.isoformat()
        opening = item.listed_on.isoformat() if item.listed_on else None
        closed = item.delisted_on.isoformat() if item.delisted_on else None
        filed = item.delisting_filed_on.isoformat() if item.delisting_filed_on else None
        if (opening and opening > seen) or (closed and seen >= closed):
            raise ValueError("Invalid security evidence dates")
        keys = (item.market, item.exchange, item.symbol, item.issuer_id)
        query = select(CatalogListing).where(
            CatalogListing.market == item.market, CatalogListing.exchange == item.exchange,
            CatalogListing.symbol == item.symbol, CatalogListing.issuer_id == item.issuer_id,
            CatalogListing.asset_type == item.asset_type,
        )
        if filed:
            query = query.where(or_(CatalogListing.listed_on.is_(None), CatalogListing.listed_on <= seen))
        row = session.scalar(query.order_by(CatalogListing.first_seen_on.desc()).limit(1))
        if row and row.delisted_on and opening and opening >= row.delisted_on and not filed:
            keys += (opening,)
            row = None
        replace_terms = row is None
        if row is None:
            if item.withdrawn:
                return
            row = CatalogListing(
                listing_id=sha256("\0".join((*keys, item.asset_type)).encode()).hexdigest()[:32],
                market=item.market, issuer_id=item.issuer_id, exchange=item.exchange,
                symbol=item.symbol, asset_type=item.asset_type, name=item.name,
                source_url=item.source_url, first_seen_on=seen, last_seen_on=seen, listed_on=opening,
            )
            session.add(row)
        row.first_seen_on = min(row.first_seen_on, seen)
        if seen >= row.last_seen_on and (row.delisted_on is None or seen < row.delisted_on):
            replace_terms |= row.name != item.name
            row.last_seen_on = seen
            row.name = item.name
            row.source_url = item.source_url
        if opening and (row.listed_on is None or opening < row.listed_on):
            row.listed_on = opening
        if replace_terms:
            session.flush()
            session.execute(delete(CatalogTitleTerm).where(CatalogTitleTerm.listing_id == row.listing_id))
            terms = title_terms(row.name)
            if terms:
                session.execute(insert(CatalogTitleTerm), [
                    {"listing_id": row.listing_id, "term": term} for term in sorted(terms)
                ])
        if filed and (row.delisting_filed_on is None or filed >= row.delisting_filed_on):
            if closed is None and not item.withdrawn:
                return
            row.delisted_on = closed
            row.delisting_url = item.delisting_url
            row.delisting_filed_on = filed
            if closed and row.last_seen_on >= closed:
                row.last_seen_on = seen


def reconcile_inventory(
    session: Session, market: CatalogMarket, inventories: tuple[SourceInventory, ...], *, day: date,
) -> None:
    """Update list presence without inferring that a removed record was delisted."""
    if market == "US":
        present = {
            (record.issuer_id, exchange_code(record.exchange or ""), us_symbol(record.symbol))
            for inventory in inventories for record in inventory.records
        }
    else:
        present = {
            (
                record.issuer_id if inventory.source == "edinet_issuers" else record.source_key,
                "Tokyo", japanese_symbol(record.symbol),
            )
            for inventory in inventories for record in inventory.records
        }
    observed = day.isoformat()
    for row in session.scalars(select(CatalogListing).where(CatalogListing.market == market)):
        if row.delisted_on and observed >= row.delisted_on:
            continue
        if (row.issuer_id, row.exchange, row.symbol) in present:
            row.last_seen_on = max(row.last_seen_on, observed)
            row.missing_since = None
        elif row.asset_type == "stock" or market == "JP":
            row.missing_since = row.missing_since or observed
