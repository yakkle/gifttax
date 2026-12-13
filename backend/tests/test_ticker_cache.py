"""Cache lifetimes, capacity, and failure isolation for ticker suggestions."""

import asyncio
import sqlite3
from contextlib import closing
from threading import Event
from unicodedata import normalize
from unittest.mock import Mock, call

import pytest
from fastapi.testclient import TestClient

from backend.integrations.scraper import yahoo
from backend.main import app
from backend.middleware.rate_limit import RateLimiter
from backend.schemas.instruments import InstrumentMetadata, InstrumentSuggestion
from backend.services import ticker_search
from backend.storage import ticker_cache
from backend.storage.ticker_cache import CachedSuggestions, TickerSuggestionCache

DAY = 86_400
ENDPOINT = "/api/instruments/suggestions"
APPLE = InstrumentSuggestion(ticker="AAPL", name="Apple Inc.", asset_type="stock")


def setup_search(monkeypatch, tmp_path, provider):
    cache = TickerSuggestionCache(tmp_path / "ticker-cache.sqlite3")
    cache.initialize()
    monkeypatch.setattr(ticker_search, "search_ticker_suggestions", provider)
    monkeypatch.setattr(ticker_search, "match_tickers", lambda query: [])
    now = Mock(return_value=0)
    service = ticker_search.TickerSearch(
        cache, allow_fetch=lambda: True, clock=now, monotonic_clock=now,
    )
    return cache, service, now


def test_positive_ttl_and_stale_deadline_include_restart_and_backoff(monkeypatch, tmp_path):
    provider = Mock(side_effect=[[APPLE], yahoo.YahooFinanceError(), yahoo.YahooFinanceError()])
    cache, search, now = setup_search(monkeypatch, tmp_path, provider)

    async def scenario():
        fresh = await search.suggest(" a ")
        assert fresh.items == [APPLE]
        assert fresh.fresh_for_seconds == DAY
        assert not fresh.stale

        now.return_value = DAY - 1
        restarted = ticker_search.TickerSearch(
            TickerSuggestionCache(cache.path),
            allow_fetch=lambda: True,
            clock=now,
            monotonic_clock=now,
        )
        hit = await restarted.suggest("A")
        assert hit.fresh_for_seconds == 1
        assert provider.call_count == 1

        now.return_value = DAY
        stale = await restarted.suggest("a")
        assert stale.stale and stale.fresh_for_seconds == 0
        assert stale.items == [APPLE]
        now.return_value = DAY + 59
        assert await restarted.suggest("A") == stale
        assert provider.call_count == 2

        now.return_value = 7 * DAY - 1
        assert await restarted.suggest("A") == stale
        assert provider.call_count == 3
        now.return_value = 7 * DAY
        assert await restarted.suggest("A") is None
        assert provider.call_count == 3

    asyncio.run(scenario())


def test_valid_empty_replaces_prior_candidates_and_expires_in_five_minutes(monkeypatch, tmp_path):
    provider = Mock(side_effect=[[APPLE], [], yahoo.YahooFinanceError()])
    _, search, now = setup_search(monkeypatch, tmp_path, provider)

    async def scenario():
        assert (await search.suggest("A")).items == [APPLE]

        now.return_value = DAY
        empty = await search.suggest("A")
        assert not empty.items and not empty.stale
        assert empty.fresh_for_seconds == 300

        now.return_value = DAY + 299
        assert (await search.suggest("A")).fresh_for_seconds == 1
        assert provider.call_count == 2

        now.return_value = DAY + 300
        assert await search.suggest("A") is None
        assert provider.call_count == 3

    asyncio.run(scenario())


def test_short_lookup_does_not_reuse_legacy_empty_search_cache(monkeypatch, tmp_path):
    intel = InstrumentSuggestion(ticker="INTC", asset_type="stock")
    provider = Mock(return_value=[intel])
    cache, search, _ = setup_search(monkeypatch, tmp_path, provider)
    cache.put("IN", CachedSuggestions([], 0, 300, 300))

    async def scenario():
        assert (await search.suggest("IN")).items == [intel]
        assert (await search.suggest("in")).items == [intel]
        provider.assert_called_once_with("IN")

    asyncio.run(scenario())


def test_same_query_shares_fetch_even_when_one_waiter_is_cancelled(monkeypatch, tmp_path):
    release = Event()
    started = asyncio.Event()

    def provider(query):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=3)
        return [APPLE]

    fetch = Mock(side_effect=provider)
    _, search, _ = setup_search(monkeypatch, tmp_path, fetch)

    async def scenario():
        nonlocal loop
        loop = asyncio.get_running_loop()
        first = asyncio.create_task(search.suggest("a"))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            second = asyncio.create_task(search.suggest(" A "))
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
        finally:
            release.set()
        assert (await second).items == [APPLE]
        fetch.assert_called_once_with("A")

    loop = None
    asyncio.run(scenario())


