"""Serve ticker suggestions with on-demand refresh and a local disk cache."""

import asyncio
import logging
import sqlite3
from collections import Counter, OrderedDict
from collections.abc import Callable
from time import monotonic, time

from backend.integrations.scraper.yahoo import YahooFinanceError
from backend.schemas.instruments import InstrumentSuggestions
from backend.services.ticker_suggestions import (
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

    async def suggest(self, query: str) -> InstrumentSuggestions | None:
        prefix = normalize_suggestion_query(query)
        if prefix not in self._pending:
            self._pending[prefix] = asyncio.create_task(self._search(prefix))
        return await asyncio.shield(self._pending[prefix])

    async def _search(self, query: str) -> InstrumentSuggestions | None:
        try:
            return await self._resolve(query)
        finally:
            self._pending.pop(query)

    async def _resolve(self, query: str) -> InstrumentSuggestions | None:
        try:
            cached = await asyncio.to_thread(self.cache.get, query, now=int(self._clock()))
        except _CACHE_ERRORS:
            self._counts["cache_read_error"] += 1
            cached = None
        now = int(self._clock())
        if cached is not None and now < cached.expires_at:
            self._counts["hit" if cached.items else "empty_hit"] += 1
            return self._response(query, cached, now=now)

        self._counts["miss"] += 1
        fresh = await self._refresh(query)
        now = int(self._clock())
        if fresh is not None:
            return self._response(query, fresh, now=now)
        if cached is not None and cached.items and now < cached.discard_at:
            self._counts["stale_hit"] += 1
            return self._response(query, cached, now=now)
        return None

    @staticmethod
    def _response(query: str, entry: CachedSuggestions, *, now: int) -> InstrumentSuggestions:
        return InstrumentSuggestions(
            query=query,
            items=entry.items,
            stale=now >= entry.expires_at,
            fresh_for_seconds=max(0, entry.expires_at - now),
        )

    async def _refresh(self, query: str) -> CachedSuggestions | None:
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
            if not await asyncio.to_thread(self.cache.put, query, entry):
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
