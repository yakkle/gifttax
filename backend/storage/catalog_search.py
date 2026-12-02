"""Search the catalog using bounded indexed prefix ranges."""

from collections.abc import Sequence
from datetime import date

from sqlalchemy import Select, and_, case, exists, func, literal, or_, select, union_all
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ColumnElement

from backend.schemas.catalog import search_key, us_symbol
from backend.storage.database import SQLiteDatabase
from backend.storage.models import (
    CatalogAlias,
    CatalogListing,
    CatalogSourceRecord,
    CatalogSourceTitleTerm,
    CatalogTitleTerm,
)

_TICKER_EXACT, _NAME_EXACT, _CURATED_TICKER_PREFIX, _NAMED_TICKER_PREFIX, _TICKER_PREFIX, _NAME_PREFIX = range(6)
_MATCH_RANK_STEP = 256
_AFTER_PREFIX = "\U0010ffff"
_SEC = "sec_tickers"


def _prefix_range(term, query: str):
    return and_(term >= query, term < query + _AFTER_PREFIX)


def _match_rank(term, query: str, *, exact: int, prefix: int | ColumnElement[int]):
    # Keep match type ahead of prefix length when choosing a listing's best match.
    remainder = func.min(func.length(term) - len(query), _MATCH_RANK_STEP - 1)
    return case((term == query, exact), else_=prefix) * _MATCH_RANK_STEP + remainder


def _ticker_rank(term, query: str, alias_identity):
    prefix = case(
        (exists().where(alias_identity, CatalogAlias.source == "manual"), _CURATED_TICKER_PREFIX),
        (exists().where(alias_identity, CatalogAlias.preferred == 1), _NAMED_TICKER_PREFIX),
        else_=_TICKER_PREFIX,
    )
    return _match_rank(term, query, exact=_TICKER_EXACT, prefix=prefix)


def _alias_identity():
    return and_(
        CatalogAlias.market == CatalogListing.market,
        CatalogAlias.exchange == CatalogListing.exchange,
        CatalogAlias.issuer_id == CatalogListing.issuer_id,
        CatalogAlias.symbol == CatalogListing.symbol,
        or_(CatalogAlias.source == "manual", CatalogListing.asset_type == "stock"),
    )


def _source_alias_identity():
    source = CatalogSourceRecord
    exchange = func.upper(source.exchange)
    return and_(
        CatalogAlias.market == "US",
        CatalogAlias.exchange == case((exchange == "CBOE", "Cboe US"), else_=exchange),
        CatalogAlias.issuer_id == source.issuer_id,
        CatalogAlias.symbol == source.symbol,
    )


def _eligible_source():
    source = CatalogSourceRecord
    other = aliased(source)
    return and_(
        source.source == _SEC,
        ~exists().where(
            other.source == source.source, other.symbol == source.symbol, other.source_key != source.source_key,
        ),
        ~exists().where(CatalogListing.symbol == source.symbol),
    )


def _source_candidates(symbol: str, key: str, *, ticker_query: bool, ticker_only: bool) -> Select | None:
    source = CatalogSourceRecord
    matches = []
    if ticker_query:
        matches.append(select(
            source.source_key, _ticker_rank(source.symbol, symbol, _source_alias_identity()).label("rank"),
        ).where(source.source == _SEC, _prefix_range(source.symbol, symbol)))
    if not ticker_only and key.isascii() and len(key) >= 4:
        term = CatalogSourceTitleTerm
        other = aliased(source)
        matches.append(select(
            term.source_key, _match_rank(term.term, key, exact=_NAME_EXACT, prefix=_NAME_PREFIX).label("rank"),
        ).join(source, and_(source.source == term.source, source.source_key == term.source_key)).where(
            term.source == _SEC, _prefix_range(term.term, key), source.issuer_id.is_not(None),
            ~exists().where(
                other.source == source.source, other.issuer_id == source.issuer_id,
                other.source_key != source.source_key,
            ),
        ))
    if not ticker_only and not key.isascii():
        matches.append(select(
            source.source_key, _match_rank(CatalogAlias.name_key, key, exact=_NAME_EXACT, prefix=_NAME_PREFIX).label("rank"),
        ).select_from(CatalogAlias).join(source, _source_alias_identity()).where(
            source.source == _SEC, _prefix_range(CatalogAlias.name_key, key),
        ))
    if not matches:
        return None
    hits = (union_all(*matches) if len(matches) > 1 else matches[0]).subquery()
    ranked = select(hits.c.source_key, func.min(hits.c.rank).label("rank")).group_by(hits.c.source_key).subquery()
    return select(
        literal("source"), source.source_key, ranked.c.rank,
        literal(False), literal(False), source.symbol, source.exchange,
    ).join(ranked, ranked.c.source_key == source.source_key).where(_eligible_source())


def _is_ticker_only(session, query: str, symbol: str, in_period) -> bool:
    if len(query) < 3:
        return True
    if session.scalar(select(exists().where(CatalogListing.symbol == symbol))):
        return True
    source = CatalogSourceRecord
    if len(query) == 3:
        return bool(session.scalar(select(or_(
            exists().where(_prefix_range(CatalogListing.symbol, symbol), in_period),
            exists().where(_prefix_range(source.symbol, symbol), _eligible_source()),
        ))))
    return bool(session.scalar(select(exists().where(source.symbol == symbol, _eligible_source()))))


