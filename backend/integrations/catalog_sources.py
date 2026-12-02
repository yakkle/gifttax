"""Download and parse the SEC EDGAR and Japan FSA EDINET public inventories."""

import csv
import hashlib
import io
import json
import re
import zipfile
from collections.abc import Callable

import requests

from backend.schemas.catalog import CatalogMarket, SourceInventory, SourceRecord

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
EDINET_BASE = "https://disclosure2dl.edinet-fsa.go.jp/searchdocument/codelist"
EDINET_ISSUERS = f"{EDINET_BASE}/Edinetcode.zip"
EDINET_FUNDS = f"{EDINET_BASE}/Fundcode.zip"
MARKET_SOURCES: dict[CatalogMarket, tuple[str, ...]] = {
    "US": ("sec_tickers",),
    "JP": ("edinet_issuers", "edinet_funds"),
}
_FILE_LIMIT = 16 * 1024 * 1024


def fetch_market(market: CatalogMarket, *, contact: str) -> tuple[SourceInventory, ...]:
    with requests.Session() as session:
        session.headers["User-Agent"] = "GiftTax Catalog/1.0"
        if market == "US":
            session.headers["User-Agent"] += f" {contact}"
            return (_inventory(session, "sec_tickers", SEC_TICKERS_URL, parse_sec, minimum=1000),)
        return (
            _inventory(session, "edinet_issuers", EDINET_ISSUERS, parse_edinet_issuers, minimum=1000),
            _inventory(session, "edinet_funds", EDINET_FUNDS, parse_edinet_funds, minimum=100),
        )


def _inventory(
    session: requests.Session,
    source: str,
    url: str,
    parse: Callable[[bytes], tuple[SourceRecord, ...]],
    *,
    minimum: int,
) -> SourceInventory:
    with session.get(url, stream=True, timeout=(5, 15), allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError(f"Unexpected download response for {source}: {response.status_code}")
        payload = bytearray()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            payload.extend(chunk)
            if len(payload) > _FILE_LIMIT:
                raise ValueError(f"Download exceeds size limit for {source}")
    records = parse(bytes(payload))
    if len(records) < minimum or len({record.source_key for record in records}) != len(records):
        raise ValueError(f"Invalid row count or duplicate identifiers for {source}")
    return SourceInventory(source, url, hashlib.sha256(payload).hexdigest(), records)


def parse_sec(payload: bytes) -> tuple[SourceRecord, ...]:
    document = json.loads(payload)
    if (
        not isinstance(document, dict)
        or document.get("fields") != ["cik", "name", "ticker", "exchange"]
        or not isinstance(document.get("data"), list)
    ):
        raise ValueError("Unexpected SEC file schema")
    records = []
    for row in document["data"]:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("Unexpected SEC row schema")
        cik, name, symbol, exchange = row
        if (
            type(cik) is not int
            or not 0 < cik < 10**10
            or not isinstance(name, str)
            or not isinstance(symbol, str)
            or (exchange is not None and not isinstance(exchange, str))
        ):
            raise ValueError("Invalid SEC row")
        exchange = exchange.strip() if exchange else ""
        if not exchange or exchange.upper() == "OTC":
            continue
        symbol = symbol.strip()
        if not name.strip() or not symbol:
            raise ValueError("Invalid SEC listing")
        issuer = f"{cik:010d}"
        records.append(SourceRecord(
            f"{issuer}:{exchange}:{symbol}", symbol, name.strip(),
            issuer_id=issuer, english_name=name.strip(), exchange=exchange,
        ))
    return tuple(records)


def _edinet_table(payload: bytes, member: str, columns: tuple[str, ...]) -> list[dict[str, str]]:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        files = archive.infolist()
        if len(files) != 1 or files[0].filename != member or files[0].file_size > _FILE_LIMIT:
            raise ValueError("Unexpected EDINET archive")
        csv_text = archive.read(files[0]).decode("cp932")
    reader = csv.reader(io.StringIO(csv_text, newline=""), strict=True)
    summary = next(reader, [])
    header = next(reader, [])
    if (
        len(summary) != 4 or summary[0] != "ダウンロード実行日" or summary[2] != "件数"
        or not re.fullmatch(r"[0-9]+件", summary[3])
        or len(set(header)) != len(header) or not set(columns).issubset(header)
    ):
        raise ValueError("Unexpected EDINET file schema")
    rows = []
    for row in reader:
        if len(row) != len(header):
            raise ValueError("Unexpected EDINET row width")
        rows.append(dict(zip(header, (item.strip() for item in row), strict=True)))
    if len(rows) != int(summary[3][:-1]):
        raise ValueError("EDINET row count differs from the file header")
    return rows


def parse_edinet_issuers(payload: bytes) -> tuple[SourceRecord, ...]:
    rows = _edinet_table(payload, "EdinetcodeDlInfo.csv", (
        "ＥＤＩＮＥＴコード", "提出者種別", "上場区分", "提出者名", "提出者名（英字）",
        "証券コード", "提出者法人番号",
    ))
    records = []
    for row in rows:
        if row["上場区分"] != "上場" or not (symbol := row["証券コード"]):
            continue
        key, name, issuer = row["ＥＤＩＮＥＴコード"], row["提出者名"], row["提出者法人番号"]
        if (
            not re.fullmatch(r"[0-9A-Z]{5}", symbol)
            or not re.fullmatch(r"E[0-9]{5}", key) or not name
            or (issuer and not re.fullmatch(r"[0-9]{13}", issuer))
        ):
            raise ValueError("Invalid EDINET issuer listing")
        records.append(SourceRecord(
            key, symbol, name, issuer_id=issuer or None, english_name=row["提出者名（英字）"] or None,
            reported_type=row["提出者種別"] or None,
        ))
    return tuple(records)


def parse_edinet_funds(payload: bytes) -> tuple[SourceRecord, ...]:
    rows = _edinet_table(payload, "FundcodeDlInfo.csv", (
        "ファンドコード", "証券コード", "ファンド名", "特定有価証券区分名", "ＥＤＩＮＥＴコード",
    ))
    records = []
    for row in rows:
        if not (symbol := row["証券コード"]):
            continue
        key, name, issuer = row["ファンドコード"], row["ファンド名"], row["ＥＤＩＮＥＴコード"]
        if (
            not re.fullmatch(r"[0-9A-Z]{5}", symbol) or not re.fullmatch(r"[A-Z][0-9]{5}", key)
            or not name or (issuer and not re.fullmatch(r"E[0-9]{5}", issuer))
        ):
            raise ValueError("Invalid EDINET fund listing")
        records.append(SourceRecord(
            key, symbol, name, issuer_id=issuer or None, reported_type=row["特定有価証券区分名"] or None,
        ))
    return tuple(records)
