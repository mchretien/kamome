"""The Library: the history of every book kamome built.

kamome keeps no file for long. An EPUB is deleted once delivered (Kindle
e-mail, Kobo Dropbox); one waiting for a download in the browser is kept
until downloaded (plus a short grace period, for a second format or a retry)
or a few hours at most. The entry itself stays, so the same book can be
built again from its source.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.db.models import Delivery, LibraryFile, utcnow
from kamome.domain.delivery import Channel, safe_filename
from kamome.logging_setup import get_logger

log = get_logger(__name__)
# After a first download, the file stays a little: time to also take the
# other format (EPUB / AZW3 / KEPUB) or to start again a download that broke.
DOWNLOAD_GRACE = timedelta(minutes=30)
MAX_KEEP_HOURS = 72


class LibraryService:
    def __init__(self, root: Path, clock: Callable[[], datetime] = utcnow) -> None:
        self.root = root
        self.clock = clock

    def path_of(self, file: LibraryFile) -> Path | None:
        """Absolute path, refusing anything that would escape the library dir."""
        root = self.root.resolve()
        path = (root / file.rel_path).resolve()
        return path if path.is_relative_to(root) and path != root else None

    def available(self, file: LibraryFile) -> bool:
        """Is the EPUB still on disk?"""
        if file.file_purged_at is not None:
            return False
        path = self.path_of(file)
        return path is not None and path.is_file()

    @staticmethod
    def kindle_copy(epub: Path) -> Path:
        """Where the AZW3 copy of an EPUB is cached (built on first download)."""
        return epub.with_suffix(".azw3")

    @staticmethod
    def kindle_filename(file: LibraryFile) -> str:
        return str(Path(file.filename).with_suffix(".azw3"))

    async def store(
        self,
        db: AsyncSession,
        epub: Path,
        *,
        manga_id: int,
        manga_title: str,
        thumbnail_url: str,
        kind: str,
        number: str,
        title: str,
        author: str = "",
        lang: str = "fr",
        chapter_numbers: Sequence[str] = (),
        source_id: str = "",
        manga_url: str = "",
    ) -> LibraryFile:
        """Move a freshly converted EPUB into the library. A rebuild of the same
        book reuses its history entry instead of adding a second one."""
        folder = safe_filename(manga_title, 80)
        filename = f"{safe_filename(title)}.epub"
        rel_path = f"{folder}/{filename}"
        target = self.root / folder / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(shutil.move, str(epub), str(target))
        self.kindle_copy(target).unlink(missing_ok=True)  # stale after a rebuild
        size = target.stat().st_size
        file = await db.scalar(
            select(LibraryFile)
            .where(
                LibraryFile.manga_id == manga_id,
                LibraryFile.kind == kind,
                LibraryFile.number == number,
            )
            .order_by(LibraryFile.id)
            .limit(1)
        )
        if file is not None and file.rel_path != rel_path:
            self._remove(file)
        if file is None:
            file = LibraryFile(manga_id=manga_id, kind=kind, number=number)
            db.add(file)
        file.manga_title, file.thumbnail_url, file.title = manga_title, thumbnail_url, title
        file.filename, file.rel_path, file.size_bytes = filename, rel_path, size
        file.author, file.lang = author[:300], lang
        file.chapter_numbers = json.dumps(list(chapter_numbers))
        if source_id and manga_url:
            file.source_id, file.manga_url = source_id, manga_url
        file.created_at = self.clock()
        file.downloaded_at = file.file_purged_at = None
        await db.flush()
        return file

    async def files(self, db: AsyncSession) -> list[LibraryFile]:
        return list(
            (
                await db.scalars(
                    select(LibraryFile).order_by(LibraryFile.created_at.desc(), LibraryFile.id)
                )
            ).all()
        )

    async def email_status(
        self, db: AsyncSession, channel: Channel = Channel.EMAIL
    ) -> dict[int, str]:
        """file id -> delivery status on that channel (sent / failed / pending /
        removed)."""
        rows = await db.execute(
            select(Delivery.file_id, Delivery.status).where(
                Delivery.channel == channel.value, Delivery.file_id.is_not(None)
            )
        )
        return {file_id: status for file_id, status in rows.all() if file_id is not None}

    async def mark_downloaded(self, db: AsyncSession, file: LibraryFile) -> None:
        """First download in the browser: the file leaves after the grace period."""
        if file.downloaded_at is None:
            file.downloaded_at = self.clock()
            await db.commit()

    def _remove(self, file: LibraryFile) -> None:
        path = self.path_of(file)
        if path is None:
            return
        path.unlink(missing_ok=True)
        self.kindle_copy(path).unlink(missing_ok=True)
        root = self.root.resolve()
        if path.parent != root and path.parent.is_dir() and not any(path.parent.iterdir()):
            path.parent.rmdir()

    async def delete(self, db: AsyncSession, file_id: int) -> bool:
        """Delete a book's file from the disk. Its history entry and its
        deliveries stay: the book can be built again, and is never e-mailed
        twice by accident."""
        file = await db.get(LibraryFile, file_id)
        if file is None:
            return False
        self._remove(file)
        if file.file_purged_at is None:
            file.file_purged_at = self.clock()
        await db.commit()
        log.info("library.file_deleted", file_id=file_id)
        return True

    async def purge(self, db: AsyncSession, keep_hours: int) -> int:
        """Delete the files nobody needs any more: downloaded a while ago, or
        waiting longer than ``keep_hours``. Entries already without a file on
        disk are marked as such. Returns how many files were deleted."""
        now = self.clock()
        hours = min(max(keep_hours, 1), MAX_KEEP_HOURS)
        due = (
            await db.scalars(
                select(LibraryFile).where(
                    LibraryFile.file_purged_at.is_(None),
                    or_(
                        LibraryFile.created_at < now - timedelta(hours=hours),
                        LibraryFile.downloaded_at < now - DOWNLOAD_GRACE,
                    ),
                )
            )
        ).all()
        for file in due:
            self._remove(file)
            file.file_purged_at = now
        gone = (
            await db.scalars(select(LibraryFile).where(LibraryFile.file_purged_at.is_(None)))
        ).all()
        for file in gone:
            if not self.available(file):
                file.file_purged_at = now
        await db.commit()
        if due:
            log.info("library.purged", count=len(due))
        return len(due)
