from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.main import app
from backend.schemas import GiftCalculationInput
from backend.schemas.catalog import (
    CatalogAliasEvidence,
    ListingEvidence,
    SourceInventory,
    SourceRecord,
)
from backend.schemas.instruments import (
    InstrumentSuggestion,
    InstrumentSuggestions,
    UnclassifiedInstrumentSuggestion,
)
from backend.services.catalog_search import CatalogSearch, validate_catalog_selections
from backend.services.instruments import InstrumentError
from backend.services.ticker_search import TickerSearch
from backend.storage.catalog_aliases import replace_alias_batch
from backend.storage.catalog_listings import ListingRepository
from backend.storage.catalog_search import CatalogSearchRepository
from backend.storage.database import migration_config
from backend.storage.instrument_catalog import CatalogDatabase

START = date(2023, 1, 5)
GIFT = date(2024, 3, 1)
END = date(2024, 4, 2)
SEC = "https://www.sec.gov/Archives/edgar/data/example"
INT = ListingEvidence("US", "0000000001", "INT", "NYSE", "Intel Leveraged Fund", "etf", START, SEC)
INTC = ListingEvidence("US", "0000050863", "INTC", "NASDAQ", "Intel Corporation", "stock", START, SEC)
NET = ListingEvidence("US", "0001477333", "NET", "NYSE", "Cloudflare, Inc.", "stock", START, SEC)
BRK = ListingEvidence("US", "0001067983", "BRK-B", "NYSE", "Berkshire Hathaway Inc. Class B", "stock", START, SEC)
DIS = SourceRecord("disney", "DIS", "Walt Disney Co", issuer_id="0001744489", exchange="NYSE")


def put(database, *items):
    ListingRepository(database).record((("fixture", items),), checked_on=date(2024, 6, 1))


def put_source(database, *records):
    inventory = SourceInventory("sec_tickers", SEC, "a" * 64, records)
    database.apply_market("US", (inventory,), scheduled_at=1, checked_at=1700000000)


@pytest.fixture
def catalog(tmp_path):
    db = CatalogDatabase(tmp_path / "catalog.sqlite3")
    db.initialize()
    yield db, CatalogSearch(CatalogSearchRepository(db))
    db.dispose()


def test_local_search_uses_ticker_and_middle_word_and_exact_issuer_aliases(catalog):
    db, search = catalog
    wrong = replace(NET, issuer_id="0000000123", name="New Issuer", observed_on=END, listed_on=END)
    put(db, INT, INTC, NET, BRK, wrong)
    replace_alias_batch(db, "wikidata", "wiki", (
        CatalogAliasEvidence("US", "NYSE", NET.issuer_id, "NET", "클라우드플레어", True, "https://www.wikidata.org/wiki/Q4778915"),
        CatalogAliasEvidence("US", "NYSE", NET.issuer_id, "NET", "클플", False),
        CatalogAliasEvidence("US", "NASDAQ", NET.issuer_id, "NET", "잘못된 거래소", True),
    ), START)
    cases = {"IN": ["INT", "INTC"], "NE": ["NET"], "Hathaway": ["BRK-B"], "클라우드": ["NET"]}
    for query, expected in cases.items():
        result = search.suggest(query, gift_date=GIFT, page=1)
        assert result is not None and [item.ticker for item in result.items] == expected
    good = search.suggest("클플", gift_date=GIFT, page=1)
    assert good and good.items[0].name == "클라우드플레어"
    assert good.yahoo_available is False
    assert search.suggest("잘못된", gift_date=GIFT, page=1) is None
    from_issuer_name = search.suggest("NEW ISSUER", gift_date=None, page=1)
    assert from_issuer_name and from_issuer_name.items[0].name == "New Issuer"


