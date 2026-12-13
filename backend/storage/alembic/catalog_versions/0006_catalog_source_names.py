"""Index company name lookups in the SEC source inventory."""

import sqlalchemy as sa
from alembic import context, op

from backend.schemas.catalog import source_title_terms

revision = "0006_catalog_source_names"
down_revision = "0005_catalog_exact_symbol"


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Catalog revision 0006 requires a live connection to index SEC names")
    op.create_index("catalog_source_records_issuer", "catalog_source_records", ["source", "issuer_id"])
    terms = op.create_table(
        "catalog_source_title_terms",
        sa.Column("term", sa.Text(), primary_key=True),
        sa.Column("source", sa.Text(), primary_key=True),
        sa.Column("source_key", sa.Text(), primary_key=True),
        sa.ForeignKeyConstraint(
            ("source", "source_key"),
            ("catalog_source_records.source", "catalog_source_records.source_key"),
            ondelete="CASCADE",
        ),
        sqlite_strict=True,
    )
    op.create_index(
        "catalog_source_title_terms_record", "catalog_source_title_terms", ["source", "source_key"],
    )
    records = op.get_bind().execute(sa.text(
        "SELECT source_key, name FROM catalog_source_records WHERE source = 'sec_tickers'"
    )).all()
    if records:
        op.bulk_insert(terms, [
            {"source": "sec_tickers", "source_key": key, "term": term}
            for key, name in records for term in sorted(source_title_terms(name))
        ])


def downgrade() -> None:
    op.drop_index("catalog_source_title_terms_record", table_name="catalog_source_title_terms")
    op.drop_table("catalog_source_title_terms")
    op.drop_index("catalog_source_records_issuer", table_name="catalog_source_records")