def _display_names(session, listing_ids: list[str], source_keys: list[str]) -> dict[str, str]:
    fields = (
        CatalogAlias.name, (CatalogAlias.source == "manual").label("manual"),
        CatalogAlias.preferred, func.length(CatalogAlias.name).label("name_length"),
    )
    queries = []
    if listing_ids:
        queries.append(select(CatalogListing.listing_id.label("id"), *fields).select_from(
            CatalogAlias,
        ).join(CatalogListing, _alias_identity()).where(CatalogListing.listing_id.in_(listing_ids)))
    if source_keys:
        source = CatalogSourceRecord
        queries.append(select(source.source_key.label("id"), *fields).select_from(CatalogAlias).join(
            source, _source_alias_identity(),
        ).where(source.source == _SEC, source.source_key.in_(source_keys)))
    if not queries:
        return {}
    options = (union_all(*queries) if len(queries) > 1 else queries[0]).subquery()
    ordered = select(options.c.id, options.c.name).order_by(
        options.c.manual.desc(), options.c.preferred.desc(), options.c.name_length.desc(), options.c.name,
    )
    names = {}
    for candidate_id, name in session.execute(ordered):
        names.setdefault(candidate_id, name)
    return names


class CatalogSearchRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def search(
        self, query: str, *, day: date, page: int, size: int,
    ) -> tuple[Sequence[CatalogListing | CatalogSourceRecord], dict[str, str], bool]:
        symbol = query if query.endswith(".T") else us_symbol(query)
        key = search_key(query)
        if not key:
            return (), {}, False
        day_key = day.isoformat()
        in_period = and_(
            or_(CatalogListing.listed_on.is_(None), CatalogListing.listed_on <= day_key),
            or_(CatalogListing.delisted_on.is_(None), CatalogListing.delisted_on > day_key),
        )
        ticker_matches = select(
            CatalogListing.listing_id.label("listing_id"),
            _ticker_rank(CatalogListing.symbol, symbol, _alias_identity()).label("rank"),
        ).where(_prefix_range(CatalogListing.symbol, symbol))
        english_matches = select(
            CatalogTitleTerm.listing_id,
            _match_rank(CatalogTitleTerm.term, key, exact=_NAME_EXACT, prefix=_NAME_PREFIX),
        ).where(_prefix_range(CatalogTitleTerm.term, key))
        korean_matches = select(
            CatalogListing.listing_id,
            _match_rank(CatalogAlias.name_key, key, exact=_NAME_EXACT, prefix=_NAME_PREFIX),
        ).select_from(CatalogAlias).join(
            CatalogListing, _alias_identity(),
        ).where(_prefix_range(CatalogAlias.name_key, key))
        with self.database.session() as session:
            ticker_query = query.isascii() and all(char.isalnum() or char in ".-" for char in query)
            ticker_only = ticker_query and _is_ticker_only(session, query, symbol, in_period)
            matches = (
                ticker_matches if ticker_only
                else union_all(ticker_matches, english_matches, korean_matches)
            ).subquery()
            ranked = select(
                matches.c.listing_id, func.min(matches.c.rank).label("rank"),
            ).group_by(matches.c.listing_id).subquery()
            candidates = select(
                literal("listing").label("kind"), CatalogListing.listing_id.label("id"),
                ranked.c.rank,
                (func.coalesce(CatalogListing.listed_on, CatalogListing.first_seen_on) > day_key).label("history"),
                CatalogListing.missing_since.is_not(None).label("missing"),
                CatalogListing.symbol.label("symbol"), CatalogListing.exchange.label("venue"),
            ).join(
                ranked, ranked.c.listing_id == CatalogListing.listing_id,
            ).where(in_period)
            source_candidates = _source_candidates(symbol, key, ticker_query=ticker_query, ticker_only=ticker_only)
            if source_candidates is not None:
                candidates = union_all(candidates, source_candidates)
            ordered = candidates.subquery()
            indexes = session.execute(select(ordered.c.kind, ordered.c.id).order_by(
                ordered.c.rank, ordered.c.history, ordered.c.missing, ordered.c.kind,
                ordered.c.symbol, ordered.c.venue, ordered.c.id,
            ).limit(size + 1).offset((page - 1) * size)).all()
            selected = indexes[:size]
            ids = [key for kind, key in selected if kind == "listing"]
            source_keys = [key for kind, key in selected if kind == "source"]
            listings = {
                row.listing_id: row for row in session.scalars(select(CatalogListing).where(
                    CatalogListing.listing_id.in_(ids),
                ))
            } if ids else {}
            sources = {
                row.source_key: row for row in session.scalars(select(CatalogSourceRecord).where(
                    CatalogSourceRecord.source == _SEC,
                    CatalogSourceRecord.source_key.in_(source_keys),
                ))
            } if source_keys else {}
            visible = [listings[key] if kind == "listing" else sources[key] for kind, key in selected]
            names = _display_names(session, ids, source_keys)
            session.expunge_all()
        return visible, names, len(indexes) > size

    def identities(self, symbols: set[str], ids: set[str]) -> Sequence[CatalogListing]:
        with self.database.session() as session:
            rows = session.scalars(select(CatalogListing).where(
                or_(CatalogListing.symbol.in_(symbols), CatalogListing.listing_id.in_(ids)),
            )).all()
            session.expunge_all()
            return rows
