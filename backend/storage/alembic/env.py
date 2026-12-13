from pathlib import Path

from alembic import context
from sqlalchemy import URL, Connection

from backend.settings import Settings
from backend.storage.database import SQLiteDatabase
from backend.storage.models import Base, CatalogBase

config = context.config
is_catalog = config.config_ini_section == "catalog"
metadata = CatalogBase.metadata if is_catalog else Base.metadata


def database_path() -> Path:
    settings = Settings()
    if is_catalog:
        if settings.catalog_database_path.resolve() == settings.database_path.resolve():
            raise ValueError("The catalog database must be separate from the feedback database")
        return settings.catalog_database_path
    return settings.database_path


def run_with_connection(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        compare_type=True,
        compare_server_default=True,
        render_as_batch=True,
        transactional_ddl=True,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(
        url=URL.create("sqlite+pysqlite", database=str(database_path())),
        target_metadata=metadata,
        literal_binds=True,
        transactional_ddl=True,
    )
    with context.begin_transaction():
        context.run_migrations()
elif (connection := config.attributes.get("connection")) is not None:
    run_with_connection(connection)
else:
    database = SQLiteDatabase(database_path())
    try:
        with database.migration_connection() as connection:
            run_with_connection(connection)
    finally:
        database.dispose()
