"""Refresh the latest scheduled source inventories and keep a recoverable SQLite backup."""

import asyncio
import logging
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from backend.integrations.catalog_sources import MARKET_SOURCES, fetch_market
from backend.storage.instrument_catalog import CatalogDatabase

logger = logging.getLogger(__name__)

_SEOUL = ZoneInfo("Asia/Seoul")
_REFRESH_TIMES = (time(9, 15), time(19, 15))
_RETRY_SECONDS = 15 * 60


def refresh_window(now: datetime) -> tuple[datetime, datetime]:
    local = now.astimezone(_SEOUL)
    day = local.date()
    slots = (
        datetime.combine(day - timedelta(days=1), _REFRESH_TIMES[-1], _SEOUL),
        *(datetime.combine(day, slot, _SEOUL) for slot in _REFRESH_TIMES),
        datetime.combine(day + timedelta(days=1), _REFRESH_TIMES[0], _SEOUL),
    )
    return max(slot for slot in slots if slot <= local), min(slot for slot in slots if slot > local)


def refresh_due_markets(
    database: CatalogDatabase, *, contact: str, scheduled_at: int, now: datetime,
) -> tuple[bool, bool]:
    updated, retry = False, False
    for market, sources in MARKET_SOURCES.items():
        try:
            last_refresh = database.last_refresh(market)
            if last_refresh is not None and last_refresh >= scheduled_at:
                continue
            inventories = fetch_market(market, contact=contact)
            if tuple(inventory.source for inventory in inventories) != sources:
                raise ValueError(f"Missing or unexpected sources for {market}")
            applied = database.apply_market(
                market, inventories, scheduled_at=scheduled_at, checked_at=int(now.timestamp()),
            )
            if applied:
                updated = True
                logger.info(
                    "Catalog refreshed for %s at slot %d, rows %s",
                    market, scheduled_at, {item.source: len(item.records) for item in inventories},
                )
        except Exception:
            retry = True
            logger.exception("Catalog refresh failed for %s at slot %d", market, scheduled_at)
    return updated, retry


async def maintain_catalog(
    database: CatalogDatabase, stop: asyncio.Event, *, contact: str,
) -> None:
    initialized, backup_pending = False, False
    while not stop.is_set():
        now = datetime.now(UTC)
        latest, upcoming = refresh_window(now)
        retry = False
        try:
            if not initialized:
                await asyncio.to_thread(database.initialize)
                backup_pending = await asyncio.to_thread(database.last_refresh) is not None
                initialized = True
            updated, retry = await asyncio.to_thread(
                refresh_due_markets, database, contact=contact,
                scheduled_at=int(latest.timestamp()), now=now,
            )
            backup_pending |= updated
            if backup_pending:
                await asyncio.to_thread(database.backup)
                backup_pending = False
        except Exception:
            retry = True
            logger.exception("Catalog storage maintenance failed")
        timeout = max(0, upcoming.timestamp() - datetime.now(UTC).timestamp())
        if retry:
            timeout = min(timeout, _RETRY_SECONDS)
        try:
            await asyncio.wait_for(stop.wait(), timeout=timeout)
        except TimeoutError:
            continue
