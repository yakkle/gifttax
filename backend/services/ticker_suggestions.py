"""Yahoo 검색 결과에서 해외 주식·ETF 티커 자동완성 후보를 고른다."""

import re

from backend.integrations.scraper import yahoo
from backend.schemas.instruments import InstrumentSuggestion
from backend.services.instruments import INSTRUMENT_TYPES

_TICKER_PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9.^=_-]{0,63}")
_DOMESTIC_SUFFIXES = (".KS", ".KQ")
_MAX_SUGGESTIONS = 10


class InvalidSuggestionQueryError(ValueError):
    pass


def normalize_suggestion_query(query: str) -> str:
    stripped = query.strip()
    if not _TICKER_PREFIX.fullmatch(stripped):
        raise InvalidSuggestionQueryError("티커 검색어를 확인해 주세요.")
    return stripped.upper()


def search_ticker_suggestions(query: str) -> list[InstrumentSuggestion]:
    prefix = normalize_suggestion_query(query)
    candidates: dict[str, InstrumentSuggestion] = {}
    for quote in yahoo.search_instrument_quotes(prefix):
        ticker = quote.symbol.upper()
        asset_type = INSTRUMENT_TYPES.get(quote.quote_type)
        if (
            not asset_type
            or not ticker.startswith(prefix)
            or not _TICKER_PREFIX.fullmatch(quote.symbol)
            or ticker.endswith(_DOMESTIC_SUFFIXES)
            or ticker in candidates
        ):
            continue

        candidates[ticker] = InstrumentSuggestion(
            ticker=ticker, name=quote.name, exchange=quote.exchange, asset_type=asset_type,
        )

    # 정확히 일치하는 티커를 먼저 두고, 나머지는 Yahoo의 검색 순위를 따른다.
    return sorted(candidates.values(), key=lambda item: item.ticker != prefix)[:_MAX_SUGGESTIONS]
