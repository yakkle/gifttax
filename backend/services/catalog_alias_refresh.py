"""Synchronize Korean aliases independently from source and evidence collection."""

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from backend.integrations.wikidata_catalog import EXCHANGES, fetch_aliases
from backend.schemas.catalog import CatalogAliasEvidence
from backend.storage.catalog_aliases import replace_alias_batch
from backend.storage.catalog_listings import ListingRepository
from backend.storage.instrument_catalog import CatalogDatabase

logger = logging.getLogger(__name__)
_SEOUL = ZoneInfo("Asia/Seoul")
_RETRY = 15 * 60

# Keep issuer IDs in curated entries so a reused ticker cannot inherit the previous name.
_CURATED = (
    ("US", "NASDAQ", "0000050863", "INTC", "인텔", ("인텔 코퍼레이션",)),
    ("US", "NASDAQ", "0000320193", "AAPL", "애플", ("애플 컴퓨터",)),
    ("US", "NASDAQ", "0001045810", "NVDA", "엔비디아", ()),
    ("US", "NASDAQ", "0000789019", "MSFT", "마이크로소프트", ("마소",)),
    ("US", "NASDAQ", "0001018724", "AMZN", "아마존", ("아마존닷컴",)),
    ("US", "NASDAQ", "0001652044", "GOOGL", "알파벳 클래스 A", ("구글", "알파벳 A")),
    ("US", "NASDAQ", "0001652044", "GOOG", "알파벳 클래스 C", ("구글", "알파벳 C")),
    ("US", "NYSE", "0001477333", "NET", "클라우드플레어", ("클플",)),
    ("US", "NYSE", "0000753308", "NEE", "넥스트에라 에너지", ()),
    ("US", "NYSE", "0001067983", "BRK-B", "버크셔 해서웨이 클래스 B", ("버크셔 B",)),
    ("US", "Cboe US", "0002078265", "INT", "코기 인텔 2배 ETF", ("인텔 2배", "인텔 레버리지")),
    ("US", "NASDAQ", "0001067839", "QQQ", "인베스코 QQQ 트러스트", ("큐큐큐", "나스닥 100")),
    ("JP", "Tokyo", "1180301018771", "7203.T", "도요타자동차", ("도요타", "토요타")),
    ("JP", "Tokyo", "G02925", "1306.T", "노무라 토픽스 ETF", ("토픽스",)),
)


def alias_window(now: datetime) -> tuple[datetime, datetime]:
    local = now.astimezone(_SEOUL)
    monday = local.date() - timedelta(days=local.weekday())
    slot = datetime.combine(monday, time(9, 30), _SEOUL)
    if local < slot:
        slot -= timedelta(weeks=1)
    return slot, slot + timedelta(weeks=1)


def refresh_aliases(
    database: CatalogDatabase, *, contact: str, slot: date, stopped: Callable[[], bool],
) -> tuple[bool, bool]:
    checked = ListingRepository(database).check_dates()
    changed, retry = False, False
    for exchange in EXCHANGES:
        if stopped():
            break
        key = f"wikidata:{exchange.item}"
        if checked.get(key, "") >= slot.isoformat():
            continue
        try:
            aliases = fetch_aliases(exchange, contact=contact)
            saved = replace_alias_batch(
                database, "wikidata", key, aliases, slot, market=exchange.market, exchange=exchange.name,
            )
            changed |= saved
            if saved:
                logger.info("Wikidata alias refresh for %s retained %d labels", exchange.name, len(aliases))
        except Exception:
            retry = True
            logger.exception("Wikidata alias refresh failed for %s", exchange.name)
    return changed, retry


async def maintain_catalog_aliases(
    database: CatalogDatabase, stop: asyncio.Event, *, contact: str,
) -> None:
    initialized, backup_pending = False, False
    while not stop.is_set():
        latest, upcoming = alias_window(datetime.now(_SEOUL))
        retry = False
        try:
            if not initialized:
                await asyncio.to_thread(database.initialize)
                aliases = tuple(
                    CatalogAliasEvidence(market, exchange, issuer, ticker, name, name == primary)
                    for market, exchange, issuer, ticker, primary, names in _CURATED
                    for name in (primary, *names)
                )
                backup_pending = await asyncio.to_thread(
                    replace_alias_batch, database, "manual", "manual-aliases", aliases, date(2026, 12, 2),
                )
                initialized = True
            changed, retry = await asyncio.to_thread(
                refresh_aliases, database, contact=contact, slot=latest.date(), stopped=stop.is_set,
            )
            backup_pending |= changed
            if backup_pending:
                await asyncio.to_thread(database.backup)
                backup_pending = False
        except Exception:
            retry = True
            logger.exception("Catalog alias maintenance failed")
        timeout = max(0, upcoming.timestamp() - datetime.now(_SEOUL).timestamp())
        if retry:
            timeout = min(timeout, _RETRY)
        try:
            await asyncio.wait_for(stop.wait(), timeout=timeout)
        except TimeoutError:
            continue