def test_yahoo_concurrency_cap_does_not_queue_another_fetch(monkeypatch, tmp_path):
    release = Event()
    all_started = asyncio.Event()
    started = []

    def register(query):
        started.append(query)
        if len(started) == 4:
            all_started.set()

    def provider(query):
        loop.call_soon_threadsafe(register, query)
        assert release.wait(timeout=3)
        return []

    limiter = Mock(return_value=True)
    cache, _, _ = setup_search(monkeypatch, tmp_path, provider)
    search = ticker_search.TickerSearch(cache, allow_fetch=limiter)

    async def scenario():
        nonlocal loop
        loop = asyncio.get_running_loop()
        pending = [asyncio.create_task(search.suggest(query)) for query in ("A", "B", "C", "D")]
        try:
            await asyncio.wait_for(all_started.wait(), timeout=2)
            assert await search.suggest("E") is None
            assert limiter.call_count == 4
        finally:
            release.set()
            await asyncio.gather(*pending)

    loop = None
    asyncio.run(scenario())


def test_disk_eviction_prunes_expired_then_oldest_and_skips_oversized(monkeypatch, tmp_path):
    monkeypatch.setattr(ticker_cache, "MAX_CACHE_KEYS", 3)
    cache = TickerSuggestionCache(tmp_path / "ticker-cache.sqlite3")
    cache.initialize()
    cache.put("A", CachedSuggestions([APPLE], 0, 20, 30))
    cache.put("B", CachedSuggestions([], 1, 2, 2))
    cache.put("C", CachedSuggestions([APPLE], 2, 20, 30))
    cache.put("D", CachedSuggestions([APPLE], 3, 20, 30))
    assert cache.get("B", now=1) is None
    assert cache.get("A", now=3) is not None

    cache.put("E", CachedSuggestions([APPLE], 4, 20, 30))
    assert cache.get("A", now=4) is None
    oversized = APPLE.model_copy(update={"name": "한" * 1_500})
    assert not cache.put("E", CachedSuggestions([oversized], 5, 20, 30))
    assert cache.get("E", now=5).items == [APPLE]

    cache.prune(now=30)
    with closing(sqlite3.connect(cache.path)) as db:
        assert db.execute("SELECT COUNT(*) FROM ticker_suggestions").fetchone() == (0,)


def test_database_locked_or_corrupt_still_returns_provider_results(monkeypatch, tmp_path):
    provider = Mock(return_value=[APPLE])
    cache, search, _ = setup_search(monkeypatch, tmp_path, provider)
    with closing(sqlite3.connect(cache.path)) as db:
        db.execute("BEGIN EXCLUSIVE")
        assert asyncio.run(search.suggest("A")).items == [APPLE]
        db.rollback()
    cache.path.write_bytes(b"not a database")
    assert asyncio.run(search.suggest("AA")).items == [APPLE]
    assert provider.call_count == 2


def test_cache_does_not_initialize_over_an_existing_unrelated_database(tmp_path):
    path = tmp_path / "feedback.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE feedback (id INTEGER PRIMARY KEY)")
    cache = TickerSuggestionCache(path)
    with pytest.raises(sqlite3.DatabaseError, match="Unrecognized ticker cache schema"):
        cache.initialize()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("feedback",)]


def test_api_persists_normalized_keys_and_keeps_existing_lookup(monkeypatch, tmp_path):
    database_path = tmp_path / "feedback.sqlite3"
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(database_path))
    provider = Mock(return_value=[yahoo.YahooSearchQuote("AAPL", "EQUITY", "Apple Inc.", "NASDAQ")])
    monkeypatch.setattr(yahoo, "search_instrument_quotes", provider)
    monkeypatch.setattr(yahoo, "get_instrument_metadata", Mock(return_value=InstrumentMetadata(
        ticker="AAPL", instrument_type="EQUITY", currency="USD",
    )))
    with TestClient(app) as client:
        assert client.get(ENDPOINT, params={"q": " / "}).status_code == 422
        result = client.get(ENDPOINT, params={"q": " aa "})
        assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
        assert result.json()["query"] == "AA"
        assert result.json()["items"] == [APPLE.model_copy(update={"name": "애플", "exchange": "NASDAQ"}).model_dump()]
        assert client.get("/api/instruments/aapl").json()["detection_status"] == "detected"
    with TestClient(app) as client:
        assert client.get(ENDPOINT, params={"q": "aa"}).json()["items"] == result.json()["items"]
        provider.assert_called_once_with("AA")
        assert client.get(ENDPOINT, params={"q": "a"}).json()["query"] == "A"
        assert provider.call_args_list == [call("AA"), call("A")]
    assert (tmp_path / "ticker-cache.sqlite3").is_file()
    with closing(sqlite3.connect(database_path)) as db:
        assert not db.execute("SELECT name FROM sqlite_schema WHERE name = 'ticker_suggestions'").fetchall()