def test_date_pagination_is_stable_and_includes_only_relevant_confirmed_retirements(catalog):
    db, search = catalog
    retired = replace(
        NET, symbol="AX", delisted_on=END, delisting_url=SEC, delisting_filed_on=GIFT,
    )
    active = tuple(replace(INTC, symbol=f"A{i:02d}") for i in range(11))
    put(db, retired, *active)
    page_one = search.suggest("A", gift_date=GIFT, page=1)
    page_two = search.suggest("A", gift_date=GIFT, page=2)
    assert page_one and len(page_one.items) == 10 and page_one.has_more
    assert page_two and len(page_two.items) == 2 and not page_two.has_more
    old = page_one.items[0]
    assert old.ticker == "AX"
    assert old.listing_status == "delisted" and old.delisted_on == END
    assert not old.history_unverified
    assert search.suggest("AX", gift_date=END, page=1) is None
    early = search.suggest("AX", gift_date=date(2020, 3, 1), page=1)
    assert early and early.items[0].history_unverified


def test_search_ranks_exact_names_and_shorter_prefix_matches_first(catalog):
    db, search = catalog
    put(
        db,
        replace(INTC, symbol="DLT", name="Delta"),
        replace(NET, symbol="DELTAF", name="Unrelated Holdings"),
        replace(INT, symbol="AA", name="Deltaworth Holdings"),
        replace(INT, symbol="ZZ", name="Delta Air"),
        replace(INT, symbol="DIAAAA", name="Example Fund"),
        replace(INTC, symbol="DIZ", name="Example Stock"),
    )
    name = search.suggest("delta", gift_date=GIFT, page=1)
    assert name and [item.ticker for item in name.items] == ["DLT", "DELTAF", "ZZ", "AA"]
    ticker = search.suggest("DI", gift_date=GIFT, page=1)
    assert ticker and [item.ticker for item in ticker.items] == ["DIZ", "DIAAAA"]


def test_short_ticker_prefix_keeps_curated_matches_in_the_first_page(catalog):
    db, search = catalog
    put(db, INT, INTC, *(replace(INT, symbol=f"IN{x}") for x in "ABCDEFGHIJK"))
    replace_alias_batch(db, "manual", "manual", (
        CatalogAliasEvidence("US", "NYSE", INT.issuer_id, "INT", "코기 인텔 2배 ETF", True),
        CatalogAliasEvidence("US", "NASDAQ", INTC.issuer_id, "INTC", "인텔", True),
    ), START)
    result = search.suggest("IN", gift_date=GIFT, page=1)
    assert result and result.has_more
    assert [item.ticker for item in result.items[:2]] == ["INT", "INTC"]
    exact = search.suggest("IND", gift_date=GIFT, page=1)
    assert exact and exact.items[0].ticker == "IND"


def test_disney_is_found_by_ticker_and_name_before_product_classification(catalog):
    db, search = catalog
    put_source(db, DIS)
    diso = replace(INT, symbol="DISO", name="YieldMax DIS Option Income Strategy ETF")
    aggs = replace(INT, symbol="AGGS", name="Harbor Disciplined Bond ETF")
    bdvl = replace(INT, symbol="BDVL", name="iShares Disciplined Volatility Equity Active ETF")
    extensions = [replace(INT, symbol=f"DIS{i:02d}") for i in range(10)]
    put(db, diso, aggs, bdvl, *extensions, BRK)

    result = search.suggest("DIS", gift_date=GIFT, page=1)
    assert result and len(result.items) == 10 and result.has_more
    assert isinstance(result.items[0], UnclassifiedInstrumentSuggestion)
    assert result.items[0].ticker == "DIS"
    assert result.items[1].ticker == "DISO"
    assert result.items[0].name == "Walt Disney Co"
    assert result.items[0].asset_type is None
    assert all(item.ticker.startswith("DIS") for item in result.items)
    page_two = search.suggest("DIS", gift_date=GIFT, page=2)
    assert page_two and [item.ticker for item in page_two.items] == ["DIS08", "DIS09"]
    assert not page_two.has_more

    for name in ("disney", "Walt Disney"):
        result = search.suggest(name, gift_date=GIFT, page=1)
        assert result and [item.ticker for item in result.items] == ["DIS"]
    result = search.suggest("Hat", gift_date=GIFT, page=1)
    assert result and result.items[0].ticker == "BRK-B"


