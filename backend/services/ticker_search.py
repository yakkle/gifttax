"""Serve ticker suggestions with on-demand refresh and a local disk cache."""

import asyncio
import logging
import sqlite3
from collections import Counter, OrderedDict
from collections.abc import Callable
from time import monotonic, time

from backend.integrations.scraper.yahoo import YahooFinanceError, uses_prefix_lookup
from backend.schemas.instruments import InstrumentSuggestion, InstrumentSuggestions
from backend.services.ticker_catalog import match_names, match_tickers
from backend.services.ticker_suggestions import (
    MAX_SUGGESTIONS,
    can_search_english_name,
    is_korean_name_query,
    normalize_suggestion_query,
    search_ticker_suggestions,
)
from backend.storage.ticker_cache import CachedSuggestions, TickerSuggestionCache

logger = logging.getLogger(__name__)

_MINUTE = 60
_HOUR = 60 * _MINUTE
_DAY = 24 * _HOUR
_MAX_ACTIVE_FETCHES = 4
_CACHE_ERRORS = (OSError, sqlite3.Error, ValueError)


def _merge(
    query: str, upstream: list[InstrumentSuggestion], local: list[InstrumentSuggestion],
) -> list[InstrumentSuggestion]:
    names = {item.ticker: item for item in local}
    candidates = {
        item.ticker: item.model_copy(update={"name": names[item.ticker].name})
        if item.ticker in names else item
        for item in upstream
    }
    for item in local:
        candidates.setdefault(item.ticker, item)
    return sorted(
        candidates.values(), key=lambda item: (
            item.ticker != query, not item.ticker.startswith(query), item.ticker not in names,
        ),
    )[:MAX_SUGGESTIONS]


class TickerSearch:
    def __init__(
        self,
        cache: TickerSuggestionCache,
        *,
        allow_fetch: Callable[[], bool],
        clock: Callable[[], float] = time,
        monotonic_clock: Callable[[], float] = monotonic,
    ) -> None:
        self.cache = cache
        self._allow_fetch = allow_fetch
        self._clock = clock
        self._monotonic = monotonic_clock
        self._pending: dict[str, asyncio.Task[InstrumentSuggestions | None]] = {}
        self._retry_after: OrderedDict[str, float] = OrderedDict()
        self._active_fetches = 0
        self._counts: Counter[str] = Counter()

    async def suggest(self, query: str, *, yahoo_only: bool = False) -> InstrumentSuggestions | None:
        prefix = normalize_suggestion_query(query)
        if is_korean_name_query(prefix):
            return InstrumentSuggestions(
                query=prefix, items=[] if yahoo_only else match_names(prefix)[:MAX_SUGGESTIONS],
                stale=False, fresh_for_seconds=5 * _MINUTE,
            )
        if prefix not in self._pending:
            self._pending[prefix] = asyncio.create_task(self._search(prefix))
        upstream = await asyncio.shield(self._pending[prefix])
        if yahoo_only:
            return upstream
        local = {item.ticker: item for item in match_tickers(prefix)}
        if can_search_english_name(prefix):
            for item in match_names(prefix):
                local.setdefault(item.ticker, item)
        if upstream is not None and local:
            return upstream.model_copy(update={"items": _merge(prefix, upstream.items, list(local.values()))})
        if upstream is None and local:
            return InstrumentSuggestions(
                query=prefix, items=_merge(prefix, [], list(local.values())),
                stale=False, fresh_for_seconds=_MINUTE,
            )
        return upstream

    async def _search(self, query: str) -> InstrumentSuggestions | None:
        try:
            return await self._resolve(query)
        finally:
            self._pending.pop(query)

    async def _resolve(self, query: str) -> InstrumentSuggestions | None:
        # Keep responses from the older ticker-only search out of the name search cache.
        cache_key = f"{'lookup' if uses_prefix_lookup(query) else 'search-v2'}:{query}"
        try:
            cached = await asyncio.to_thread(self.cache.get, cache_key, now=int(self._clock()))
        except _CACHE_ERRORS:
            self._counts["cache_read_error"] += 1
            cached = None
        now = int(self._clock())
        if cached is not None and now < cached.expires_at:
            self._counts["hit" if cached.items else "empty_hit"] += 1
            return self._response(query, cached, now=now)

        self._counts["miss"] += 1
        fresh = await self._refresh(query, cache_key)
        now = int(self._clock())
        if fresh is not None:
            return self._response(query, fresh, now=now)
        if cached is not None and cached.items and now < cached.discard_at:
            self._counts["stale_hit"] += 1
            return self._response(query, cached, now=now)
        return None

    @staticmethod
    def _response(
        query: str, entry: CachedSuggestions, *, now: int,
    ) -> InstrumentSuggestions:
        return InstrumentSuggestions(
            query=query,
            items=entry.items,
            stale=now >= entry.expires_at,
            fresh_for_seconds=max(0, entry.expires_at - now),
        )

    async def _refresh(self, query: str, cache_key: str) -> CachedSuggestions | None:
        now = self._monotonic()
        while self._retry_after and next(iter(self._retry_after.values())) <= now:
            self._retry_after.popitem(last=False)
        if query in self._retry_after:
            self._counts["upstream_backoff"] += 1
            return None
        if self._active_fetches >= _MAX_ACTIVE_FETCHES or not self._allow_fetch():
            self._counts["upstream_limited"] += 1
            return None

        self._active_fetches += 1
        self._counts["upstream_call"] += 1
        try:
            items = await asyncio.to_thread(search_ticker_suggestions, query)
        except YahooFinanceError:
            self._retry_after[query] = self._monotonic() + _MINUTE
            self._counts["upstream_error"] += 1
            return None
        finally:
            self._active_fetches -= 1

        fetched_at = int(self._clock())
        entry = CachedSuggestions(
            items=items,
            fetched_at=fetched_at,
            expires_at=fetched_at + (_DAY if items else 5 * _MINUTE),
            discard_at=fetched_at + (7 * _DAY if items else 5 * _MINUTE),
        )
        try:
            if not await asyncio.to_thread(self.cache.put, cache_key, entry):
                self._counts["oversized_results"] += 1
        except _CACHE_ERRORS:
            self._counts["cache_write_error"] += 1
        return entry

    def _clean_cache(self) -> int:
        self.cache.initialize()
        self.cache.prune(now=int(self._clock()))
        return self.cache.size_bytes()

    async def maintain(self, stop: asyncio.Event, ready: asyncio.Event) -> None:
        while not stop.is_set():
            counts = self._counts.copy()
            self._counts.clear()
            try:
                size = await asyncio.to_thread(self._clean_cache)
            except _CACHE_ERRORS:
                logger.warning("Ticker cache maintenance failed; counts=%s", dict(counts))
            else:
                log = logger.warning if counts["cache_read_error"] or counts["cache_write_error"] else logger.info
                log("Ticker cache bytes=%s counts=%s", size, dict(counts))
            finally:
                ready.set()
            try:
                await asyncio.wait_for(stop.wait(), timeout=_HOUR)
            except TimeoutError:
                continue

    async def drain(self) -> None:
        await asyncio.gather(*self._pending.values(), return_exceptions=True)
