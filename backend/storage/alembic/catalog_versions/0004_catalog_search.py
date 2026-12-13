"""Index ticker prefixes, name word prefixes and verified aliases."""

import sqlalchemy as sa
from alembic import context, op

from backend.schemas.catalog import search_key, title_terms

revision = "0004_catalog_search"
down_revision = "0003_catalog_aliases"


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Catalog revision 0004 requires a live connection to index existing names")
    op.create_index("catalog_listings_ticker_search", "catalog_listings", ["symbol", "listing_id"])
    op.add_column("catalog_aliases", sa.Column("name_key", sa.Text(), nullable=False, server_default=""))
    op.create_index("catalog_aliases_name_search", "catalog_aliases", ["name_key"])
    title_table = op.create_table(
        "catalog_title_terms",
        sa.Column("term", sa.Text(), primary_key=True),
        sa.Column(
            "listing_id", sa.Text(), sa.ForeignKey("catalog_listings.listing_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sqlite_strict=True,
    )
    op.create_index("catalog_title_terms_listing", "catalog_title_terms", ["listing_id"])
    connection = op.get_bind()
    titles = connection.execute(sa.text("SELECT listing_id, name FROM catalog_listings")).all()
    records = [
        {"listing_id": listing_id, "term": term}
        for listing_id, name in titles for term in sorted(title_terms(name))
    ]
    if records:
        op.bulk_insert(title_table, records)
    aliases = connection.execute(sa.text("SELECT DISTINCT name FROM catalog_aliases")).scalars().all()
    if aliases:
        connection.execute(sa.text("UPDATE catalog_aliases SET name_key = :key WHERE name = :name"), [
            {"name": name, "key": search_key(name)} for name in aliases
        ])


def downgrade() -> None:
    op.drop_index("catalog_title_terms_listing", table_name="catalog_title_terms")
    op.drop_table("catalog_title_terms")
    op.drop_index("catalog_aliases_name_search", table_name="catalog_aliases")
    op.drop_column("catalog_aliases", "name_key")
    op.drop_index("catalog_listings_ticker_search", table_name="catalog_listings")
