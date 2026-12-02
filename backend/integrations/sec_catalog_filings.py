"""Read official EDGAR indexes, filing cover pages and N-CEN ETF records."""

import csv
import io
import json
import re
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from backend.schemas.catalog import ListingEvidence, exchange_code, us_symbol

_SEC = "https://www.sec.gov"
_ARCHIVES = f"{_SEC}/Archives/"
_SUBMISSIONS = "https://data.sec.gov/submissions"
_NCEN = f"{_SEC}/files/dera/data/form-n-cen-data-sets"
_INDEX_HEADER = "CIK|Company Name|Form Type|Date Filed|Filename"
_INDEX_PATH = re.compile(r"edgar/data/(\d{1,10})/(\d{10}-\d{2}-\d{6})\.txt")
_DOCUMENT_NAME = re.compile(r"[\w.-]+\.(?:htm|html)")
_STOCK_CLASS = re.compile(r"\b(?:common stock|common shares|ordinary shares)\b", re.I)
_OTHER_CLASS = re.compile(r"\b(?:warrants?|rights?|units?|notes?|debentures?|convertible)\b", re.I)
_DELIST_FORMS = {"25", "25/A", "25-NSE", "25-NSE/A"}
_COVER_FORMS = {"10-K", "10-Q", "20-F", "40-F", "8-K", "6-K"}
_MAX_BYTES = 40 * 1024 * 1024


@dataclass(frozen=True)
class DelistingFiling:
    accession: str
    form: str
    filed_on: date
    index_url: str


def parse_master_index(payload: bytes, start: date, end: date) -> tuple[DelistingFiling, ...]:
    lines = payload.decode("latin-1").splitlines()
    try:
        beginning = lines.index(_INDEX_HEADER) + 2
    except ValueError as error:
        raise ValueError("Missing EDGAR master index header") from error
    filings = {}
    for line in lines[beginning:]:
        if not line:
            continue
        _, _, form, filed, path = line.split("|")
        if form not in _DELIST_FORMS:
            continue
        filed_on = date.fromisoformat(filed)
        if not start <= filed_on <= end:
            continue
        match = _INDEX_PATH.fullmatch(path)
        if not match:
            raise ValueError("Invalid EDGAR filing path")
        cik, accession = match.groups()
        url = f"{_ARCHIVES}edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm"
        filing = DelistingFiling(accession, form, filed_on, url)
        # Exchange filings are indexed under both the issuer and the submitting exchange.
        if accession not in filings or cik.zfill(10) == accession[:10]:
            filings[accession] = filing
    return tuple(sorted(filings.values(), key=lambda item: (item.filed_on, item.accession)))


def quarter_keys(start: date, end: date) -> Iterator[tuple[int, int]]:
    first = start.year * 4 + (start.month - 1) // 3
    last = end.year * 4 + (end.month - 1) // 3
    for index in range(first, last + 1):
        yield index // 4, index % 4 + 1


def parse_cover(
    payload: bytes, issuer: str, name: str, source_url: str, filed_on: date,
) -> tuple[tuple[str, ListingEvidence], ...]:
    """Join DEI fields by context so warrant, debt and share classes stay distinct."""
    soup = BeautifulSoup(payload, "lxml")
    context_issuers = {
        str(context.get("id")): identifier.get_text(strip=True).zfill(10)
        for context in soup.find_all("xbrli:context")
        if (identifier := context.find("xbrli:identifier")) is not None
    }
    contexts: dict[str, dict[str, str]] = {}
    for tag in soup.find_all("ix:nonnumeric"):
        field = str(tag.get("name", "")).lower()
        context = str(tag.get("contextref", ""))
        if context_issuers.get(context) == issuer and field in {
            "dei:tradingsymbol", "dei:security12btitle", "dei:securityexchangename",
        }:
            contexts.setdefault(context, {})[field.split(":")[1]] = tag.get_text(" ", strip=True)
    result = []
    for fields in contexts.values():
        title = fields.get("security12btitle", "")
        symbol = us_symbol(fields.get("tradingsymbol", ""))
        venue = exchange_code(fields.get("securityexchangename", ""))
        if symbol and venue and _STOCK_CLASS.search(title) and not _OTHER_CLASS.search(title):
            result.append((title, ListingEvidence(
                "US", issuer, symbol, venue, name, "stock", filed_on, source_url,
            )))
    return tuple(result)


