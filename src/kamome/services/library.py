"""The Library: EPUB files kept on disk and downloadable from the web UI."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kamome.db.models import Delivery, LibraryFile, utcnow
from kamome.domain.delivery import Channel, safe_filename
from kamome.logging_setup import get_logger

log = get_logger(__name__)


class LibraryService:
    def __init__(self, root: Path, clock: Callable[[], datetime] = utcnow) -> None:
        self.root = root
        self.clock = clock

    def path_of(self, file: LibraryFile) -> Path | None:
        """Absolute path, refusing anything that would escape the library dir."""
        root = self.root.resolve()
        path = (root / file.rel_path).resolve()
        return path if path.is_relative_to(root) and path != root else None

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
    ) -> LibraryFile:
        """Move a freshly converted EPUB into the library. A rebuild of the same
        book replaces the previous file instead of adding a second entry."""
        folder = safe_filename(manga_title, 80)
        filename = f"{safe_filename(title)}.epub"
        rel_path = f"{folder}/{filename}"
        target = self.root / folder / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(shutil.move, str(epub), str(target))
        self.kindle_copy(target).unlink(missing_ok=True)  # stale after a rebuild
        size = target.stat().st_size
        file = await db.scalar(
            select(LibraryFile).where(
                LibraryFile.manga_id == manga_id,
                LibraryFile.kind == kind,
                LibraryFile.number == number,
            )
        )
        if file is not None and file.rel_path != rel_path:
            old = self.path_of(file)
            if old is not None:
                old.unlink(missing_ok=True)
                self.kindle_copy(old).unlink(missing_ok=True)
        if file is None:
            file = LibraryFile(manga_id=manga_id, kind=kind, number=number)
            db.add(file)
        file.manga_title, file.thumbnail_url, file.title = manga_title, thumbnail_url, title
        file.filename, file.rel_path, file.size_bytes = filename, rel_path, size
        file.created_at = self.clock()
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

    async def delete(self, db: AsyncSession, file_id: int) -> bool:
        file = await db.get(LibraryFile, file_id)
        if file is None:
            return False
        path = self.path_of(file)
        if path is not None:
            path.unlink(missing_ok=True)
            self.kindle_copy(path).unlink(missing_ok=True)
            if path.parent != self.root.resolve() and not any(path.parent.iterdir()):
                path.parent.rmdir()
        await db.execute(
            delete(Delivery).where(
                Delivery.channel == Channel.LIBRARY.value,
                Delivery.manga_id == file.manga_id,
                Delivery.kind == file.kind,
                Delivery.number == file.number,
            )
        )
        await db.delete(file)
        await db.commit()
        log.info("library.deleted", file_id=file_id)
        return True

    async def purge(self, db: AsyncSession, retention_days: int) -> int:
        """Delete files older than the retention period (0 = keep forever)."""
        if retention_days <= 0:
            return 0
        limit = self.clock() - timedelta(days=retention_days)
        old = (await db.scalars(select(LibraryFile.id).where(LibraryFile.created_at < limit))).all()
        for file_id in old:
            await self.delete(db, file_id)
        if old:
            log.info("library.purged", count=len(old))
        return len(old)
