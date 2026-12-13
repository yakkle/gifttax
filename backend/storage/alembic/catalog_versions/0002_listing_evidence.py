"""Store listings and the latest work completed for their public evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0002_listing_evidence"
down_revision = "0001_catalog_sources"


def upgrade() -> None:
    op.create_table(
        "catalog_listings",
        sa.Column("listing_id", sa.Text(), primary_key=True),
        sa.Column("market", sa.Text(), nullable=False),
        sa.Column("issuer_id", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("exchange", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("asset_type", sa.Text(), nullable=False),
        sa.Column("first_seen_on", sa.Text(), nullable=False),
        sa.Column("last_seen_on", sa.Text(), nullable=False),
        sa.Column("listed_on", sa.Text()),
        sa.Column("delisted_on", sa.Text()),
        sa.Column("delisting_filed_on", sa.Text()),
        sa.Column("delisting_url", sa.Text()),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("missing_since", sa.Text()),
        sa.CheckConstraint("asset_type IN ('stock', 'etf')"),
        sqlite_strict=True,
    )
    op.create_index(
        "catalog_listings_symbol", "catalog_listings", ["market", "exchange", "symbol", "issuer_id"],
    )
    op.create_table(
        "catalog_evidence_checks",
        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("checked_on", sa.Text(), nullable=False),
        sqlite_strict=True,
    )


def downgrade() -> None:
    op.drop_table("catalog_evidence_checks")
    op.drop_index("catalog_listings_symbol", table_name="catalog_listings")
    op.drop_table("catalog_listings")
