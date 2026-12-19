"""SQLAlchemy ORM models.

Schema changes always go through an Alembic migration
(``src/kamome/db/migrations/versions``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes on SQLite (which stores them naive)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            msg = "naive datetime given; use timezone-aware UTC datetimes"
            raise ValueError(msg)
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        assert isinstance(value, datetime)  # noqa: S101 - driver contract
        return value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Setting(Base):
    """Functional configuration, one row per key.

    ``value`` is JSON text. When ``is_secret`` is true, ``value`` holds a Fernet
    token instead and is never sent back to the UI.
    """

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    is_secret: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow
    )


class Passkey(Base):
    """A WebAuthn credential registered by the owner."""

    __tablename__ = "passkeys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    credential_id: Mapped[bytes] = mapped_column(LargeBinary, unique=True, nullable=False)
    public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sign_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    transports: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    backed_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class AuthSession(Base):
    """Server-side session. The cookie holds a random token; only its hash is stored.

    ``scope`` is ``"setup"`` (allowed to register the first passkey only) or
    ``"owner"`` (full access).
    """

    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    passkey_id: Mapped[int | None] = mapped_column(
        ForeignKey("passkeys.id", ondelete="CASCADE"), nullable=True
    )
    user_agent: Mapped[str] = mapped_column(String(300), nullable=False, default="")


class SetupCode(Base):
    """One-time code printed in the logs, used to register the first passkey."""

    __tablename__ = "setup_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class MagicLink(Base):
    """E-mailed one-time login link (fallback when no passkey is at hand)."""

    __tablename__ = "magic_links"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class WebAuthnChallenge(Base):
    """Pending WebAuthn ceremony. Its id travels in a short-lived cookie."""

    __tablename__ = "webauthn_challenges"

    id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    challenge: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class MangaDexCache(Base):
    """Cached MangaDex responses (aggregate, search). TTL from settings."""

    __tablename__ = "mangadex_cache"

    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class MangaLink(Base):
    """A Suwayomi manga confirmed by the owner as a given MangaDex title."""

    __tablename__ = "manga_links"

    manga_id: Mapped[int] = mapped_column(Integer, primary_key=True)  # Suwayomi id
    mangadex_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(500), default="")
    chapter_numbers_reset: Mapped[bool] = mapped_column(Boolean, default=False)
    # Made by kamome from a clear best match, not confirmed by the owner yet.
    automatic: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    linked_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class MangaDexOptOut(Base):
    """A manga whose MangaDex link the owner removed: never linked again on its
    own (the owner can still pick a title by hand)."""

    __tablename__ = "mangadex_optouts"

    manga_id: Mapped[int] = mapped_column(Integer, primary_key=True)  # Suwayomi id
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class VolumeOverride(Base):
    """A volume defined by the owner for one manga (chapters first..last, both
    included), for when MangaDex has not placed them yet. Wins over MangaDex.
    Numbers are stored as canonical decimal strings ("39", "400.5")."""

    __tablename__ = "volume_overrides"

    manga_id: Mapped[int] = mapped_column(Integer, primary_key=True)  # Suwayomi id
    volume: Mapped[str] = mapped_column(String(20), primary_key=True)
    first_chapter: Mapped[str] = mapped_column(String(20))
    last_chapter: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Job(Base):
    """A unit of work in the persistent queue (survives restarts).

    kind: chapter | volume (download -> merge -> KCC -> deliver) or
    send (e-mail an existing library file to the Kindle).
    status: queued | running | done | failed | cancelled.
    """

    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status_created", "status", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="queued")
    step: Mapped[str] = mapped_column(String(32), default="")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    manga_id: Mapped[int] = mapped_column(Integer)
    manga_title: Mapped[str] = mapped_column(String(500))
    author: Mapped[str] = mapped_column(String(300), default="")
    thumbnail_url: Mapped[str] = mapped_column(String(500), default="")
    number: Mapped[str] = mapped_column(String(32), default="")  # volume/chapter number
    title: Mapped[str] = mapped_column(String(600))  # "Series - Tome 03"
    lang: Mapped[str] = mapped_column(String(8), default="fr")
    chapter_ids: Mapped[str] = mapped_column(Text, default="[]")  # JSON, reading order
    chapter_numbers: Mapped[str] = mapped_column(Text, default="[]")  # JSON, for logs
    dedupe_key: Mapped[str] = mapped_column(String(100), default="", index=True)
    file_id: Mapped[int | None] = mapped_column(
        ForeignKey("library_files.id", ondelete="SET NULL"), nullable=True
    )
    force_email: Mapped[bool] = mapped_column(Boolean, default=False)
    # Built for a download in the browser: no e-mail, no Dropbox.
    download_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    source_id: Mapped[str] = mapped_column(String(32), default="", server_default="")
    manga_url: Mapped[str] = mapped_column(String(600), default="", server_default="")
    error: Mapped[str] = mapped_column(String(100), default="")
    error_detail: Mapped[str] = mapped_column(String(500), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class JobLog(Base):
    """Human-readable job history: an i18n key plus its parameters (JSON)."""

    __tablename__ = "job_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    level: Mapped[str] = mapped_column(String(8), default="info")
    event: Mapped[str] = mapped_column(String(64))
    params: Mapped[str] = mapped_column(Text, default="{}")


class LibraryFile(Base):
    """A book kamome built: the history entry stays, the EPUB does not.

    The EPUB is deleted once delivered (or downloaded, or after a few hours);
    ``file_purged_at`` then says it is no longer on disk. The entry keeps
    everything needed to build the same book again from its source.
    """

    __tablename__ = "library_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    manga_id: Mapped[int] = mapped_column(Integer, index=True)
    manga_title: Mapped[str] = mapped_column(String(500))
    thumbnail_url: Mapped[str] = mapped_column(String(500), default="")
    kind: Mapped[str] = mapped_column(String(16))
    number: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(600))
    filename: Mapped[str] = mapped_column(String(300))
    rel_path: Mapped[str] = mapped_column(String(600))  # under the library dir
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    author: Mapped[str] = mapped_column(String(300), default="", server_default="")
    lang: Mapped[str] = mapped_column(String(8), default="fr", server_default="fr")
    chapter_numbers: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    source_id: Mapped[str] = mapped_column(String(32), default="", server_default="")
    manga_url: Mapped[str] = mapped_column(String(600), default="", server_default="")
    downloaded_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    file_purged_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Delivery(Base):
    """Idempotency ledger: one row per (manga, kind, number, channel).

    status: pending | sent | failed. An e-mail is marked sent only after the
    SMTP server accepted it; a failed one is retried on the next pass, reusing
    the same row, so nothing is ever sent twice by accident.
    """

    __tablename__ = "deliveries"
    __table_args__ = (UniqueConstraint("manga_id", "kind", "number", "channel"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    manga_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    number: Mapped[str] = mapped_column(String(32))
    channel: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    file_id: Mapped[int | None] = mapped_column(
        ForeignKey("library_files.id", ondelete="SET NULL"), nullable=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Subscription(Base):
    """A followed manga: new chapters are queued and e-mailed automatically.

    status: active | paused. ``failures`` counts consecutive failed checks;
    ``notified_at`` marks the current failure streak as already reported.
    """

    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    manga_id: Mapped[int] = mapped_column(Integer, unique=True)
    manga_title: Mapped[str] = mapped_column(String(500))
    author: Mapped[str] = mapped_column(String(300), default="")
    thumbnail_url: Mapped[str] = mapped_column(String(500), default="")
    lang: Mapped[str] = mapped_column(String(8), default="fr")  # book titles, notices
    source_id: Mapped[str] = mapped_column(String(32), default="", server_default="")
    manga_url: Mapped[str] = mapped_column(String(600), default="", server_default="")
    status: Mapped[str] = mapped_column(String(16), default="active")
    failures: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(String(100), default="")
    notified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    next_check_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class SubscriptionChapter(Base):
    """A chapter a subscription has dealt with: seen at subscription time,
    or queued for delivery (``job_id``).

    state: seen | queued | delivered | failed | skipped.
    """

    __tablename__ = "subscription_chapters"
    __table_args__ = (UniqueConstraint("subscription_id", "key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subscription_id: Mapped[int] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(64))  # canonical chapter number, or v:/id: key
    number: Mapped[str] = mapped_column(String(32), default="")
    state: Mapped[str] = mapped_column(String(16), default="seen")
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class SearchHistory(Base):
    """A search the owner ran, offered again on the search page and as
    suggestions in the search fields. ``key`` is the folded query, so
    "Blue Harbor" and "blue harbor  " count as one entry."""

    __tablename__ = "search_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(300), unique=True)
    query: Mapped[str] = mapped_column(String(300))
    searched_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)


class RecentManga(Base):
    """A manga page the owner opened recently (Suwayomi id)."""

    __tablename__ = "recent_mangas"

    manga_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(500), default="")
    thumbnail_url: Mapped[str] = mapped_column(String(500), default="")
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
