"""해외 주식·ETF 자동완성 검색어와 Yahoo 티커 후보를 검증한다."""

import re
from unicodedata import normalize

from backend.integrations.scraper import yahoo
from backend.schemas.instruments import InstrumentSuggestion
from backend.services.instruments import INSTRUMENT_TYPES
from backend.services.ticker_catalog import compact_name

_TICKER_PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9.^=_-]{0,63}")
_NAME_QUERY = re.compile(r"[A-Za-z0-9가-힣][A-Za-z0-9가-힣 &,().+'_-]{0,63}")
_ENGLISH_LETTER = re.compile(r"[A-Za-z]")
_HANGUL = re.compile("[가-힣]")
_DOMESTIC_SUFFIXES = (".KS", ".KQ")
MAX_SUGGESTIONS = 10


class InvalidSuggestionQueryError(ValueError):
    pass


def is_korean_name_query(query: str) -> bool:
    return _HANGUL.search(query) is not None


def can_search_english_name(query: str) -> bool:
    return _ENGLISH_LETTER.search(query) is not None and len(compact_name(query)) >= 3


def normalize_suggestion_query(query: str) -> str:
    stripped = normalize("NFC", query).strip()
    if _TICKER_PREFIX.fullmatch(stripped):
        return stripped.upper()
    name = " ".join(stripped.split())
    if _NAME_QUERY.fullmatch(name) and (is_korean_name_query(name) or can_search_english_name(name)):
        return name.upper()
    raise InvalidSuggestionQueryError("티커 또는 종목명을 확인해 주세요.")


def search_ticker_suggestions(query: str) -> list[InstrumentSuggestion]:
    prefix = normalize_suggestion_query(query)
    if is_korean_name_query(prefix):
        raise InvalidSuggestionQueryError("Yahoo 검색어는 영문으로 입력해 주세요.")
    name_prefix = compact_name(prefix) if can_search_english_name(prefix) else ""
    candidates: dict[str, InstrumentSuggestion] = {}
    for quote in yahoo.search_instrument_quotes(prefix):
        ticker = quote.symbol.upper()
        asset_type = INSTRUMENT_TYPES.get(quote.quote_type)
        if (
            not asset_type
            or not _TICKER_PREFIX.fullmatch(quote.symbol)
            or ticker.endswith(_DOMESTIC_SUFFIXES)
            or ticker in candidates
        ):
            continue
        matches_name = name_prefix and quote.name and compact_name(quote.name).startswith(name_prefix)
        if not ticker.startswith(prefix) and not matches_name:
            continue

        candidates[ticker] = InstrumentSuggestion(
            ticker=ticker, name=quote.name, exchange=quote.exchange, asset_type=asset_type,
        )

    return sorted(
        candidates.values(), key=lambda item: (item.ticker != prefix, not item.ticker.startswith(prefix)),
    )[:MAX_SUGGESTIONS]
