"""SQLAlchemy persistence models; API contracts are defined in backend.schemas."""

from __future__ import annotations

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Text,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    __table_args__ = {"sqlite_strict": True}


class CatalogBase(DeclarativeBase):
    __table_args__ = {"sqlite_strict": True}


class CatalogSnapshot(CatalogBase):
    __tablename__ = "catalog_snapshots"

    source: Mapped[str] = mapped_column(Text, primary_key=True)
    market: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    row_count: Mapped[int] = mapped_column(Integer)
    scheduled_at: Mapped[int] = mapped_column(Integer)
    checked_at: Mapped[int] = mapped_column(Integer)


class CatalogSourceRecord(CatalogBase):
    __tablename__ = "catalog_source_records"
    __table_args__ = (
        Index("catalog_source_records_symbol", "source", "symbol"),
        Index("catalog_source_records_issuer", "source", "issuer_id"),
        {"sqlite_strict": True},
    )

    source: Mapped[str] = mapped_column(Text, ForeignKey("catalog_snapshots.source"), primary_key=True)
    source_key: Mapped[str] = mapped_column(Text, primary_key=True)
    issuer_id: Mapped[str | None] = mapped_column(Text)
    symbol: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    english_name: Mapped[str | None] = mapped_column(Text)
    exchange: Mapped[str | None] = mapped_column(Text)
    reported_type: Mapped[str | None] = mapped_column(Text)


class CatalogSourceTitleTerm(CatalogBase):
    __tablename__ = "catalog_source_title_terms"
    __table_args__ = (
        ForeignKeyConstraint(
            ("source", "source_key"),
            ("catalog_source_records.source", "catalog_source_records.source_key"),
            ondelete="CASCADE",
        ),
        Index("catalog_source_title_terms_record", "source", "source_key"),
        {"sqlite_strict": True},
    )

    term: Mapped[str] = mapped_column(Text, primary_key=True)
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    source_key: Mapped[str] = mapped_column(Text, primary_key=True)


class CatalogListing(CatalogBase):
    __tablename__ = "catalog_listings"
    __table_args__ = (
        CheckConstraint("asset_type IN ('stock', 'etf')"),
        Index("catalog_listings_symbol", "market", "exchange", "symbol", "issuer_id"),
        Index("catalog_listings_ticker_search", "symbol", "listing_id"),
        {"sqlite_strict": True},
    )

    listing_id: Mapped[str] = mapped_column(Text, primary_key=True)
    market: Mapped[str] = mapped_column(Text)
    issuer_id: Mapped[str] = mapped_column(Text)
    symbol: Mapped[str] = mapped_column(Text)
    exchange: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    asset_type: Mapped[str] = mapped_column(Text)
    first_seen_on: Mapped[str] = mapped_column(Text)
    last_seen_on: Mapped[str] = mapped_column(Text)
    listed_on: Mapped[str | None] = mapped_column(Text)
    delisted_on: Mapped[str | None] = mapped_column(Text)
    delisting_filed_on: Mapped[str | None] = mapped_column(Text)
    delisting_url: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(Text)
    missing_since: Mapped[str | None] = mapped_column(Text)


class CatalogEvidenceCheck(CatalogBase):
    __tablename__ = "catalog_evidence_checks"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    checked_on: Mapped[str] = mapped_column(Text)


class CatalogAlias(CatalogBase):
    __tablename__ = "catalog_aliases"
    __table_args__ = (
        Index("catalog_aliases_source", "source", "market", "exchange"),
        Index("catalog_aliases_name_search", "name_key"),
        {"sqlite_strict": True},
    )

    market: Mapped[str] = mapped_column(Text, primary_key=True)
    exchange: Mapped[str] = mapped_column(Text, primary_key=True)
    issuer_id: Mapped[str] = mapped_column(Text, primary_key=True)
    symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    preferred: Mapped[int] = mapped_column(Integer)
    source_url: Mapped[str | None] = mapped_column(Text)
    name_key: Mapped[str] = mapped_column(Text, server_default=text("''"))


class CatalogTitleTerm(CatalogBase):
    __tablename__ = "catalog_title_terms"
    __table_args__ = (
        Index("catalog_title_terms_listing", "listing_id"),
        {"sqlite_strict": True},
    )

    term: Mapped[str] = mapped_column(Text, primary_key=True)
    listing_id: Mapped[str] = mapped_column(
        Text, ForeignKey("catalog_listings.listing_id", ondelete="CASCADE"), primary_key=True,
    )