def test_sec_ticker_prefixes_share_the_same_results_with_verified_listings(catalog):
    db, search = catalog
    netflix = SourceRecord("netflix", "NFLX", "NETFLIX INC", issuer_id="0001065280", exchange="Nasdaq")
    raw = [
        SourceRecord(f"test-{index}", f"NF{index:02d}", f"Issuer {index}", issuer_id=f"{index:010d}", exchange="NYSE")
        for index in range(1, 13)
    ]
    put_source(db, netflix, DIS, *raw)
    put(db, replace(INT, symbol="NFLY", name="YieldMax NFLX Option Income Strategy ETF"))
    replace_alias_batch(db, "wikidata", "wiki", (
        CatalogAliasEvidence("US", "NASDAQ", netflix.issuer_id, "NFLX", "넷플릭스", True),
        CatalogAliasEvidence("US", "NYSE", netflix.issuer_id, "NFLX", "거래소 불일치", True),
        CatalogAliasEvidence("US", "NASDAQ", "0000000001", "NFLX", "발행인 불일치", True),
    ), START)

    for query in ("NF", "NFL", "NFLX", "Netflix", "넷플"):
        result = search.suggest(query, gift_date=GIFT, page=1)
        assert result and isinstance(result.items[0], UnclassifiedInstrumentSuggestion)
        assert (result.items[0].ticker, result.items[0].name) == ("NFLX", "넷플릭스")
    first = search.suggest("NF", gift_date=GIFT, page=1)
    second = search.suggest("NF", gift_date=GIFT, page=2)
    assert first and first.has_more and second and not second.has_more
    found = [item.ticker for item in first.items + second.items]
    assert len(found) == 14
    assert set(found) == {"NFLX", "NFLY", *(record.symbol for record in raw)}
    for unrelated_alias in ("거래소 불일치", "발행인 불일치"):
        assert search.suggest(unrelated_alias, gift_date=GIFT, page=1) is None
    dis = search.suggest("DI", gift_date=GIFT, page=1)
    assert dis and [item.ticker for item in dis.items] == ["DIS"]


def test_sec_prefix_search_respects_verified_dates_and_ambiguous_tickers(catalog):
    db, search = catalog
    put_source(
        db, DIS,
        SourceRecord("dupe-a", "DIST", "First issuer", issuer_id="0000000001", exchange="NYSE"),
        SourceRecord("dupe-b", "DIST", "Second issuer", issuer_id="0000000002", exchange="NASDAQ"),
        SourceRecord("other", "DISA", "Third issuer", issuer_id="0000000003", exchange="NYSE"),
    )
    put(db, ListingEvidence(
        "US", DIS.issuer_id, DIS.symbol, DIS.exchange, DIS.name, "stock",
        START, SEC, delisted_on=END, delisting_filed_on=GIFT, delisting_url=SEC,
    ))
    before = search.suggest("DI", gift_date=GIFT, page=1)
    assert before and [item.ticker for item in before.items] == ["DIS", "DISA"]
    assert before.items[0].listing_id
    after = search.suggest("DI", gift_date=END, page=1)
    assert after and [item.ticker for item in after.items] == ["DISA"]
    assert search.suggest("DIST", gift_date=END, page=1) is None
    assert search.suggest("Second issuer", gift_date=END, page=1) is None


