import re
from dataclasses import dataclass
from datetime import date
from typing import Literal
from unicodedata import combining, normalize

from backend.schemas import AssetType

type CatalogMarket = Literal["US", "JP"]

_EXCHANGES = {
    "NASDAQ": "NASDAQ", "XNAS": "NASDAQ", "NYSE": "NYSE", "XNYS": "NYSE",
    "NEW YORK STOCK EXCHANGE": "NYSE", "NEW YORK STOCK EXCHANGE LLC": "NYSE",
    "NYSE AMERICAN": "NYSE American", "NYSE AMERICAN LLC": "NYSE American", "XASE": "NYSE American",
    "NYSE ARCA": "NYSE Arca", "NYSE ARCA INC": "NYSE Arca", "ARCX": "NYSE Arca",
    "CBOE": "Cboe US", "CBOE BZX": "Cboe US", "CBOE BZX EXCHANGE INC": "Cboe US",
    "BATS": "Cboe US", "BZX": "Cboe US", "XBAT": "Cboe US", "BATS EXCHANGE": "Cboe US",
    "XTKS": "Tokyo", "TOKYO STOCK EXCHANGE": "Tokyo", "TOKYO": "Tokyo", "東京証券取引所": "Tokyo",
}


def exchange_code(exchange: str) -> str | None:
    key = " ".join(re.sub(r"[.,]", "", exchange.upper()).split())
    if key.startswith(("NASDAQ ", "THE NASDAQ ")):
        return "NASDAQ"
    return _EXCHANGES.get(key)


def us_symbol(symbol: str) -> str:
    return symbol.strip().upper().replace(".", "-")


def japanese_symbol(symbol: str) -> str | None:
    return symbol[:4] + ".T" if re.fullmatch(r"[0-9A-Z]{4}0", symbol) else None


def search_words(value: str) -> list[str]:
    folded = "".join(char for char in normalize("NFKD", value).casefold() if not combining(char))
    compatible = normalize("NFC", folded)
    return re.findall(r"[^\W_]+", compatible)


def search_key(value: str) -> str:
    return "".join(search_words(value))


def title_terms(value: str) -> set[str]:
    words = search_words(value)
    return {"".join(words[index:]) for index in range(len(words))}


def source_title_terms(value: str) -> set[str]:
    return title_terms(value) | set(search_words(value))


@dataclass(frozen=True)
class SourceRecord:
    source_key: str
    symbol: str
    name: str
    issuer_id: str | None = None
    english_name: str | None = None
    exchange: str | None = None
    reported_type: str | None = None


@dataclass(frozen=True)
class SourceInventory:
    source: str
    url: str
    sha256: str
    records: tuple[SourceRecord, ...]


@dataclass(frozen=True)
class ListingEvidence:
    market: CatalogMarket
    issuer_id: str
    symbol: str
    exchange: str
    name: str
    asset_type: AssetType
    observed_on: date
    source_url: str
    listed_on: date | None = None
    delisted_on: date | None = None
    delisting_url: str | None = None
    delisting_filed_on: date | None = None
    withdrawn: bool = False


@dataclass(frozen=True)
class CatalogAliasEvidence:
    market: CatalogMarket
    exchange: str
    issuer_id: str
    symbol: str
    name: str
    preferred: bool
    source_url: str | None = None
