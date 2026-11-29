"""티커 검색과 종목 유형 조회 API."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response

from backend.middleware.rate_limit import RateLimiter
from backend.schemas.instruments import InstrumentDetection, InstrumentSuggestions
from backend.services.instruments import InstrumentError, lookup_instrument
from backend.services.ticker_search import TickerSearch
from backend.services.ticker_suggestions import InvalidSuggestionQueryError

instruments_router = APIRouter(prefix="/api/instruments", tags=["종목 조회"])
_NO_STORE = {"Cache-Control": "no-store"}


def _suggestions_unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "SUGGESTIONS_UNAVAILABLE", "message": "티커를 직접 입력해 주세요."},
        headers=_NO_STORE,
    )


@instruments_router.get("/suggestions", response_model=InstrumentSuggestions)
async def get_suggestions(
    q: Annotated[str, Query(max_length=128)], request: Request, response: Response,
) -> InstrumentSuggestions:
    search: TickerSearch | None = getattr(request.app.state, "ticker_search", None)
    limiter: RateLimiter | None = getattr(request.app.state, "ticker_search_limiter", None)
    if search is None or limiter is None:
        raise _suggestions_unavailable()
    client = request.client.host if request.client else "unknown"
    if not limiter.allow(client):
        raise HTTPException(
            status_code=429,
            detail={"code": "RATE_LIMITED", "message": "잠시 후 다시 검색해 주세요."},
            headers={**_NO_STORE, "Retry-After": "60"},
        )
    try:
        result = await search.suggest(q)
    except InvalidSuggestionQueryError as error:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_SEARCH_QUERY", "message": str(error)},
            headers=_NO_STORE,
        ) from error
    if result is None:
        raise _suggestions_unavailable()
    response.headers.update(_NO_STORE)
    return result


@instruments_router.get("/{ticker}", response_model=InstrumentDetection)
def get_instrument(ticker: str) -> InstrumentDetection:
    try:
        return lookup_instrument(ticker)
    except InstrumentError as error:
        raise HTTPException(
            status_code=error.status_code,
            detail={"code": error.code, "message": str(error), "ticker": error.ticker},
        ) from error
