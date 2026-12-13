"""Add Korean names and aliases linked by issuer, exchange and ticker."""

import sqlalchemy as sa
from alembic import op

revision = "0003_catalog_aliases"
down_revision = "0002_listing_evidence"


def upgrade() -> None:
    op.create_table(
        "catalog_aliases",
        sa.Column("market", sa.Text(), primary_key=True),
        sa.Column("exchange", sa.Text(), primary_key=True),
        sa.Column("issuer_id", sa.Text(), primary_key=True),
        sa.Column("symbol", sa.Text(), primary_key=True),
        sa.Column("source", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("preferred", sa.Integer(), nullable=False),
        sa.Column("source_url", sa.Text()),
        sqlite_strict=True,
    )
    op.create_index("catalog_aliases_source", "catalog_aliases", ["source", "market", "exchange"])


def downgrade() -> None:
    op.drop_index("catalog_aliases_source", table_name="catalog_aliases")
    op.drop_table("catalog_aliases")
