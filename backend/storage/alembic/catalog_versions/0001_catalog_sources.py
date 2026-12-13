"""Store the latest validated SEC and EDINET source inventories."""

import sqlalchemy as sa
from alembic import op

revision = "0001_catalog_sources"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "catalog_snapshots",
        sa.Column("source", sa.Text(), primary_key=True),
        sa.Column("market", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("scheduled_at", sa.Integer(), nullable=False),
        sa.Column("checked_at", sa.Integer(), nullable=False),
        sqlite_strict=True,
    )
    op.create_table(
        "catalog_source_records",
        sa.Column("source", sa.Text(), sa.ForeignKey("catalog_snapshots.source"), primary_key=True),
        sa.Column("source_key", sa.Text(), primary_key=True),
        sa.Column("issuer_id", sa.Text()),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("english_name", sa.Text()),
        sa.Column("exchange", sa.Text()),
        sa.Column("reported_type", sa.Text()),
        sqlite_strict=True,
    )


def downgrade() -> None:
    op.drop_table("catalog_source_records")
    op.drop_table("catalog_snapshots")
