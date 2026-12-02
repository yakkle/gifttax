import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import SQLAlchemyError

from backend.api.admin import auth_error_handler
from backend.api.errors import (
    feedback_error_handler,
    storage_error_handler,
    usage_error_handler,
    validation_error_handler,
)
from backend.api.routes import router
from backend.middleware.admin_security import AdminBoundaryMiddleware
from backend.middleware.feedback import FeedbackBoundaryMiddleware
from backend.middleware.rate_limit import RateLimiter
from backend.middleware.usage import UsageMiddleware
from backend.services.admin_sessions import AdminAuthError
from backend.services.catalog_alias_refresh import maintain_catalog_aliases
from backend.services.catalog_evidence import maintain_catalog_evidence
from backend.services.catalog_refresh import maintain_catalog
from backend.services.catalog_search import CatalogSearch
from backend.services.feedback import FeedbackError
from backend.services.retention import maintain_storage
from backend.services.ticker_search import TickerSearch
from backend.services.usage import UsageError, UsageService
from backend.settings import Settings
from backend.storage.catalog_search import CatalogSearchRepository
from backend.storage.database import Database
from backend.storage.instrument_catalog import CatalogDatabase
from backend.storage.ticker_cache import TickerSuggestionCache
from backend.storage.usage import UsageRepository

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings()
    database = Database(settings.database_path)
    app.state.database = database
    app.state.admin_limiter = RateLimiter()
    app.state.feedback_limiter = RateLimiter(per_client=5, total=60)
    app.state.usage_limiter = RateLimiter(per_client=30, total=300)
    app.state.usage_service = UsageService(UsageRepository(database))
    cache_path = settings.database_path.with_name("ticker-cache.sqlite3")
    if cache_path == settings.database_path:
        cache_path = cache_path.with_name("ticker-suggestions-cache.sqlite3")
    yahoo_limit = RateLimiter(per_client=60, total=60)
    ticker_search = TickerSearch(
        TickerSuggestionCache(cache_path), allow_fetch=lambda: yahoo_limit.allow("yahoo"),
    )
    app.state.ticker_search = ticker_search
    app.state.ticker_search_limiter = RateLimiter(per_client=60, total=600)
    stop = asyncio.Event()
    ready = asyncio.Event()
    cache_ready = asyncio.Event()
    maintenance = asyncio.create_task(
        maintain_storage(
            database,
            stop,
            interval_seconds=settings.retention_interval_seconds,
            ready=ready,
        )
    )
    cache_maintenance = asyncio.create_task(ticker_search.maintain(stop, cache_ready))
    catalog_database = CatalogDatabase(settings.catalog_database_path)
    app.state.catalog_search = None
    catalog_tasks = []
    if settings.catalog_contact:
        storage_paths = {settings.database_path.resolve(), cache_path.resolve()}
        if {catalog_database.path.resolve(), catalog_database.backup_path.resolve()} & storage_paths:
            logger.error("The catalog database and backup must be separate from existing stores")
        else:
            app.state.catalog_search = CatalogSearch(CatalogSearchRepository(catalog_database))
            catalog_tasks = [
                asyncio.create_task(maintain(catalog_database, stop, contact=settings.catalog_contact))
                for maintain in (maintain_catalog, maintain_catalog_evidence, maintain_catalog_aliases)
            ]
    try:
        await ready.wait()
        await cache_ready.wait()
        yield
    finally:
        stop.set()
        await asyncio.gather(maintenance, cache_maintenance, *catalog_tasks, ticker_search.drain())
        catalog_database.dispose()
        del app.state.catalog_search
        del app.state.ticker_search
        del app.state.ticker_search_limiter
        del app.state.usage_service
        database.dispose()


app = FastAPI(title="StockTax", description="해외주식 증여 금액 계산기", lifespan=lifespan)

app.add_middleware(UsageMiddleware)
app.add_middleware(FeedbackBoundaryMiddleware)
app.add_middleware(AdminBoundaryMiddleware)
app.add_exception_handler(AdminAuthError, auth_error_handler)
app.add_exception_handler(FeedbackError, feedback_error_handler)
app.add_exception_handler(UsageError, usage_error_handler)
app.add_exception_handler(SQLAlchemyError, storage_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)

app.include_router(router)
