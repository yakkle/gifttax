import json
from datetime import date, datetime

from sqlalchemy import select

from backend.integrations.wikidata_catalog import EXCHANGES, parse_aliases, wikidata_query
from backend.services import catalog_alias_refresh
from backend.storage.instrument_catalog import CatalogDatabase
from backend.storage.models import CatalogAlias


def binding(qid, issuer, ticker, name, primary):
    return {
        key: {"value": value}
        for key, value in {
            "item": f"http://www.wikidata.org/entity/{qid}", "issuer": issuer,
            "ticker": ticker, "name": name, "primary": str(primary).lower(),
        }.items()
    }


def data(*rows):
    return json.dumps({"results": {"bindings": rows}}).encode()


def test_aliases_keep_explicit_identity_and_reject_ambiguous_items():
    payload = data(
        binding("Q4778915", "1477333", "NET", "Cloudflare", True),
        binding("Q4778915", "1477333", "NET", "클라우드플레어", False),
        binding("Q4778915", "1477333", "NET", "클플", False),
        binding("Q123", "915840", "ABC", "첫번째 발행사", True),
        binding("Q124", "915840", "ABC", "두번째 발행사", True),
        binding("Q125", "915840", "BAD", "Latin only", True),
    )
    aliases = parse_aliases(payload, EXCHANGES[1])
    assert {(item.issuer_id, item.symbol, item.exchange) for item in aliases} == {
        ("0001477333", "NET", "NYSE"),
    }
    assert {item.name for item in aliases} == {"클라우드플레어", "클플"}
    assert {item.source_url for item in aliases} == {"https://www.wikidata.org/wiki/Q4778915"}


def test_tokyo_uses_corporate_number_and_ticker_as_a_pair():
    exchange = EXCHANGES[2]
    payload = data(
        binding("Q53268", "1180301018771", "7203", "토요타 자동차", True),
        binding("Q53268", "1180301018771", "7203", "도요타", False),
        binding("Q53268", "1094517", "7203", "도요타", False),
        binding("Q53268", "1180301018771", "TM", "도요타", False),
    )
    assert "wdt:P3225" in wikidata_query(exchange)
    assert "wd:Q217475" in wikidata_query(exchange)
    aliases = parse_aliases(payload, exchange)
    assert {(item.symbol, item.issuer_id, item.name, item.preferred) for item in aliases} == {
        ("7203.T", "1180301018771", "토요타 자동차", True),
        ("7203.T", "1180301018771", "도요타", False),
    }


def test_refresh_is_weekly_and_partial_failure_keeps_the_previous_exchange(tmp_path, monkeypatch):
    now = datetime.fromisoformat("2026-12-07T00:29:00+00:00")
    previous, upcoming = catalog_alias_refresh.alias_window(now)
    assert previous.isoformat() == "2026-11-30T09:30:00+09:00"
    assert upcoming.isoformat() == "2026-12-07T09:30:00+09:00"
    database = CatalogDatabase(tmp_path / "catalog.sqlite3")
    database.initialize()
    mappings = {
        "NASDAQ": binding("Q248", "50863", "INTC", "인텔", True),
        "NYSE": binding("Q4778915", "1477333", "NET", "클라우드플레어", False),
        "Tokyo": binding("Q53268", "1180301018771", "7203", "도요타", False),
    }
    failures = set()
    calls = []

    def fetch(exchange, *, contact):
        calls.append(exchange.name)
        assert contact == "ops@example.com"
        if exchange.name in failures:
            return ()
        return parse_aliases(data(mappings[exchange.name]), exchange)

    monkeypatch.setattr(catalog_alias_refresh, "fetch_aliases", fetch)
    kwargs = {"contact": "ops@example.com", "stopped": lambda: False}
    assert catalog_alias_refresh.refresh_aliases(database, slot=previous.date(), **kwargs) == (
        True, False,
    )
    failures.add("NYSE")
    assert catalog_alias_refresh.refresh_aliases(database, slot=upcoming.date(), **kwargs) == (
        True, True,
    )
    with database.session() as session:
        names = {row.name for row in session.scalars(select(CatalogAlias))}
        assert names == {"인텔", "클라우드플레어", "도요타"}
    calls.clear()
    failures.clear()
    assert catalog_alias_refresh.refresh_aliases(database, slot=date(2026, 12, 7), **kwargs) == (
        True, False,
    )
    assert calls == ["NYSE"]
    database.dispose()