def test_api_distinguishes_provider_unavailability_and_client_throttle(monkeypatch, tmp_path):
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(tmp_path / "feedback.sqlite3"))
    monkeypatch.setattr(yahoo, "search_instrument_quotes", Mock(side_effect=yahoo.YahooFinanceError()))
    with TestClient(app) as client:
        app.state.ticker_search_limiter = RateLimiter(per_client=1, total=10)
        unavailable = client.get(ENDPOINT, params={"q": "ZZUNKNOWN"})
        assert unavailable.status_code == 503
        assert unavailable.json()["detail"]["code"] == "SUGGESTIONS_UNAVAILABLE"
        blocked = client.get(ENDPOINT, params={"q": "ZZUNKNOWN"})
        assert blocked.status_code == 429
        assert blocked.headers["Retry-After"] == "60"


def test_api_korean_names_and_aliases_work_without_yahoo_or_sqlite(monkeypatch, tmp_path):
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(tmp_path / "feedback.sqlite3"))
    provider = Mock(side_effect=AssertionError("Korean search must stay local"))
    monkeypatch.setattr(yahoo, "search_instrument_quotes", provider)
    with TestClient(app) as client:
        cache_read = Mock(side_effect=AssertionError("Korean search does not need SQLite"))
        monkeypatch.setattr(app.state.ticker_search.cache, "get", cache_read)
        for term, expected in (
            (normalize("NFD", "인텔"), [("INTC", "stock"), ("INT", "etf")]),
            (" 인텔   2배 ", [("INT", "etf")]),
            ("클라우드", [("NET", "stock")]),
            ("큐큐큐", [("QQQ", "etf"), ("QQQM", "etf"), ("TQQQ", "etf")]),
            ("알파벳 c", [("GOOG", "stock")]),
            ("토요타", [("7203.T", "stock")]),
            ("없는종목", []),
        ):
            response = client.get(ENDPOINT, params={"q": term})
            assert response.status_code == 200
            assert [(item["ticker"], item["asset_type"]) for item in response.json()["items"]] == expected
            assert all(item["name"] for item in response.json()["items"])
        assert client.get(ENDPOINT, params={"q": "인텔<"}).status_code == 422
        provider.assert_not_called()
        cache_read.assert_not_called()


def test_catalog_fills_reported_prefix_gaps_and_preserves_exact_match(monkeypatch, tmp_path):
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(tmp_path / "feedback.sqlite3"))
    intel = yahoo.YahooSearchQuote("INTC", "EQUITY", "Intel Corporation", "NASDAQ")
    monkeypatch.setattr(yahoo, "search_instrument_quotes", Mock(side_effect=[
        [intel], [intel], yahoo.YahooFinanceError(), [],
    ]))
    with TestClient(app) as client:
        for term, expected in (
            ("IN", [("INTC", "인텔"), ("INT", "코기 인텔 2배 ETF")]),
            ("INT", [("INT", "코기 인텔 2배 ETF"), ("INTC", "인텔")]),
            ("IS", [("ISF.L", "아이셰어즈 코어 FTSE 100 ETF")]),
            ("EU", [("EUNL.DE", "아이셰어즈 코어 MSCI 월드 ETF")]),
        ):
            response = client.get(ENDPOINT, params={"q": term})
            assert response.status_code == 200
            assert [(item["ticker"], item["name"]) for item in response.json()["items"]] == expected


def test_english_names_merge_yahoo_and_local_aliases_with_new_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("GIFTTAX_DATABASE_PATH", str(tmp_path / "feedback.sqlite3"))
    provider = Mock(return_value=[])
    monkeypatch.setattr(yahoo, "search_instrument_quotes", provider)
    with TestClient(app) as client:
        app.state.ticker_search.cache.put("GOOGLE", CachedSuggestions([], 0, 4_000_000_000, 4_000_000_000))
        response = client.get(ENDPOINT, params={"q": "Google"})
        assert response.status_code == 200
        assert [item["ticker"] for item in response.json()["items"]] == ["GOOGL", "GOOG"]
        assert client.get(ENDPOINT, params={"q": "google"}).json()["items"] == response.json()["items"]
        provider.assert_called_once_with("GOOGLE")

        provider.return_value = [yahoo.YahooSearchQuote("CRM", "EQUITY", "Salesforce, Inc.", "NYSE")]
        item, = client.get(ENDPOINT, params={"q": "salesforce, inc."}).json()["items"]
        assert item["ticker"] == "CRM"
        assert item["name"] == "Salesforce, Inc."
