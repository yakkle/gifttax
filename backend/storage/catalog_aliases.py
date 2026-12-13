from dataclasses import asdict
from datetime import date

from sqlalchemy import delete, insert

from backend.schemas.catalog import CatalogAliasEvidence, search_key
from backend.storage.database import SQLiteDatabase
from backend.storage.models import CatalogAlias, CatalogEvidenceCheck


def replace_alias_batch(
    database: SQLiteDatabase,
    source: str,
    key: str,
    items: tuple[CatalogAliasEvidence, ...],
    slot: date,
    *,
    market: str | None = None,
    exchange: str | None = None,
) -> bool:
    due = slot.isoformat()
    with database.session(write=True) as session:
        check = session.get(CatalogEvidenceCheck, key)
        if check and check.checked_on >= due:
            return False
        remove = delete(CatalogAlias).where(CatalogAlias.source == source)
        if market is not None and exchange is not None:
            remove = remove.where(CatalogAlias.market == market, CatalogAlias.exchange == exchange)
            if not items or any((item.market, item.exchange) != (market, exchange) for item in items):
                raise ValueError("Wikidata did not return a valid exchange alias batch")
        session.execute(remove)
        session.execute(insert(CatalogAlias), [
            {**asdict(item), "source": source, "preferred": int(item.preferred), "name_key": search_key(item.name)}
            for item in items
        ])
        session.merge(CatalogEvidenceCheck(key=key, checked_on=due))
    return True
