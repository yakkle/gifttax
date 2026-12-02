"""Serve local catalog matches and validate a selected identity before quote lookup."""

import logging
from datetime import date, datetime
from typing import cast
from zoneinfo import ZoneInfo

from sqlalchemy.exc import SQLAlchemyError

from backend.schemas import AssetType, GiftCalculationInput
from backend.schemas.instruments import (
    CatalogInstrumentSuggestion,
    CatalogInstrumentSuggestions,
    ListingStatus,
    UnclassifiedInstrumentSuggestion,
)
from backend.services.instruments import InstrumentError
from backend.services.ticker_suggestions import (
    MAX_SUGGESTIONS,
    is_korean_name_query,
    normalize_suggestion_query,
)
from backend.storage.catalog_search import CatalogSearchRepository
from backend.storage.models import CatalogListing, CatalogSourceRecord

logger = logging.getLogger(__name__)
_KOREA = ZoneInfo("Asia/Seoul")


def listing_status(row: CatalogListing, today: date) -> ListingStatus:
    if row.delisted_on:
        return "delisted" if row.delisted_on <= today.isoformat() else "delisting_pending"
    return "checking" if row.missing_since is not None else "listed"


class CatalogSearch:
    def __init__(self, repository: CatalogSearchRepository) -> None:
        self.repository = repository

    def suggest(
        self, query: str, *, gift_date: date | None, page: int,
    ) -> CatalogInstrumentSuggestions | None:
        normalized = normalize_suggestion_query(query)
        today = datetime.now(_KOREA).date()
        day = gift_date or today
        try:
            rows, names, has_more = self.repository.search(
                normalized, day=day, page=page, size=MAX_SUGGESTIONS,
            )
        except SQLAlchemyError:
            logger.debug("Catalog search unavailable; using existing suggestions", exc_info=True)
            return None
        if not rows and page == 1:
            return None
        items: list[CatalogInstrumentSuggestion | UnclassifiedInstrumentSuggestion] = []
        for row in rows:
            if isinstance(row, CatalogSourceRecord):
                items.append(UnclassifiedInstrumentSuggestion(
                    ticker=row.symbol, name=names.get(row.source_key, row.name), exchange=row.exchange,
                    classification_pending=True,
                ))
                continue
            items.append(CatalogInstrumentSuggestion(
                ticker=row.symbol, name=names.get(row.listing_id, row.name), exchange=row.exchange,
                asset_type=cast(AssetType, row.asset_type), listing_id=row.listing_id,
                listing_status=listing_status(row, today), listed_on=row.listed_on,
                delisted_on=row.delisted_on,
                history_unverified=bool(gift_date and day.isoformat() < (row.listed_on or row.first_seen_on)),
                evidence_url=row.delisting_url or row.source_url,
            ))
        return CatalogInstrumentSuggestions(
            query=normalized, items=items, stale=False, fresh_for_seconds=300,
            page=page, has_more=has_more, yahoo_available=not is_korean_name_query(normalized),
        )


def validate_catalog_selections(
    search: CatalogSearch | None, request: GiftCalculationInput,
) -> GiftCalculationInput:
    selected = [item for item in request.stocks if item.listing_id is not None]
    if search is None:
        if selected:
            raise _catalog_unavailable(selected[0].ticker)
        return request
    try:
        identities = search.repository.identities(
            {item.ticker.strip().upper() for item in request.stocks},
            {item.listing_id for item in selected if item.listing_id is not None},
        )
    except SQLAlchemyError as error:
        if selected:
            raise _catalog_unavailable(selected[0].ticker) from error
        return request
    by_id = {item.listing_id: item for item in identities}
    today = datetime.now(_KOREA).date()
    day_key = request.gift_date.isoformat()
    stocks = []
    for item in request.stocks:
        ticker = item.ticker.strip().upper()
        if item.listing_id is None:
            if len({(row.issuer_id, row.exchange) for row in identities if row.symbol == ticker}) > 1:
                raise InstrumentError(
                    "LISTING_SELECTION_REQUIRED", "같은 티커의 상장 이력이 여러 건입니다. 후보를 선택해 주세요.",
                    ticker, status_code=422,
                )
            stocks.append(item)
            continue
        row = by_id.get(item.listing_id or "")
        if row is None or ticker != row.symbol:
            raise InstrumentError(
                "LISTING_MISMATCH", "검색 후보에서 해당 종목을 다시 선택해 주세요.", ticker, status_code=422,
            )
        if (row.listed_on and row.listed_on > day_key) or (row.delisted_on and row.delisted_on <= day_key):
            raise InstrumentError(
                "LISTING_DATE_MISMATCH", "선택한 종목의 상장 기간에 해당하는 증여일을 입력해 주세요.",
                ticker, status_code=422,
            )
        if listing_status(row, today) == "delisted":
            raise InstrumentError(
                "HISTORICAL_PRICE_UNVERIFIED", "상장폐지 종목의 계산에는 과거 시세 검증이 필요합니다.",
                ticker, status_code=422,
            )
        another_listing = any(
            other.symbol == ticker and other.listing_id != row.listing_id
            and (other.delisted_on is None or other.delisted_on > today.isoformat())
            for other in identities
        )
        if another_listing or row.missing_since or (row.listed_on or row.first_seen_on) > day_key:
            raise InstrumentError(
                "LISTING_HISTORY_UNVERIFIED", "선택한 종목과 증여일의 상장 이력을 확인해야 합니다.",
                ticker, status_code=422,
            )
        if item.asset_type != "auto" and item.asset_type != row.asset_type:
            raise InstrumentError(
                "ASSET_TYPE_MISMATCH", "선택한 상품 유형과 종목 DB의 상품 유형이 다릅니다.",
                ticker, status_code=422,
            )
        stocks.append(item.model_copy(update={"asset_type": row.asset_type}))
    return request.model_copy(update={"stocks": stocks})


def _catalog_unavailable(ticker: str) -> InstrumentError:
    return InstrumentError(
        "CATALOG_SELECTION_UNAVAILABLE", "선택한 종목을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        ticker, status_code=503,
    )
