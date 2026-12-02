from dataclasses import replace
from datetime import date
from io import BytesIO
from zipfile import ZipFile

from sqlalchemy import select

from backend.integrations.sec_catalog_filings import (
    parse_cover,
    parse_master_index,
    parse_ncen,
    quarter_keys,
)
from backend.schemas.catalog import ListingEvidence, SourceInventory, SourceRecord
from backend.services.catalog_evidence import confirm_delisting
from backend.storage.catalog_listings import ListingRepository
from backend.storage.instrument_catalog import CatalogDatabase
from backend.storage.models import CatalogListing

OCT_20 = date(2026, 10, 20)
NOV_02 = date(2026, 11, 2)
CIK = "0000915840"
SEC = "https://www.sec.gov/Archives/edgar/data"


def test_master_index_limits_history_and_deduplicates_exchange_and_issuer():
    index = b"""Description: Master Index
CIK|Company Name|Form Type|Date Filed|Filename
--------------------------------------------------
915840|BEAZER HOMES USA INC|25-NSE|2026-10-20|edgar/data/915840/0000876661-26-000851.txt
876661|NEW YORK STOCK EXCHANGE LLC|25-NSE|2026-10-20|edgar/data/876661/0000876661-26-000851.txt
915840|EXPIRED FILING|25|2025-10-19|edgar/data/915840/0000915840-25-000001.txt
915840|BEAZER HOMES USA INC|8-K|2026-10-20|edgar/data/915840/0000915840-26-000001.txt
"""
    start = date(2025, 10, 20)
    filing, = parse_master_index(index, start, OCT_20)
    assert filing.index_url == f"{SEC}/876661/000087666126000851/0000876661-26-000851-index.htm"
    assert list(quarter_keys(start, OCT_20)) == [
        (2025, 4), (2026, 1), (2026, 2), (2026, 3), (2026, 4),
    ]


def cover(issuer: str, context: str, title: str, symbol: str) -> str:
    return f"""
        <xbrli:context id='{context}'><xbrli:entity>
          <xbrli:identifier>{issuer}</xbrli:identifier>
        </xbrli:entity></xbrli:context>
        <ix:nonNumeric contextRef='{context}' name='dei:TradingSymbol'>{symbol}</ix:nonNumeric>
        <ix:nonNumeric contextRef='{context}' name='dei:Security12bTitle'>{title}</ix:nonNumeric>
        <ix:nonNumeric contextRef='{context}' name='dei:SecurityExchangeName'>NYSE</ix:nonNumeric>
    """


def test_cover_does_not_classify_debt_or_another_registrants_shares():
    payload = (
        cover(CIK, "stock", "Common Stock, $0.001 par value", "BZH")
        + cover(CIK, "notes", "Senior Notes due 2030", "BZH30")
        + cover(CIK, "warrants", "Warrants to acquire common stock", "BZHW")
        + cover("0000000002", "other", "Common Stock", "OTHER")
    ).encode()
    (title, listing), = parse_cover(payload, CIK, "Beazer Homes", SEC, OCT_20)
    assert (title, listing.symbol, listing.exchange, listing.asset_type) == (
        "Common Stock, $0.001 par value", "BZH", "NYSE", "stock",
    )


def ncen_archive() -> bytes:
    accession = "0001067839-26-000001"
    fund = f"{accession}0001067839S000000001"
    rejected = f"{accession}0001067839S000000002"
    files = {
        "SUBMISSION.tsv": f"ACCESSION_NUMBER\tFILING_DATE\n{accession}\t01-JUN-2026\n",
        "REGISTRANT.tsv": f"ACCESSION_NUMBER\tCIK\n{accession}\t1067839\n",
        "FUND_REPORTED_INFO.tsv": f"FUND_ID\tIS_ETF\n{fund}\tY\n{rejected}\tN\n",
        "ETF.tsv": f"FUND_ID\tFUND_NAME\n{fund}\tExample ETF\n{rejected}\tExample ETMF\n",
        "SECURITY_EXCHANGE.tsv": (
            f"FUND_ID\tFUND_EXCHANGE\tFUND_TICKER_SYMBOL\n{fund}\tNASDAQ\tQQQ\n"
            f"{rejected}\tNASDAQ\tBAD\n"
        ),
    }
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return output.getvalue()