class Feedback(Base):
    __tablename__ = "feedback"
    __table_args__ = (
        CheckConstraint("satisfaction IN ('satisfied', 'neutral', 'dissatisfied')"),
        CheckConstraint("category IN ('review', 'problem', 'suggestion')"),
        CheckConstraint("length(message) <= 2000"),
        CheckConstraint("source IN ('general', 'result', 'error')"),
        CheckConstraint("status IN ('new', 'in_progress', 'resolved')"),
        CheckConstraint("satisfaction IS NOT NULL OR length(trim(message)) > 0"),
        Index("feedback_created_at", "created_at"),
        {"sqlite_strict": True},
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    satisfaction: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text, server_default=text("''"))
    source: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'new'"))
    created_at: Mapped[int] = mapped_column(Integer)
    contact: Mapped[FeedbackContact | None] = relationship(
        back_populates="feedback", cascade="all, delete-orphan", passive_deletes=True
    )


class FeedbackContact(Base):
    __tablename__ = "feedback_contacts"
    __table_args__ = (
        CheckConstraint("length(email) BETWEEN 1 AND 254"),
        CheckConstraint("expires_at > consented_at"),
        Index("feedback_contacts_expiry", "expires_at"),
        {"sqlite_strict": True},
    )

    feedback_id: Mapped[str] = mapped_column(
        Text, ForeignKey("feedback.id", ondelete="CASCADE"), primary_key=True
    )
    email: Mapped[str] = mapped_column(Text)
    consented_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)
    feedback: Mapped[Feedback] = relationship(back_populates="contact")


_USAGE_EVENT_CHECK = (
    "event_type IN ('page_view', 'calculation_success', 'calculation_failure', "
    "'gift_pdf_download', 'rate_pdf_download', 'feedback_submitted', 'support_click')"
)


class UsageEvent(Base):
    __tablename__ = "usage_events"
    __table_args__ = (
        CheckConstraint(_USAGE_EVENT_CHECK),
        CheckConstraint("source IN ('site', 'header', 'feedback')"),
        CheckConstraint("target IN ('fairy', 'github')"),
        Index("usage_events_time", "occurred_at", "event_type", "visitor_id"),
        {"sqlite_strict": True},
    )

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    event_type: Mapped[str] = mapped_column(Text)
    visitor_id: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(Text)
    target: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[int] = mapped_column(Integer)


class DailyUsageCount(Base):
    __tablename__ = "daily_usage_counts"
    __table_args__ = (
        CheckConstraint(_USAGE_EVENT_CHECK),
        CheckConstraint("event_count >= 0"),
        {"sqlite_strict": True},
    )

    day: Mapped[str] = mapped_column(Text, primary_key=True)
    event_type: Mapped[str] = mapped_column(Text, primary_key=True)
    event_count: Mapped[int] = mapped_column(Integer)


class AdminAccount(Base):
    __tablename__ = "admin_account"
    __table_args__ = (CheckConstraint("id = 1"), {"sqlite_strict": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_handle: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    created_at: Mapped[int] = mapped_column(Integer)
    credentials: Mapped[list[AdminCredential]] = relationship(back_populates="account")
    sessions: Mapped[list[AdminSession]] = relationship(back_populates="account")


class AdminCredential(Base):
    __tablename__ = "admin_credentials"
    __table_args__ = (CheckConstraint("sign_count >= 0"), {"sqlite_strict": True})

    credential_id: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    admin_id: Mapped[int] = mapped_column(ForeignKey("admin_account.id"))
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sign_count: Mapped[int] = mapped_column(Integer)
    transports_json: Mapped[str] = mapped_column(Text, server_default=text("'[]'"))
    label: Mapped[str] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer)
    last_used_at: Mapped[int | None] = mapped_column(Integer)
    account: Mapped[AdminAccount] = relationship(back_populates="credentials")


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    __table_args__ = (
        CheckConstraint("expires_at > created_at"),
        Index("admin_sessions_expiry", "expires_at"),
        {"sqlite_strict": True},
    )

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    admin_id: Mapped[int] = mapped_column(ForeignKey("admin_account.id"))
    created_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)
    account: Mapped[AdminAccount] = relationship(back_populates="sessions")


class AdminOneTimeToken(Base):
    __tablename__ = "admin_one_time_tokens"
    __table_args__ = (
        CheckConstraint("purpose IN ('registration', 'login')"),
        CheckConstraint("expires_at > created_at"),
        Index("admin_one_time_tokens_expiry", "expires_at"),
        {"sqlite_strict": True},
    )

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    purpose: Mapped[str] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)


class AdminChallenge(Base):
    __tablename__ = "admin_challenges"
    __table_args__ = (
        CheckConstraint("purpose IN ('registration', 'authentication')"),
        CheckConstraint("expires_at > created_at"),
        Index("admin_challenges_expiry", "expires_at"),
        {"sqlite_strict": True},
    )

    challenge_id: Mapped[str] = mapped_column(Text, primary_key=True)
    challenge: Mapped[bytes] = mapped_column(LargeBinary)
    purpose: Mapped[str] = mapped_column(Text)
    binding_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)
