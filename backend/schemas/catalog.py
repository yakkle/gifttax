from dataclasses import dataclass
from typing import Literal

type CatalogMarket = Literal["US", "JP"]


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