def test_source_company_name_does_not_guess_a_share_class_or_override_known_dates(catalog):
    db, search = catalog
    put_source(
        db, DIS,
        SourceRecord("one", "ONE", "Example Holdings", issuer_id="0000000001", exchange="NYSE"),
        SourceRecord("two", "TWO", "Example Holdings", issuer_id="0000000001", exchange="NASDAQ"),
    )
    put(db, ListingEvidence(
        "US", DIS.issuer_id, DIS.symbol, DIS.exchange, DIS.name, "stock",
        START, SEC, delisted_on=END, delisting_filed_on=GIFT, delisting_url=SEC,
    ))
    assert search.suggest("Example", gift_date=GIFT, page=1) is None
    exact = search.suggest("ONE", gift_date=GIFT, page=1)
    assert exact and isinstance(exact.items[0], UnclassifiedInstrumentSuggestion)
    assert search.suggest("DISNEY", gift_date=END, page=1) is None
    result = search.suggest("DIS", gift_date=GIFT, page=1)
    assert result and result.items[0].listing_status == "delisted"


def test_calculation_refuses_reused_or_historical_security_before_using_price_provider(catalog):
    db, search = catalog
    old = replace(NET, delisted_on=END, delisting_url=SEC, delisting_filed_on=GIFT)
    new = replace(NET, issuer_id="0000000002", observed_on=END, listed_on=END)
    put(db, old, new)
    result = search.suggest("NET", gift_date=GIFT, page=1)
    assert result and len(result.items) == 1
    active = search.suggest("NET", gift_date=END, page=1)
    assert active and len(active.items) == 1
    historical_id = result.items[0].listing_id
    active_id = active.items[0].listing_id
    assert historical_id != active_id

    def request(listing_id, gift_date=GIFT):
        return GiftCalculationInput(gift_date=gift_date, stocks=[
            {"ticker": "NET", "qty": 1, "listing_id": listing_id},
        ])

    for listing_id, error in [
        (historical_id, "HISTORICAL_PRICE_UNVERIFIED"),
        (active_id, "LISTING_DATE_MISMATCH"),
        (None, "LISTING_SELECTION_REQUIRED"),
        ("0" * 32, "LISTING_MISMATCH"),
    ]:
        with pytest.raises(InstrumentError) as caught:
            validate_catalog_selections(search, request(listing_id))
        assert caught.value.code == error
    validated = validate_catalog_selections(search, request(active_id, END))
    assert validated.stocks[0].asset_type == "stock"


def test_http_search_falls_back_and_preserves_only_local_identity_fields(catalog, tmp_path, monkeypatch):
    db, search = catalog
    put(db, replace(NET, delisted_on=END, delisting_url=SEC, delisting_filed_on=GIFT), BRK)
    put_source(db, DIS)
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(tmp_path / "feedback.sqlite3"))
    monkeypatch.delenv("GIFTTAX_CATALOG_CONTACT", raising=False)
    calls = []

    async def fallback(self, q, *, yahoo_only=False):
        calls.append((q, yahoo_only))
        return InstrumentSuggestions(
            query=q, items=[InstrumentSuggestion(ticker="OTHER", asset_type="stock")],
            stale=False, fresh_for_seconds=300,
        )

    monkeypatch.setattr(TickerSearch, "suggest", fallback)
    with TestClient(app) as client:
        app.state.catalog_search = search
        response = client.get("/api/instruments/suggestions", params={"q": "Hathaway"})
        assert response.json()["items"][0]["ticker"] == "BRK-B" and calls == []
        provisional = client.get("/api/instruments/suggestions", params={"q": "DI"}).json()["items"][0]
        assert provisional["ticker"] == "DIS" and provisional["classification_pending"] is True
        assert provisional["asset_type"] is None and "listing_id" not in provisional and calls == []
        fallback_result = client.get("/api/instruments/suggestions", params={"q": "UNKNOWN"}).json()
        assert fallback_result["items"] == [
            {"ticker": "OTHER", "name": None, "exchange": None, "asset_type": "stock"},
        ]
        client.get("/api/instruments/suggestions", params={"q": "Hathaway", "source": "yahoo"})
        assert calls == [("UNKNOWN", False), ("Hathaway", True)]
        retired = client.get(
            "/api/instruments/suggestions", params={"q": "NET", "gift_date": GIFT.isoformat()},
        ).json()["items"][0]
        calculation = client.post("/api/calculate", json={
            "gift_date": GIFT.isoformat(),
            "stocks": [{"ticker": "NET", "qty": 1, "listing_id": retired["listing_id"]}],
        })
        assert calculation.status_code == 422
        assert calculation.json()["detail"]["code"] == "HISTORICAL_PRICE_UNVERIFIED"


