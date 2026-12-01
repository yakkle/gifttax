"""Yahoo 검색 응답 fixture로 티커 후보의 선별과 오류를 검증한다."""

from unittest.mock import Mock, patch

import pytest
from curl_cffi.requests.exceptions import Timeout

from backend.integrations.scraper import yahoo
from backend.services.ticker_suggestions import (
    InvalidSuggestionQueryError,
    search_ticker_suggestions,
)


def quote(symbol, quote_type="EQUITY", **fields):
    return {"symbol": symbol, "quoteType": quote_type, **fields}


def lookup_payload(rows):
    return {"finance": {"result": [{"documents": rows}], "error": None}}


@pytest.fixture
def yahoo_search():
    with patch.object(yahoo.requests, "Session") as factory:
        request = factory.return_value.__enter__.return_value.get
        response = Mock(status_code=200)
        request.return_value = response
        yield request, response


@pytest.mark.parametrize(
    "query, route, expected",
    [
        (" a ", "lookup", ["A", "AMD", "AAPL", "AA", "AAP"]),
        ("aa", "lookup", ["AA", "AAPL", "AAP"]),
        ("aap", "search", ["AAP", "AAPL"]),
        ("aapl", "search", ["AAPL"]),
    ],
)
def test_search_filters_and_ranks_candidates_for_each_prefix(yahoo_search, query, route, expected):
    request, response = yahoo_search
    rows = [
        quote("AMD"), quote("AAPL", longname="Apple Inc."), quote("GOOG"), quote("AA"),
        quote("AAP"), quote("a"), quote("AAPL", longname="Duplicate"), quote("A12.KS"),
        quote("A34.KQ", "ETF"), quote("ALI=F", "FUTURE"), quote("AAA", "MUTUALFUND"),
        quote("A-X", "INDEX"), quote("A/XYZ"), quote("A한"), {"quoteType": "EQUITY"}, None,
    ]
    response.json.return_value = lookup_payload(rows) if route == "lookup" else {"quotes": rows}

    items = search_ticker_suggestions(query)

    assert [item.ticker for item in items] == expected
    assert next(item.name for item in items if item.ticker == "AAPL") == "Apple Inc."
    request.assert_called_once()
    assert request.call_args.args == (f"https://query1.finance.yahoo.com/v1/finance/{route}",)
    assert request.call_args.kwargs["timeout"] == 3
    params = request.call_args.kwargs["params"]
    assert params["query" if route == "lookup" else "q"] == query.strip().upper()


def test_yahoo_lookup_returns_intel_for_in_and_preserves_display_fields(yahoo_search):
    request, response = yahoo_search
    response.json.return_value = lookup_payload([
        quote("MU", "equity", shortName="Micron Technology"),
        quote("INTC", "equity", shortName="Intel Corporation", exchange="NMS"),
        quote("INYY", "etf", shortName="Dividend ETF"),
    ])

    intel, fund = search_ticker_suggestions("IN")

    assert intel.model_dump() == {
        "ticker": "INTC", "name": "Intel Corporation", "exchange": "NMS", "asset_type": "stock",
    }
    assert (fund.ticker, fund.asset_type) == ("INYY", "etf")
    assert request.call_args.kwargs["params"]["fetchPricingData"] == "false"


def test_yahoo_accepts_english_company_names_and_keeps_ticker_matches_first(yahoo_search):
    request, response = yahoo_search
    response.json.return_value = {"quotes": [
        quote("SNOW", longname="Snowflake Inc."),
        quote("SNOXX", "MUTUALFUND", longname="Snow Money Market Fund"),
        quote("SNOW", longname="Duplicate"),
        quote("SNOW", "FUTURE"),
        quote("SNO", "ETF"),
        quote("SNOW.TO", "ETF"),
        quote("AMD", longname="Advanced Micro Devices, Inc."),
    ]}

    assert [item.ticker for item in search_ticker_suggestions("SNO")] == ["SNO", "SNOW", "SNOW.TO"]
    [item] = search_ticker_suggestions(" advanced  micro ")
    assert item.ticker == "AMD"
    assert request.call_args.kwargs["params"]["q"] == "ADVANCED MICRO"


@pytest.mark.parametrize(
    "query, row, expected",
    [
        (
            "isf.", quote("ISF.L", "ETF", longname=" ", shortname=" iShares Core FTSE ", exchDisp="London"),
            {"ticker": "ISF.L", "name": "iShares Core FTSE", "exchange": "London", "asset_type": "etf"},
        ),
        (
            "1306", quote("1306.T", "ETF", exchange="JPX"),
            {"ticker": "1306.T", "name": None, "exchange": "JPX", "asset_type": "etf"},
        ),
        (
            "brk-", quote("BRK-B", longname="Berkshire Hathaway", shortname="Berkshire"),
            {"ticker": "BRK-B", "name": "Berkshire Hathaway", "exchange": None, "asset_type": "stock"},
        ),
    ],
)
def test_search_preserves_yahoo_punctuation_and_display_fields(yahoo_search, query, row, expected):
    _, response = yahoo_search
    response.json.return_value = {"quotes": [row]}

    [item] = search_ticker_suggestions(query)

    assert item.model_dump() == expected


def test_exact_match_is_kept_even_after_the_first_ten_candidates(yahoo_search):
    _, response = yahoo_search
    response.json.return_value = lookup_payload([quote(f"A{i:02d}") for i in range(12)] + [quote("A")])

    assert [item.ticker for item in search_ticker_suggestions("A")] == [
        "A", *(f"A{i:02d}" for i in range(9)),
    ]


@pytest.mark.parametrize("rows", [[], [quote("VOO", "ETF"), quote("ALI=F", "FUTURE")]])
def test_valid_search_with_no_eligible_candidates_returns_empty(yahoo_search, rows):
    _, response = yahoo_search
    response.json.return_value = lookup_payload(rows)

    assert search_ticker_suggestions("A") == []


@pytest.mark.parametrize("query", [" ", "^A", "A/APL", "a b", "ß", "한", "A" * 65])
def test_invalid_search_does_not_call_yahoo(yahoo_search, query):
    request, _ = yahoo_search

    with pytest.raises(InvalidSuggestionQueryError):
        search_ticker_suggestions(query)

    request.assert_not_called()


@pytest.mark.parametrize(("query", "payload"), [
    ("INT", []),
    ("INT", {}),
    ("INT", {"quotes": {}}),
    ("INT", {"quotes": [None, {"symbol": "INTC"}]}),
    ("IN", {"finance": {"result": [], "error": {"code": "Temporary"}}}),
    ("IN", {"finance": {"result": [{}]}}),
])
def test_malformed_provider_payload_is_not_an_empty_search(yahoo_search, query, payload):
    _, response = yahoo_search
    response.json.return_value = payload

    with pytest.raises(yahoo.YahooFinanceError):
        search_ticker_suggestions(query)


@pytest.mark.parametrize("failure", ["timeout", "invalid-json", 429, 503])
def test_provider_failures_are_not_empty_searches(yahoo_search, failure):
    request, response = yahoo_search
    if failure == "timeout":
        request.side_effect = Timeout("timed out")
    elif failure == "invalid-json":
        response.json.side_effect = ValueError("invalid JSON")
    else:
        response.status_code = failure

    with pytest.raises(yahoo.YahooFinanceError):
        search_ticker_suggestions("A")
