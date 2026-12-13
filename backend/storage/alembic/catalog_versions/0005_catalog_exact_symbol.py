"""Index exact ticker lookups in the SEC source inventory."""

from alembic import op

revision = "0005_catalog_exact_symbol"
down_revision = "0004_catalog_search"


def upgrade() -> None:
    op.create_index("catalog_source_records_symbol", "catalog_source_records", ["source", "symbol"])


def downgrade() -> None:
    op.drop_index("catalog_source_records_symbol", table_name="catalog_source_records")