def test_ncen_validates_etf_type_then_joins_ticker_exchange_and_cik_by_fund_id():
    fund, = parse_ncen(ncen_archive())
    assert (fund.symbol, fund.exchange, fund.issuer_id, fund.observed_on) == (
        "QQQ", "NASDAQ", "0001067839", date(2026, 6, 1),
    )


def test_form_25_prefers_notice_date_and_requires_an_exact_issuer_exchange_class_match():
    filing, = parse_master_index(
        b"CIK|Company Name|Form Type|Date Filed|Filename\n----\n"
        b"876661|NYSE LLC|25-NSE|2026-10-20|edgar/data/876661/0000876661-26-000851.txt",
        OCT_20, OCT_20,
    )
    form = "/Archives/edgar/data/876661/000087666126000851/xslF25X02/primary_doc.xml"
    notice = "/Archives/edgar/data/876661/000087666126000851/ruleprovisionnotice.htm"
    index = f"""
        <div>BEAZER HOMES USA INC (Subject) CIK: <a href='/search'>{CIK}</a></div>
        <table><tr><td><a href='{form}'>primary_doc.html</a></td><td>25-NSE</td></tr>
        <tr><td><a href='{notice}'>ruleprovisionnotice.htm</a></td><td>EX-99.25</td></tr></table>
    """.encode()

    class Sec:
        def get(self, url, **kwargs):
            if url == filing.index_url:
                return index
            if url.endswith(form):
                return (b"<p>Exchange: NEW YORK STOCK EXCHANGE LLC</p><p>(Exact name of Issuer)</p>"
                        b"<p>Common Stock</p><p>(Description of class of securities)</p>")
            assert url.endswith(notice)
            return b"remove the entire class from listing at the opening of business on November 02, 2026"

        def covers(self, issuer, cutoff, **kwargs):
            assert (issuer, cutoff) == (CIK, OCT_20)
            return parse_cover(cover(CIK, "shares", "Common Stock", "BZH").encode(), CIK, "Beazer", SEC, OCT_20)

    item, = confirm_delisting(Sec(), filing, ())
    assert (item.symbol, item.delisted_on, item.delisting_filed_on) == ("BZH", NOV_02, OCT_20)


def test_inventory_removal_preserves_dates_and_reused_ticker_has_a_distinct_id(tmp_path):
    database = CatalogDatabase(tmp_path / "catalog.sqlite3")
    database.initialize()
    repository = ListingRepository(database)
    old = ListingEvidence("US", CIK, "ABC", "NYSE", "First company", "stock", OCT_20, SEC)
    repository.record((("old", (old,)),), checked_on=OCT_20)
    current = replace(old, issuer_id="0000000002", name="Second company", observed_on=NOV_02)
    repository.record((("new", (current,)),), checked_on=NOV_02)
    other = SourceRecord("other", "ABC", "Second company", issuer_id=current.issuer_id, exchange="NYSE")
    snapshot = SourceInventory("sec_tickers", SEC, "a" * 64, (other,))
    database.apply_market("US", (snapshot,), scheduled_at=1, checked_at=1793660000)
    with database.session() as session:
        retired, active = list(session.scalars(select(CatalogListing).order_by(CatalogListing.first_seen_on)))
        assert retired.listing_id != active.listing_id
        assert retired.missing_since is not None and retired.delisted_on is None
        assert active.missing_since is None

    removal = replace(old, delisted_on=NOV_02, delisting_filed_on=OCT_20, delisting_url=SEC)
    repository.record((("notice", (removal,)),), checked_on=OCT_20)
    withdrawal = replace(
        old, withdrawn=True, delisting_filed_on=date(2026, 10, 25), delisting_url=SEC,
    )
    repository.record((("amendment", (withdrawal,)),), checked_on=NOV_02)
    repository.record((("late-old-notice", (removal,)),), checked_on=NOV_02)
    with database.session() as session:
        retired = session.scalar(select(CatalogListing).where(CatalogListing.issuer_id == CIK))
        assert retired is not None and retired.delisted_on is None
        assert retired.delisting_filed_on == "2026-10-25"
    database.dispose()
