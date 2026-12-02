"""Verify stock/ETF identity and backfill exchange removals from public filings."""

import asyncio
import logging
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from backend.integrations.sec_catalog_filings import (
    DelistingFiling,
    SecFilings,
    effective_delisting_date,
    parse_form25_description,
    parse_form25_links,
    quarter_keys,
    sec_filings,
    security_title_key,
)
from backend.schemas.catalog import ListingEvidence
from backend.services.catalog_evidence_seed import REVIEWED_FILINGS
from backend.storage.catalog_listings import ListingRepository
from backend.storage.instrument_catalog import CatalogDatabase

logger = logging.getLogger(__name__)
_KOREA = ZoneInfo("Asia/Seoul")
_MAX_DELISTINGS = 8
_MAX_ISSUERS = 16
_RETRY = 15 * 60
_IDLE = 6 * 60 * 60
type EvidenceBatch = tuple[str, tuple[ListingEvidence, ...], bool]


def confirm_delisting(
    sec: SecFilings, filing: DelistingFiling, known_funds: tuple[ListingEvidence, ...],
) -> tuple[ListingEvidence, ...]:
    payload = sec.get(filing.index_url, missing_ok=True)
    if payload is None:
        payload = sec.get(filing.index_url + "l", missing_ok=True)
    links = parse_form25_links(payload or b"", filing)
    if not links:
        return ()
    issuer, form_url, notice_url = links
    description = parse_form25_description(sec.get(form_url, missing_ok=True) or b"")
    if not description:
        return ()
    venue, title = description
    is_amendment = filing.form.endswith("/A")
    if notice_url:
        effective = effective_delisting_date(sec.get(notice_url, missing_ok=True) or b"")
    else:
        # Rule 12d2-2(d)(1). Rule (a) notices with an explicit date take precedence.
        effective = None if is_amendment else filing.filed_on + timedelta(days=10)
    if effective is None and not is_amendment:
        return ()
    if effective and not filing.filed_on <= effective <= filing.filed_on + timedelta(days=120):
        return ()

    class_key = security_title_key(title)
    match = {
        item.symbol: item for item in known_funds
        if item.issuer_id == issuer and item.exchange == venue
        and security_title_key(item.name) == class_key and item.observed_on < filing.filed_on
    }
    if not match:
        match = {
            item.symbol: item
            for covered_title, item in sec.covers(issuer, filing.filed_on, history=True)
            if item.exchange == venue and security_title_key(covered_title) == class_key
        }
    if len(match) != 1:
        return ()
    item = next(iter(match.values()))
    if effective and item.observed_on >= effective:
        return ()
    return (replace(
        item, delisted_on=effective, delisting_url=notice_url or form_url,
        delisting_filed_on=filing.filed_on, withdrawn=is_amendment and effective is None,
    ),)


class FilingRefresh:
    def __init__(self, repository: ListingRepository, contact: str) -> None:
        self.repository = repository
        self.contact = contact
        self.indexes: dict[tuple[int, int], tuple[DelistingFiling, ...]] = {}
        self.index_day: date | None = None

    def run(self, stopped: Callable[[], bool]) -> tuple[bool, bool]:
        today = datetime.now(_KOREA).date()
        start = today - relativedelta(years=1)
        checked = self.repository.check_dates()
        changed = False
        if self.index_day != today:
            self.indexes.clear()
            self.index_day = today
        pending = False
        cutoff = (today - timedelta(days=180)).isoformat()
        issuers = [
            cik for cik in self.repository.us_issuers() if checked.get(f"cover:{cik}", "") < cutoff
        ]
        with sec_filings(self.contact) as sec:
            for label, batches in (
                ("N-CEN", self.fund_batches(sec, start, today, checked)),
                ("Form 25", self.delisting_batches(sec, start, today, checked)),
                ("stock covers", self.stock_batches(sec, today, issuers)),
            ):
                if stopped():
                    break
                try:
                    for key, items, more in batches:
                        self.repository.record(((key, items),), checked_on=today)
                        changed = True
                        pending |= more
                        if stopped():
                            break
                except Exception:
                    pending = True
                    logger.exception("Catalog filing verification failed for %s", label)
        if changed:
            logger.info("Catalog filing evidence updated on %s", today)
        return changed, pending

    @staticmethod
    def fund_batches(
        sec: SecFilings, start: date, today: date, checked: dict[str, str],
    ) -> Iterator[EvidenceBatch]:
        for year, quarter in reversed(tuple(quarter_keys(start, today))):
            key = f"ncen:{year}:{quarter}"
            quarter_end_month = (quarter - 1) * 3 + 1
            if date(year, quarter_end_month, 1) + relativedelta(months=3) > today:
                continue
            if key not in checked:
                funds = sec.funds(year, quarter)
                if funds is not None:
                    yield key, funds, False

    def delisting_batches(
        self, sec: SecFilings, start: date, today: date, checked: dict[str, str],
    ) -> Iterator[EvidenceBatch]:
        filings = {}
        for key in quarter_keys(start, today):
            if key not in self.indexes:
                self.indexes[key] = sec.index(*key, start, today)
            filings.update((item.accession, item) for item in self.indexes[key])
        unresolved_before = (today - timedelta(days=30)).isoformat()
        pending = [
            item for item in sorted(filings.values(), key=lambda x: (x.filed_on, x.accession))
            if f"form25:{item.accession}" not in checked
            and checked.get(f"unresolved25:{item.accession}", "") < unresolved_before
        ]
        known_funds = self.repository.funds()
        for filing in pending[:_MAX_DELISTINGS]:
            result = confirm_delisting(sec, filing, known_funds)
            check = "form25" if result else "unresolved25"
            yield f"{check}:{filing.accession}", result, len(pending) > _MAX_DELISTINGS

    @staticmethod
    def stock_batches(sec: SecFilings, today: date, issuers: list[str]) -> Iterator[EvidenceBatch]:
        for issuer in issuers[:_MAX_ISSUERS]:
            covers = sec.covers(issuer, today)
            yield (
                f"cover:{issuer}", tuple(item for _, item in covers), len(issuers) > _MAX_ISSUERS,
            )


async def maintain_catalog_evidence(
    database: CatalogDatabase, stop: asyncio.Event, *, contact: str,
) -> None:
    worker = FilingRefresh(ListingRepository(database), contact)
    initialized = False
    while not stop.is_set():
        timeout = _RETRY
        try:
            if not initialized:
                await asyncio.to_thread(database.initialize)
                await asyncio.to_thread(
                    worker.repository.record, (("reviewed:1", REVIEWED_FILINGS),),
                    checked_on=datetime.now(_KOREA).date(),
                )
                await asyncio.to_thread(database.backup)
                initialized = True
            changed, pending = await asyncio.to_thread(worker.run, stop.is_set)
            if changed:
                await asyncio.to_thread(database.backup)
            timeout = _RETRY if pending else _IDLE
        except Exception:
            logger.exception("Catalog filing verification failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=timeout)
        except TimeoutError:
            continue