def _tsv(archive: zipfile.ZipFile, member: str, required: set[str]) -> list[dict[str, str]]:
    info = archive.getinfo(member)
    if info.file_size > _MAX_BYTES:
        raise ValueError(f"N-CEN table exceeds limit: {member}")
    with archive.open(info) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        if not required.issubset(rows.fieldnames or []):
            raise ValueError(f"Unexpected N-CEN schema: {member}")
        return list(rows)


def _ncen_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return datetime.strptime(value, "%d-%b-%Y").date()


def parse_ncen(payload: bytes) -> tuple[ListingEvidence, ...]:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        submissions = {row["ACCESSION_NUMBER"]: row for row in _tsv(
            archive, "SUBMISSION.tsv", {"ACCESSION_NUMBER", "FILING_DATE"},
        )}
        registrants = {row["ACCESSION_NUMBER"]: row for row in _tsv(
            archive, "REGISTRANT.tsv", {"ACCESSION_NUMBER", "CIK"},
        )}
        reports = {row["FUND_ID"]: row for row in _tsv(
            archive, "FUND_REPORTED_INFO.tsv", {"FUND_ID", "IS_ETF"},
        )}
        funds = _tsv(archive, "ETF.tsv", {"FUND_ID", "FUND_NAME"})
        exchanges = _tsv(archive, "SECURITY_EXCHANGE.tsv", {
            "FUND_ID", "FUND_EXCHANGE", "FUND_TICKER_SYMBOL",
        })
    fund_names = {row["FUND_ID"]: row["FUND_NAME"].strip() for row in funds if row["FUND_NAME"]}
    result = []
    for row in exchanges:
        fund_id = row["FUND_ID"]
        name = fund_names.get(fund_id)
        # Unit-investment-trust ETFs have the ETF table but no management-company C.3 answer.
        if not name or (fund_id in reports and reports[fund_id]["IS_ETF"] != "Y"):
            continue
        accession_match = re.match(r"\d{10}-\d{2}-\d{6}", fund_id)
        venue = exchange_code(row["FUND_EXCHANGE"] or "")
        symbol = us_symbol(row["FUND_TICKER_SYMBOL"] or "")
        if not accession_match or not venue or not symbol:
            continue
        accession = accession_match[0]
        cik = registrants.get(accession, {}).get("CIK", "").strip()
        filing = submissions.get(accession)
        if not cik.isdigit() or not filing:
            continue
        cited = f"{_ARCHIVES}edgar/data/{int(cik)}/{accession.replace('-', '')}/{accession}-index.htm"
        result.append(ListingEvidence(
            "US", cik.zfill(10), symbol, venue, name, "etf", _ncen_date(filing["FILING_DATE"]), cited,
        ))
    return tuple(result)


def parse_form25_links(payload: bytes, filing: DelistingFiling) -> tuple[str, str, str | None] | None:
    soup = BeautifulSoup(payload, "lxml")
    issuer = None
    urls = {}
    for anchor in soup.find_all("a", href=True):
        parent = anchor.parent.get_text(" ", strip=True) if anchor.parent else ""
        label = anchor.get_text(" ", strip=True).lower()
        link = urljoin(filing.index_url, str(anchor["href"]))
        address = urlsplit(link)
        if "(Subject)" in parent or (filing.form in {"25", "25/A"} and "(Filer)" in parent):
            match = re.search(r"\bCIK:\s*(\d{1,10})\b", parent)
            if match:
                issuer = match[1].zfill(10)
        if (
            address.scheme != "https" or address.netloc != "www.sec.gov"
            or not address.path.startswith("/Archives/edgar/data/")
        ):
            continue
        if "/xslf25" in address.path.lower():
            urls["form"] = link
        description = anchor.find_parent("tr")
        if description and "EX-99.25" in description.stripped_strings and label.endswith((".htm", ".html")):
            urls["notice"] = link
    if issuer and "form" in urls:
        return issuer, urls["form"], urls.get("notice")
    return None


