"""주요 해외 종목의 한글 표시명과 한영 검색 별칭을 관리한다."""

import re
from dataclasses import dataclass
from unicodedata import combining, normalize

from backend.schemas import AssetType
from backend.schemas.instruments import InstrumentSuggestion


@dataclass(frozen=True)
class CatalogEntry:
    ticker: str
    name: str
    exchange: str
    asset_type: AssetType
    aliases: tuple[str, ...] = ()

    def suggestion(self) -> InstrumentSuggestion:
        return InstrumentSuggestion(
            ticker=self.ticker, name=self.name, exchange=self.exchange, asset_type=self.asset_type,
        )


_CATALOG = (
    CatalogEntry("INTC", "인텔", "NASDAQ", "stock", ("Intel Corporation", "Intel Corp")),
    CatalogEntry("INT", "코기 인텔 2배 ETF", "Cboe US", "etf",
                 ("인텔 2배", "인텔 레버리지", "코기 인텔(INTC) 2X", "Corgi INTC 2X Daily ETF")),
    CatalogEntry("AAPL", "애플", "NASDAQ", "stock", ("애플 컴퓨터", "Apple Inc")),
    CatalogEntry("NVDA", "엔비디아", "NASDAQ", "stock", ("NVIDIA Corporation",)),
    CatalogEntry("MSFT", "마이크로소프트", "NASDAQ", "stock", ("마소", "Microsoft Corporation")),
    CatalogEntry("AMZN", "아마존", "NASDAQ", "stock", ("Amazon.com Inc",)),
    CatalogEntry("TSLA", "테슬라", "NASDAQ", "stock", ("Tesla Inc",)),
    CatalogEntry("GOOGL", "알파벳 클래스 A", "NASDAQ", "stock", ("구글", "알파벳 A", "Google", "Alphabet Inc")),
    CatalogEntry("GOOG", "알파벳 클래스 C", "NASDAQ", "stock", ("구글", "알파벳 C", "Google", "Alphabet Inc")),
    CatalogEntry("META", "메타 플랫폼스", "NASDAQ", "stock", ("메타", "페이스북", "Meta Platforms", "Facebook")),
    CatalogEntry("AMD", "에이엠디", "NASDAQ", "stock", ("Advanced Micro Devices",)),
    CatalogEntry("AVGO", "브로드컴", "NASDAQ", "stock", ("Broadcom Inc",)),
    CatalogEntry("NET", "클라우드플레어", "NYSE", "stock", ("Cloudflare Inc",)),
    CatalogEntry("NEE", "넥스트에라 에너지", "NYSE", "stock", ("NextEra Energy",)),
    CatalogEntry("PLTR", "팔란티어", "NASDAQ", "stock", ("팰런티어", "Palantir Technologies")),
    CatalogEntry("COST", "코스트코", "NASDAQ", "stock", ("Costco Wholesale",)),
    CatalogEntry("BRK-B", "버크셔 해서웨이 클래스 B", "NYSE", "stock", ("버크셔 B", "Berkshire Hathaway")),
    CatalogEntry("TSM", "티에스엠씨 ADR", "NYSE", "stock", ("대만 반도체",)),
    CatalogEntry("7203.T", "도요타자동차", "Tokyo", "stock", ("도요타", "토요타")),
    CatalogEntry("QQQ", "인베스코 QQQ 트러스트", "NASDAQ", "etf", ("큐큐큐", "나스닥 100")),
    CatalogEntry("QQQM", "인베스코 나스닥 100 ETF", "NASDAQ", "etf", ("큐큐큐엠",)),
    CatalogEntry("SPY", "스테이트 스트리트 S&P 500 ETF", "NYSE Arca", "etf",
                 ("스파이", "에스피와이", "에스앤피 500")),
    CatalogEntry("VOO", "뱅가드 S&P 500 ETF", "NYSE Arca", "etf", ("부", "브이오오", "에스앤피 500")),
    CatalogEntry("VTI", "뱅가드 미국 전체 주식시장 ETF", "NYSE Arca", "etf", ("브이티아이",)),
    CatalogEntry("SCHD", "슈왑 미국 배당주 ETF", "NYSE Arca", "etf", ("슈드",)),
    CatalogEntry("TQQQ", "프로셰어즈 나스닥 100 3배 ETF", "NASDAQ", "etf", ("티큐큐큐",)),
    CatalogEntry("ISF.L", "아이셰어즈 코어 FTSE 100 ETF", "London", "etf", ("아이셰어즈 영국",)),
    CatalogEntry("EUNL.DE", "아이셰어즈 코어 MSCI 월드 ETF", "Xetra", "etf", ("엠에스씨아이 월드",)),
    CatalogEntry("1306.T", "노무라 토픽스 ETF", "Tokyo", "etf", ("토픽스",)),
)


def compact_name(value: str) -> str:
    without_marks = "".join(char for char in normalize("NFD", value) if not combining(char))
    return re.sub(r"[^A-Z0-9가-힣]", "", normalize("NFC", without_marks).upper())


_NAME_INDEX = tuple(
    (entry, tuple(map(compact_name, (entry.name, *entry.aliases)))) for entry in _CATALOG
)


def match_names(query: str) -> list[InstrumentSuggestion]:
    key = compact_name(query)
    matches = []
    for entry, names in _NAME_INDEX:
        rank = min(
            (0 if name == key else 1 if name.startswith(key) else 2 for name in names if key in name),
            default=None,
        )
        if rank is not None:
            matches.append((rank, entry))
    return [entry.suggestion() for _, entry in sorted(matches, key=lambda match: match[0])]


def match_tickers(prefix: str) -> list[InstrumentSuggestion]:
    return [entry.suggestion() for entry in _CATALOG if entry.ticker.startswith(prefix)]
