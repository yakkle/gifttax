"""Individually reviewed SEC and EDINET disclosures for the initial catalog."""

from datetime import date

from backend.schemas.catalog import ListingEvidence

_SEC = "https://www.sec.gov/Archives/edgar/data"
_EDINET = "https://disclosure2dl.edinet-fsa.go.jp/searchdocument/pdf"

REVIEWED_FILINGS = (
    ListingEvidence(
        "US", "0000050863", "INTC", "NASDAQ", "Intel Corporation", "stock",
        date(2025, 12, 27), f"{_SEC}/50863/000005086326000011/intc-20251227.htm",
    ),
    ListingEvidence(
        "US", "0001477333", "NET", "NYSE", "Cloudflare, Inc.", "stock",
        date(2025, 12, 31), f"{_SEC}/1477333/000147733326000026/cloud-20251231.htm",
    ),
    ListingEvidence(
        "US", "0001067983", "BRK-B", "NYSE", "Berkshire Hathaway Inc. Class B", "stock",
        date(2025, 12, 31), f"{_SEC}/1067983/000119312526083899/brka-20251231.htm",
    ),
    ListingEvidence(
        "US", "0000753308", "NEE", "NYSE", "NextEra Energy, Inc.", "stock",
        date(2025, 12, 31), f"{_SEC}/753308/000075330826000015/nee-20251231.htm",
    ),
    ListingEvidence(
        "US", "0001067839", "QQQ", "NASDAQ", "Invesco QQQ Trust, Series 1", "etf",
        date(2026, 3, 31), f"{_SEC}/1067839/000119312526250483/8deb6f921189c0e.htm",
    ),
    ListingEvidence(
        "US", "0002078265", "INT", "Cboe US", "Corgi INTC 2x Daily ETF", "etf",
        date(2026, 7, 10), f"{_SEC}/2078265/000207826526000209/cik0002078265-20260605.htm",
        # First trading date: https://www.cboe.com/us/equities/listings/listed_products/symbols/INT/
        listed_on=date(2026, 7, 10),
    ),
    ListingEvidence(
        "US", "0000915840", "BZH", "NYSE", "Beazer Homes USA, Inc.", "stock",
        date(2026, 9, 18), f"{_SEC}/915840/000110465926108933/tm2622398d16_8k.htm",
        delisted_on=date(2026, 11, 2), delisting_filed_on=date(2026, 10, 20),
        delisting_url=f"{_SEC}/876661/000087666126000851/ruleprovisionnotice.htm",
    ),
    ListingEvidence(
        "JP", "1180301018771", "7203.T", "Tokyo", "Toyota Motor Corporation", "stock",
        date(2026, 3, 31), f"{_EDINET}/S100Y8NY.pdf",
    ),
    ListingEvidence(
        "JP", "G02925", "1306.T", "Tokyo", "NEXT FUNDS TOPIX ETF", "etf",
        date(2026, 3, 2), f"{_EDINET}/S100XNKK.pdf#page=18",
    ),
    ListingEvidence(
        "JP", "E32811", "6541.T", "Tokyo", "Grace Technology, Inc.", "stock",
        date(2021, 3, 31), f"{_EDINET}/S100PWAU.pdf#page=13",
        delisted_on=date(2022, 2, 28), delisting_filed_on=date(2022, 12, 28),
        delisting_url=f"{_EDINET}/S100PWAU.pdf#page=124",
    ),
)
