import csv
import hashlib
import io
import json
import zipfile

import pytest
import requests

from backend.integrations import catalog_sources as sources
from backend.schemas.catalog import SourceRecord

SEC_FIELDS = ["cik", "name", "ticker", "exchange"]
ISSUER_COLUMNS = (
    "ＥＤＩＮＥＴコード", "提出者種別", "上場区分", "提出者名", "提出者名（英字）",
    "証券コード", "提出者法人番号",
)
FUND_COLUMNS = ("ファンドコード", "証券コード", "ファンド名", "特定有価証券区分名", "ＥＤＩＮＥＴコード")


def edinet_archive(name, columns, rows, *, declared_count=None):
    content = io.StringIO(newline="")
    writer = csv.writer(content)
    count = len(rows) if declared_count is None else declared_count
    writer.writerow(["ダウンロード実行日", "2026年12月01日現在", "件数", f"{count}件"])
    writer.writerow(columns)
    writer.writerows(rows)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, content.getvalue().encode("cp932"))
    return output.getvalue()


def test_sec_retains_issuer_and_exchange_and_excludes_unlisted():
    payload = json.dumps({
        "fields": SEC_FIELDS,
        "data": [
            [320193, "Apple Inc.", "AAPL", "Nasdaq"],
            [1067983, "Berkshire Hathaway", "BRK-B", "NYSE"],
            [987654, "OTC corporation", "OTCA", "OTC"],
            [432111, "Unlisted corporation", "UNLS", None],
        ],
    }).encode()
    rows = sources.parse_sec(payload)
    assert rows == (
        SourceRecord(
            "0000320193:Nasdaq:AAPL", "AAPL", "Apple Inc.",
            issuer_id="0000320193", english_name="Apple Inc.", exchange="Nasdaq",
        ),
        SourceRecord(
            "0001067983:NYSE:BRK-B", "BRK-B", "Berkshire Hathaway",
            issuer_id="0001067983", english_name="Berkshire Hathaway", exchange="NYSE",
        ),
    )


@pytest.mark.parametrize("payload", [
    b"<html>Not a data file</html>",
    b'{"fields":["ticker","name"],"data":[]}',
    b'{"fields":["cik","name","ticker","exchange"],"data":[[true,"Apple","AAPL","Nasdaq"]]}',
])
def test_sec_rejects_a_bad_response(payload):
    with pytest.raises(ValueError):
        sources.parse_sec(payload)


def test_edinet_stores_original_codes_without_inventing_venue_or_product_type():
    issuers = edinet_archive("EdinetcodeDlInfo.csv", ISSUER_COLUMNS, [
        ["E02144", "内国法人・組合", "上場", "トヨタ自動車株式会社", "TOYOTA MOTOR CORPORATION",
         "72030", "1180301018771"],
        ["E00001", "内国法人・組合", "非上場", "提出者", "", "", ""],
    ])
    funds = edinet_archive("FundcodeDlInfo.csv", FUND_COLUMNS, [
        ["G01234", "13060", "ＴＯＰＩＸ連動型上場投信", "内国投資信託受益証券", "E12422"],
        ["G01235", "", "証券コードなし", "内国投資信託受益証券", "E12422"],
    ])
    toyota, = sources.parse_edinet_issuers(issuers)
    topix, = sources.parse_edinet_funds(funds)
    assert (toyota.issuer_id, toyota.symbol, toyota.english_name) == (
        "1180301018771", "72030", "TOYOTA MOTOR CORPORATION",
    )
    assert (topix.issuer_id, topix.symbol, topix.reported_type) == (
        "E12422", "13060", "内国投資信託受益証券",
    )
    assert toyota.exchange is topix.exchange is None


@pytest.mark.parametrize("name,count,columns", [
    ("other.csv", 1, FUND_COLUMNS),
    ("FundcodeDlInfo.csv", 2, FUND_COLUMNS),
    ("FundcodeDlInfo.csv", 1, FUND_COLUMNS[:-1] + ("column format changed",)),
])
def test_edinet_rejects_wrong_archive_header_or_count(name, count, columns):
    payload = edinet_archive(name, columns, [
        ["G01234", "13060", "ＴＯＰＩＸ連動型上場投信", "内国投資信託受益証券", "E12422"],
    ], declared_count=count)
    with pytest.raises(ValueError):
        sources.parse_edinet_funds(payload)


@pytest.mark.parametrize("count,duplicate", [(1000, False), (999, False), (1000, True)])
def test_sec_streaming_checks_contact_hash_row_count_and_duplicates(monkeypatch, count, duplicate):
    rows = [[i + 1, "Example", f"EX{i}", "Nasdaq"] for i in range(count)]
    if duplicate:
        rows[-1] = rows[0]
    payload = json.dumps({"fields": SEC_FIELDS, "data": rows}).encode()

    def get(session, url, **kwargs):
        assert url == sources.SEC_TICKERS_URL
        assert session.headers["User-Agent"] == "GiftTax Catalog/1.0 ops@example.com"
        assert kwargs == {"stream": True, "timeout": (5, 15), "allow_redirects": False}
        response = requests.Response()
        response.status_code = 200
        response.raw = io.BytesIO(payload)
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    if count < 1000 or duplicate:
        with pytest.raises(ValueError, match="row count or duplicate"):
            sources.fetch_market("US", contact="ops@example.com")
    else:
        inventory, = sources.fetch_market("US", contact="ops@example.com")
        assert inventory.sha256 == hashlib.sha256(payload).hexdigest()
        assert len(inventory.records) == count
