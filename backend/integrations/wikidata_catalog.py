"""Read CC0 Korean labels for exchange-qualified Wikidata identities."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass

import requests

from backend.schemas.catalog import CatalogAliasEvidence, CatalogMarket, us_symbol

_ENDPOINT = "https://query.wikidata.org/sparql"
_MAX_BYTES = 4 * 1024 * 1024
_HANGUL = re.compile(r"[가-힣]")


@dataclass(frozen=True)
class WikidataExchange:
    market: CatalogMarket
    name: str
    item: str
    issuer_property: str


EXCHANGES = (
    WikidataExchange("US", "NASDAQ", "Q82059", "P5531"),
    WikidataExchange("US", "NYSE", "Q13677", "P5531"),
    WikidataExchange("JP", "Tokyo", "Q217475", "P3225"),
)


def wikidata_query(exchange: WikidataExchange) -> str:
    return f"""
SELECT DISTINCT ?item ?issuer ?ticker ?name ?primary WHERE {{
  ?item p:P414 ?listing ; wdt:{exchange.issuer_property} ?issuer .
  ?listing ps:P414 wd:{exchange.item} ; pq:P249 ?ticker ; wikibase:rank ?rank .
  FILTER(?rank != wikibase:DeprecatedRank)
  FILTER NOT EXISTS {{ ?listing pq:P582 ?end }}
  {{ ?item rdfs:label ?name . BIND(true AS ?primary) }}
  UNION
  {{ ?item skos:altLabel ?name . BIND(false AS ?primary) }}
  FILTER(LANG(?name) = "ko")
}}
"""


def parse_aliases(payload: bytes, exchange: WikidataExchange) -> tuple[CatalogAliasEvidence, ...]:
    by_identity: dict[tuple[str, str], dict[str, dict[str, bool]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    for row in json.loads(payload)["results"]["bindings"]:
        item = re.fullmatch(r"https?://www\.wikidata\.org/entity/(Q[1-9][0-9]*)", row["item"]["value"])
        issuer = row["issuer"]["value"]
        raw_symbol = row["ticker"]["value"]
        if exchange.market == "US" and re.fullmatch(r"[0-9]{1,10}", issuer):
            issuer = issuer.zfill(10)
            symbol = us_symbol(raw_symbol)
            if not re.fullmatch(r"[0-9A-Z-]{1,15}", symbol):
                continue
        elif exchange.market == "JP" and re.fullmatch(r"[0-9]{13}", issuer):
            if not re.fullmatch(r"[0-9A-Z]{4}", raw_symbol):
                continue
            symbol = raw_symbol + ".T"
        else:
            continue
        if item is None:
            continue
        names = by_identity[issuer, symbol][item[1]]
        name = " ".join(row["name"]["value"].split())
        if 1 < len(name) <= 150 and _HANGUL.search(name):
            names[name] = names.get(name, False) or row["primary"]["value"] == "true"

    return tuple(
        CatalogAliasEvidence(
            exchange.market, exchange.name, issuer, symbol, name, preferred,
            f"https://www.wikidata.org/wiki/{qid}",
        )
        for (issuer, symbol), items in sorted(by_identity.items()) if len(items) == 1
        for qid, names in items.items()
        for name, preferred in sorted(names.items())
    )


def fetch_aliases(exchange: WikidataExchange, *, contact: str) -> tuple[CatalogAliasEvidence, ...]:
    with requests.get(
        _ENDPOINT,
        params={"query": wikidata_query(exchange), "format": "json"},
        headers={"User-Agent": f"GiftTax Catalog/1.0 {contact}", "Accept": "application/sparql-results+json"},
        timeout=(5, 35),
        stream=True,
    ) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(64 * 1024):
            data.extend(chunk)
            if len(data) > _MAX_BYTES:
                raise ValueError("Wikidata alias batch exceeds the expected response size")
    return parse_aliases(bytes(data), exchange)
