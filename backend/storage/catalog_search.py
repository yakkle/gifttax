"""Search the catalog using bounded indexed prefix ranges."""

from collections.abc import Sequence
from datetime import date

from sqlalchemy import and_, case, func, or_, select, union_all

from backend.schemas.catalog import search_key, us_symbol
from backend.storage.database import SQLiteDatabase
from backend.storage.models import CatalogAlias, CatalogListing, CatalogTitleTerm


def _alias_identity():
    return and_(
        CatalogAlias.market == CatalogListing.market,
        CatalogAlias.exchange == CatalogListing.exchange,
        CatalogAlias.issuer_id == CatalogListing.issuer_id,
        CatalogAlias.symbol == CatalogListing.symbol,
        or_(CatalogAlias.source == "manual", CatalogListing.asset_type == "stock"),
    )


class CatalogSearchRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def search(
        self, query: str, *, day: date, page: int, size: int,
    ) -> tuple[Sequence[CatalogListing], dict[str, str], bool]:
        symbol = query if query.endswith(".T") else us_symbol(query)
        key = search_key(query)
        if not key:
            return (), {}, False
        upper = "\U0010ffff"
        ticker_matches = select(
            CatalogListing.listing_id.label("listing_id"),
            case((CatalogListing.symbol == symbol, 0), else_=1).label("priority"),
        ).where(CatalogListing.symbol >= symbol, CatalogListing.symbol < symbol + upper)
        english_matches = select(
            CatalogTitleTerm.listing_id, case((CatalogTitleTerm.term == key, 2), else_=3),
        ).where(
            CatalogTitleTerm.term >= key, CatalogTitleTerm.term < key + upper,
        )
        korean_matches = select(
            CatalogListing.listing_id, case((CatalogAlias.name_key == key, 2), else_=3),
        ).select_from(CatalogAlias).join(
            CatalogListing, _alias_identity(),
        ).where(CatalogAlias.name_key >= key, CatalogAlias.name_key < key + upper)
        matches = (
            ticker_matches if len(query) < 3 and query.isascii()
            else union_all(ticker_matches, english_matches, korean_matches)
        ).subquery()
        ranked = select(
            matches.c.listing_id, func.min(matches.c.priority).label("priority"),
        ).group_by(matches.c.listing_id).subquery()
        day_key = day.isoformat()
        query_statement = select(CatalogListing).join(
            ranked, ranked.c.listing_id == CatalogListing.listing_id,
        ).where(
            or_(CatalogListing.listed_on.is_(None), CatalogListing.listed_on <= day_key),
            or_(CatalogListing.delisted_on.is_(None), CatalogListing.delisted_on > day_key),
        ).order_by(
            ranked.c.priority,
            (func.coalesce(CatalogListing.listed_on, CatalogListing.first_seen_on) > day_key),
            CatalogListing.missing_since.is_not(None),
            CatalogListing.symbol, CatalogListing.exchange, CatalogListing.listing_id,
        ).limit(size + 1).offset((page - 1) * size)
        with self.database.session() as session:
            rows = session.scalars(query_statement).all()
            visible = rows[:size]
            names = {}
            if visible:
                names_query = select(CatalogListing.listing_id, CatalogAlias.name).join(
                    CatalogAlias, _alias_identity(),
                ).where(CatalogListing.listing_id.in_([item.listing_id for item in visible])).order_by(
                    (CatalogAlias.source == "manual").desc(), CatalogAlias.preferred.desc(),
                    func.length(CatalogAlias.name).desc(), CatalogAlias.name,
                )
                for listing_id, name in session.execute(names_query):
                    names.setdefault(listing_id, name)
            session.expunge_all()
        return visible, names, len(rows) > size

    def identities(self, symbols: set[str], ids: set[str]) -> Sequence[CatalogListing]:
        with self.database.session() as session:
            rows = session.scalars(select(CatalogListing).where(
                or_(CatalogListing.symbol.in_(symbols), CatalogListing.listing_id.in_(ids)),
            )).all()
            session.expunge_all()
            return rows