def test_migration_indexes_existing_listings_and_aliases(tmp_path: Path):
    db = CatalogDatabase(tmp_path / "existing.sqlite3")
    with db.migration_connection() as connection:
        config = migration_config("catalog")
        config.attributes["connection"] = connection
        command.upgrade(config, "0003_catalog_aliases")
        connection.execute(text("""
            INSERT INTO catalog_listings
              (listing_id, market, issuer_id, symbol, exchange, name, asset_type,
               first_seen_on, last_seen_on, source_url)
            VALUES ('existing', 'US', '0001067983', 'BRK-B', 'NYSE',
                    'Berkshire Hathaway', 'stock', '2023-01-05', '2024-03-01', 'https://www.sec.gov/')
        """))
        connection.execute(text("""
            INSERT INTO catalog_aliases (market, exchange, issuer_id, symbol, source, name, preferred)
            VALUES ('US', 'NYSE', '0001067983', 'BRK-B', 'manual', '버크셔 해서웨이', 1)
        """))
        connection.execute(text("""
            INSERT INTO catalog_snapshots (source, market, url, sha256, row_count, scheduled_at, checked_at)
            VALUES ('sec_tickers', 'US', 'https://www.sec.gov/', 'archive', 1, 1, 1)
        """))
        connection.execute(text("""
            INSERT INTO catalog_source_records (source, source_key, issuer_id, symbol, name, exchange)
            VALUES ('sec_tickers', 'disney', '0001744489', 'DIS', 'Walt Disney Co', 'NYSE')
        """))
    db.initialize()
    search = CatalogSearch(CatalogSearchRepository(db))
    for query in ("HATHAWAY", "버크셔"):
        result = search.suggest(query, gift_date=GIFT, page=1)
        assert result and result.items[0].listing_id == "existing"
    disney = search.suggest("Disney", gift_date=GIFT, page=1)
    assert disney and disney.items[0].ticker == "DIS"
    db.dispose()


def test_lifespan_reads_an_already_populated_catalog_when_enabled(tmp_path, monkeypatch):
    async def wait_for_shutdown(database, stop, **kwargs):
        await stop.wait()

    for task in ("maintain_catalog", "maintain_catalog_evidence", "maintain_catalog_aliases"):
        monkeypatch.setattr(f"backend.main.{task}", wait_for_shutdown)
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(tmp_path / "feedback.sqlite3"))
    monkeypatch.setenv("GIFTTAX_CATALOG_CONTACT", "ops@example.com")
    db = CatalogDatabase(tmp_path / "instrument-catalog.sqlite3")
    db.initialize()
    put_source(db, DIS)
    put(db, NET)
    db.dispose()
    with TestClient(app) as client:
        response = client.get("/api/instruments/suggestions", params={"q": "NE"})
        assert response.status_code == 200
        assert response.json()["items"][0]["ticker"] == "NET"
        assert len(response.json()["items"][0]["listing_id"]) == 32
        found = client.get("/api/instruments/suggestions", params={"q": "disney"})
        assert found.status_code == 200
        assert found.json()["items"] == [{
            "ticker": "DIS", "name": "Walt Disney Co", "exchange": "NYSE", "asset_type": None,
            "classification_pending": True,
        }]