def parse_form25_description(payload: bytes) -> tuple[str, str] | None:
    parts = list(BeautifulSoup(payload, "lxml").stripped_strings)
    title = next((parts[i - 1] for i, part in enumerate(parts) if i and
                  part.strip("() ").lower() == "description of class of securities"), "")
    text = " ".join(parts)
    match = re.search(r"Exchange:\s*(.*?)\s+\(Exact name", text, re.I | re.S)
    venue = exchange_code(match[1]) if match else None
    return (venue, title) if venue and title else None


def effective_delisting_date(payload: bytes) -> date | None:
    text = " ".join(BeautifulSoup(payload, "lxml").stripped_strings)
    match = re.search(
        r"(?:remov\w*|delist\w*)[^.]{0,240}?"
        r"(?:on|effective)\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})", text, re.I,
    )
    if match:
        try:
            return datetime.strptime(match[1], "%B %d, %Y").date()
        except ValueError:
            return None
    return None


def security_title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.split(r",?\s+\$[\d.]+\s+par value", title.lower())[0])


class SecFilings:
    def __init__(self, session: requests.Session) -> None:
        self.session = session
        self._next_request = 0.0

    def get(self, url: str, *, missing_ok: bool = False) -> bytes | None:
        sleep(max(0.0, self._next_request - monotonic()))
        self._next_request = monotonic() + 0.5
        with self.session.get(url, timeout=(4, 10), stream=True, allow_redirects=False) as response:
            if missing_ok and response.status_code == 404:
                return None
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError(f"Unexpected EDGAR response: {response.status_code}")
            data = bytearray()
            for chunk in response.iter_content(64 * 1024):
                data.extend(chunk)
                if len(data) > _MAX_BYTES:
                    raise ValueError("EDGAR file exceeds size limit")
        return bytes(data)

    def index(self, year: int, quarter: int, start: date, today: date) -> tuple[DelistingFiling, ...]:
        payload = self.get(f"{_ARCHIVES}edgar/full-index/{year}/QTR{quarter}/master.idx")
        return parse_master_index(payload or b"", start, today)

    def funds(self, year: int, quarter: int) -> tuple[ListingEvidence, ...] | None:
        payload = self.get(f"{_NCEN}/{year}q{quarter}_ncen.zip", missing_ok=True)
        return parse_ncen(payload) if payload else None

    def covers(
        self, issuer: str, cutoff: date, *, history: bool = False,
    ) -> tuple[tuple[str, ListingEvidence], ...]:
        payload = self.get(f"{_SUBMISSIONS}/CIK{issuer}.json", missing_ok=True)
        if payload is None:
            return ()
        record = json.loads(payload)
        recent = record["filings"]["recent"]
        name = record["name"]
        columns = ("form", "filingDate", "accessionNumber", "primaryDocument")
        rows = zip(*(recent[column] for column in columns), strict=True)
        remaining = 3 if history else 2
        for form, day, accession, filename in rows:
            filed = date.fromisoformat(day)
            forms = _COVER_FORMS if history else _COVER_FORMS - {"8-K", "6-K"}
            if filed > cutoff or form not in forms or not _DOCUMENT_NAME.fullmatch(filename):
                continue
            if cutoff - filed > timedelta(days=540):
                break
            url = f"{_ARCHIVES}edgar/data/{int(issuer)}/{accession.replace('-', '')}/{filename}"
            candidates = parse_cover(self.get(url, missing_ok=True) or b"", issuer, name, url, filed)
            if candidates:
                return candidates
            remaining -= 1
            if not remaining:
                break
        return ()


@contextmanager
def sec_filings(contact: str) -> Iterator[SecFilings]:
    with requests.Session() as session:
        session.headers["User-Agent"] = f"GiftTax Catalog/1.0 {contact}"
        yield SecFilings(session)
